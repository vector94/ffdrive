from __future__ import annotations

import hashlib
import io
import json
import subprocess
import zipfile
import zlib
from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

import pikepdf
from PIL import Image, ImageSequence, UnidentifiedImageError

from slimstore.kinds import IMAGE_TYPES, RECORDING_TYPES

# 每个文件的内容指纹：对文件内容的固定形式取 SHA-256，只去掉保存或下载时会变的字段。文件格式也算在指纹里，
# 所以 PNG 只会和 PNG 相同。这个模块由扫描器调用，不能加载 OpenCV。

METHODS = {"pdf": "pdf-objects-1", "office": "office-parts-1", "odf": "odf-parts-1", "epub": "epub-parts-1",
           "zip": "zip-parts-1", "pixels": "pixels-1", "streams": "streams-1", "bytes": "bytes"}
CURRENT_METHODS = frozenset(METHODS.values())  # 存下的方法不在这里面，就要重新计算

OFFICE_TYPES = {".docx", ".pptx", ".xlsx", ".xps"}  # OPC 包：零件和它们之间的关系
ODF_TYPES = {".odt", ".odp"}

# --- 去掉的字段，每种格式一张表 ---------------------------------------------------------------------

PDF_INFO_LEFT_OUT = ("/CreationDate", "/ModDate", "/Producer", "/Creator")  # 文档信息字典里的
PDF_LEFT_OUT_ANYWHERE = ("/Metadata", "/LastModified", "/PieceInfo")  # XMP、修改时间、保存它的程序的私有数据
OFFICE_CORE_LEFT_OUT = ("created", "modified", "lastModifiedBy", "lastPrinted", "revision")  # docProps/core.xml
OFFICE_APP_LEFT_OUT = ("Application", "AppVersion", "TotalTime", "Pages", "Words", "Characters",
                       "CharactersWithSpaces", "Lines", "Paragraphs", "Slides", "Notes", "HiddenSlides",
                       "MMClips")  # docProps/app.xml
ODF_META_LEFT_OUT = ("creation-date", "date", "editing-duration", "editing-cycles", "generator",
                     "document-statistic", "print-date", "printed-by", "creator")  # meta.xml；creator 是最后编辑的人
ODF_PARTS_LEFT_OUT = ("settings.xml", "Thumbnails/thumbnail.png")  # 窗口和光标设置，保存时画的预览
EPUB_LEFT_OUT = ("date", "dcterms:modified")  # OPF 文件 metadata 里的
PICTURE_KEPT = ("icc_profile", "transparency", "gamma", "chromaticity", "srgb", "loop", "background")  # 影响显示的

_CORE_RELATIONSHIP = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
_APP_RELATIONSHIPS = ("http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties",
                      "http://purl.oclc.org/ooxml/officeDocument/relationships/extendedProperties")
_THUMBNAIL_RELATIONSHIP = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/thumbnail"
_PDF_GENERAL_FILTERS = {"/FlateDecode", "/Fl", "/LZWDecode", "/LZW", "/ASCII85Decode", "/A85", "/ASCIIHexDecode",
                        "/AHx", "/RunLengthDecode", "/RL"}  # 只是压缩方式，解码以后比较
_PDF_PACKING_KEYS = ("/Length", "/Filter", "/DecodeParms", "/DL")  # 解码以后的流不再需要这些
_ORIENTATION = 274  # EXIF 的 Orientation 标签


@dataclass(frozen=True)
class ContentFingerprint:
    """一个文件的内容指纹。`sha256` 为 None 时内容读不出来，`note` 说明原因，这个文件只按字节比较。"""

    method: str
    sha256: str | None
    left_out: dict[str, str | None] = field(default_factory=dict)  # 去掉的字段和它们的值，相同的文件之间比较用
    note: str | None = None


class _Unreadable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class _Digest:
    """按顺序写入的各部分，每部分带长度，所以拼接方式不会让两种内容得到同样的 SHA-256。"""

    def __init__(self):
        self._hash = hashlib.sha256()

    def put(self, *parts: bytes | str) -> None:
        for part in parts:
            data = part.encode() if isinstance(part, str) else part
            self._hash.update(len(data).to_bytes(8, "big"))
            self._hash.update(data)

    def put_stream(self, label: str, chunks: Iterable[bytes]) -> None:
        """长度事先不知道的一段，比如 ffmpeg 的输出；只用在最后一段。"""
        self.put(label)
        for chunk in chunks:
            self._hash.update(chunk)

    def hexdigest(self) -> str:
        return self._hash.hexdigest()


def method_for(path: Path) -> str:
    """这个文件用哪种方法算内容指纹，按扩展名。"""
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return METHODS["pdf"]
    if suffix in OFFICE_TYPES:
        return METHODS["office"]
    if suffix in ODF_TYPES:
        return METHODS["odf"]
    if suffix == ".epub":
        return METHODS["epub"]
    if suffix == ".cbz":
        return METHODS["zip"]
    if suffix in IMAGE_TYPES:
        return METHODS["pixels"]
    if suffix in RECORDING_TYPES:
        return METHODS["streams"]
    return METHODS["bytes"]


def content_fingerprint(path: Path, byte_sha256: str) -> ContentFingerprint:
    """文件的内容指纹。没有保存时字段的格式，内容指纹就是字节的 SHA-256。"""
    method = method_for(path)
    if method == METHODS["bytes"]:
        return ContentFingerprint(method, byte_sha256)
    digest, left_out = _Digest(), {}
    digest.put(method, path.suffix.lower())
    try:
        _READERS[method](path, digest, left_out)
    except _Unreadable as error:
        return ContentFingerprint(method, None, note=error.reason)
    except OSError as error:  # 扫描以后文件变得打不开
        return ContentFingerprint(method, None, note=f"cannot be read: {error.strerror or error}")
    return ContentFingerprint(method, digest.hexdigest(), left_out)


def _value(value: object) -> str | None:
    """去掉的字段的值，存成 JSON：短的文字照原样，其余的存它的 SHA-256。"""
    if value is None:
        return None
    if isinstance(value, bytes):
        return f"sha256:{hashlib.sha256(value).hexdigest()}"
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= 200 else f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


# --- PDF ----------------------------------------------------------------------------------------------

def _pdf(path: Path, digest: _Digest, left_out: dict) -> None:
    """从文档的根和文档信息字典出发，按固定顺序写下能到达的每个对象；对象编号和文件布局不算。"""
    try:
        pdf = pikepdf.open(path)
    except pikepdf.PasswordError as error:
        raise _Unreadable("password-protected") from error
    except pikepdf.PdfError as error:
        raise _Unreadable("not a PDF, or damaged") from error
    with pdf:
        info = pdf.trailer.get("/Info")
        walker = _PdfWalker(digest, info.objgen if info is not None and info.is_indirect else None)
        try:
            digest.put("root")
            walker.walk(pdf.Root)
            digest.put("info")
            if info is not None:
                walker.walk_info(info)
        except pikepdf.PdfError as error:
            raise _Unreadable("not a PDF, or damaged") from error
        left_out.update(walker.left_out)


class _PdfWalker:
    def __init__(self, digest: _Digest, info_objgen: tuple[int, int] | None):
        self.digest = digest
        self.info_objgen = info_objgen
        self.numbers: dict[tuple[int, int], int] = {}  # 间接对象 -> 第一次到达它的顺序号
        self.queue: deque = deque()
        self.left_out: dict[str, str | None] = {}
        self._left_digests: dict[str, _Digest] = {}

    def walk(self, root: object) -> None:
        self.value(root)
        self._drain()

    def walk_info(self, info: pikepdf.Object) -> None:
        """文档信息字典里留下的字段；一个字段都没留下时什么都不写，和没有这个字典一样。"""
        keys = [str(key) for key in info.keys()]
        if all(key in PDF_INFO_LEFT_OUT or key in PDF_LEFT_OUT_ANYWHERE for key in keys):
            for key in keys:
                self._leave_out(key, info[key], key in PDF_INFO_LEFT_OUT)
            return
        self.dictionary(info, info=True)
        self._drain()

    def _drain(self) -> None:
        while self.queue:
            obj = self.queue.popleft()
            self.digest.put("obj", str(self.numbers[obj.objgen]))
            self.direct(obj)

    def value(self, obj: object) -> None:
        if isinstance(obj, pikepdf.Object) and obj.is_indirect:
            if obj.objgen not in self.numbers:
                self.numbers[obj.objgen] = len(self.numbers)
                self.queue.append(obj)
            self.digest.put("ref", str(self.numbers[obj.objgen]))
            return
        self.direct(obj)

    def direct(self, obj: object) -> None:
        if obj is None or (isinstance(obj, pikepdf.Object) and obj._type_code == pikepdf.ObjectType.null):
            self.digest.put("null")
        elif isinstance(obj, bool):
            self.digest.put("bool", "1" if obj else "0")
        elif isinstance(obj, (int, Decimal)):
            self.digest.put("number", format(Decimal(obj).normalize(), "f"))
        elif isinstance(obj, pikepdf.Name):
            self.digest.put("name", str(obj))
        elif isinstance(obj, pikepdf.String):
            self.digest.put("string", bytes(obj))
        elif isinstance(obj, pikepdf.Array):
            self.digest.put("array", str(len(obj)))
            for item in obj:
                self.value(item)
        elif isinstance(obj, pikepdf.Stream):
            self.stream(obj)
        elif isinstance(obj, pikepdf.Dictionary):
            self.dictionary(obj, info=obj.is_indirect and obj.objgen == self.info_objgen)
        else:
            raise TypeError(f"a PDF object of a kind the fingerprint does not know: {type(obj).__name__}")

    def dictionary(self, obj: pikepdf.Object, *, info: bool = False, skip: tuple[str, ...] = ()) -> None:
        keys = sorted(str(key) for key in obj.keys())
        for key in keys:
            if key in PDF_LEFT_OUT_ANYWHERE or (info and key in PDF_INFO_LEFT_OUT):
                self._leave_out(key, obj[key], info)
        kept = [key for key in keys if key not in skip and key not in PDF_LEFT_OUT_ANYWHERE
                and not (info and key in PDF_INFO_LEFT_OUT)]
        self.digest.put("dict", str(len(kept)))
        for key in kept:
            self.digest.put("key", key)
            self.value(obj[key])

    def stream(self, obj: pikepdf.Stream) -> None:
        filters = obj.get("/Filter")
        names = ([str(f) for f in filters] if isinstance(filters, pikepdf.Array)
                 else [] if filters is None else [str(filters)])
        if all(name in _PDF_GENERAL_FILTERS for name in names):  # 只是压缩：比较解码以后的数据
            self.dictionary(obj, skip=_PDF_PACKING_KEYS)
            self.digest.put("data", obj.read_bytes())
        else:  # JPEG、JPEG 2000、JBIG2 等图片：按存储的样子比较，过滤器也留着
            self.dictionary(obj, skip=("/Length",))
            self.digest.put("data", obj.read_raw_bytes())

    def _leave_out(self, key: str, value: object, info: bool) -> None:
        name = key.lstrip("/")
        if info:
            self.left_out[name] = None if value is None else _value(str(value))
            return
        part = self._left_digests.setdefault(name, _Digest())  # 这一类去掉的东西合在一起记一个 SHA-256
        _PdfWalker(part, None).walk(value)
        self.left_out[name] = f"sha256:{part.hexdigest()}"


# --- zip 包：Office、ODF、EPUB、CBZ ---------------------------------------------------------------

def _open_zip(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile as error:
        raise _Unreadable("cannot be read: damaged, or password-protected") from error


def _read(archive: zipfile.ZipFile, name: str) -> bytes:
    try:
        return archive.read(name)
    except (zipfile.BadZipFile, zlib.error) as error:
        raise _Unreadable("cannot be read: damaged") from error


def _parse(data: bytes) -> ET.Element:
    try:
        return ET.fromstring(data)
    except ET.ParseError as error:
        raise _Unreadable("cannot be read: a part is not valid XML") from error


def _canonical(element: ET.Element) -> bytes:
    """一个元素的规范形式。前缀改写成 n0、n1……，所以结果不受原来的前缀，也不受这个进程里别的代码在
    ElementTree 登记过的前缀影响：同一个文件在哪个进程里算，指纹都一样。"""
    return ET.canonicalize(ET.tostring(element, encoding="unicode"), rewrite_prefixes=True).encode()


def _canonical_xml(data: bytes) -> bytes:
    """一个 XML 部分的规范形式：属性顺序、空元素的写法、前缀名这类等价的写法变成一样，元素里的文字照原样。"""
    try:
        return ET.canonicalize(from_file=io.BytesIO(data), rewrite_prefixes=True).encode()
    except ET.ParseError as error:
        raise _Unreadable("cannot be read: a part is not valid XML") from error


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _sorted_children(data: bytes, drop: Callable[[ET.Element], bool]) -> bytes:
    """根元素和它的子元素，子元素按规范形式排序；顺序没有意义的列表（内容类型、关系、清单）用这个。"""
    root = _parse(data)
    kept = sorted(_canonical(child) for child in root if not drop(child))
    head = json.dumps([root.tag, sorted(root.attrib.items())]).encode()
    return head + b"".join(kept)


def _without(data: bytes, parent_of: Callable[[ET.Element], ET.Element], left_names: tuple[str, ...],
             left_out: dict) -> bytes | None:
    """去掉属性列表里的保存时字段，把去掉的值记下。空的属性（没有文字、属性和子元素，比如 <Template/>）和没有
    这个属性一样，也去掉。一个属性都没剩下时给 None，就像这个部分不存在。"""
    root = _parse(data)
    parent = parent_of(root)
    kept = 0
    for child in list(parent):
        if _local(child.tag) in left_names:
            left_out[_local(child.tag)] = _value("".join(child.itertext()))
            parent.remove(child)
        elif child.text in (None, "") and not child.attrib and len(child) == 0:
            parent.remove(child)
        else:
            kept += 1
    return _canonical(root) if kept else None


def _office(path: Path, digest: _Digest, left_out: dict) -> None:
    """OPC 包（DOCX、PPTX、XLSX、XPS）：每个零件按名字排序（名字不分大小写），XML 零件取规范形式。"""
    with _open_zip(path) as archive:
        names = {info.filename.casefold(): info.filename for info in archive.infolist() if not info.is_dir()}
        if "[content_types].xml" not in names or "_rels/.rels" not in names:
            raise _Unreadable("cannot be read: not an Office file, or damaged")
        relationships = _parse(_read(archive, names["_rels/.rels"]))
        special = {}  # 零件名（小写，不带开头的 /）-> 它是哪一种保存时零件
        for rel in relationships:
            kind = {_CORE_RELATIONSHIP: "core", _THUMBNAIL_RELATIONSHIP: "thumbnail",
                    **{t: "app" for t in _APP_RELATIONSHIPS}}.get(rel.get("Type", ""))
            if kind is not None:
                special[rel.get("Target", "").lstrip("/").casefold()] = kind
        types = _parse(_read(archive, names["[content_types].xml"]))
        defaults = {e.get("Extension", "").casefold(): e.get("ContentType", "") for e in types
                    if _local(e.tag) == "Default"}
        overrides = {e.get("PartName", "").lstrip("/").casefold(): e.get("ContentType", "") for e in types
                     if _local(e.tag) == "Override"}
        kept_parts = [key for key in sorted(names) if special.get(key) is None]
        used = {Path(key).suffix.lstrip(".") for key in kept_parts}

        def dropped_type(e: ET.Element) -> bool:
            if _local(e.tag) == "Override":
                return e.get("PartName", "").lstrip("/").casefold() in special
            return e.get("Extension", "").casefold() not in used  # 只有去掉的零件用到的扩展名

        for key in sorted(names):
            data = _read(archive, names[key])
            kind = special.get(key)
            if kind == "thumbnail":
                left_out["thumbnail"] = _value(data)
            elif kind in ("core", "app"):
                left = OFFICE_CORE_LEFT_OUT if kind == "core" else OFFICE_APP_LEFT_OUT
                kept = _without(data, lambda root: root, left, left_out)
                if kept is not None:
                    digest.put("properties", kind, kept)
            elif key == "[content_types].xml":
                digest.put("part", key, _sorted_children(data, dropped_type))
            elif key == "_rels/.rels":
                digest.put("part", key, _sorted_children(data, lambda e: e.get("Type") in
                                                         (_CORE_RELATIONSHIP, _THUMBNAIL_RELATIONSHIP, *_APP_RELATIONSHIPS)))
            elif key.endswith(".rels"):
                digest.put("part", key, _sorted_children(data, lambda e: False))
            elif _is_xml(overrides.get(key) or defaults.get(Path(key).suffix.lstrip("."), "")):
                digest.put("part", key, _canonical_xml(data))
            else:
                digest.put("part", key, data)


def _is_xml(content_type: str) -> bool:
    return content_type in ("application/xml", "text/xml") or content_type.endswith("+xml")


def _odf(path: Path, digest: _Digest, left_out: dict) -> None:
    """ODF 包（ODT、ODP）：每个文件按名字排序，XML 文件取规范形式，meta.xml 去掉保存时字段。"""
    with _open_zip(path) as archive:
        names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
        if "mimetype" not in names or "META-INF/manifest.xml" not in names:
            raise _Unreadable("cannot be read: not an OpenDocument file, or damaged")
        dropped = {*ODF_PARTS_LEFT_OUT, "meta.xml", "Thumbnails/"}
        for name in names:
            data = _read(archive, name)
            if name in ODF_PARTS_LEFT_OUT:
                left_out[name] = _value(data)
            elif name == "meta.xml":
                kept = _without(data, _office_meta, ODF_META_LEFT_OUT, left_out)
                if kept is not None:
                    digest.put("properties", "meta", kept)
            elif name == "META-INF/manifest.xml":
                path_key = "{urn:oasis:names:tc:opendocument:xmlns:manifest:1.0}full-path"
                digest.put("part", name, _sorted_children(data, lambda e: e.get(path_key) in dropped))
            elif name.endswith(".xml"):
                digest.put("part", name, _canonical_xml(data))
            else:
                digest.put("part", name, data)


def _office_meta(root: ET.Element) -> ET.Element:
    """meta.xml 里装着属性的 office:meta 元素。"""
    meta = next((child for child in root if _local(child.tag) == "meta"), None)
    if meta is None:
        raise _Unreadable("cannot be read: meta.xml has no office:meta")
    return meta


def _epub(path: Path, digest: _Digest, left_out: dict) -> None:
    """EPUB：每个文件按名字排序，XML 文件取规范形式，OPF 文件的 metadata 去掉修改日期。"""
    with _open_zip(path) as archive:
        names = sorted(info.filename for info in archive.infolist() if not info.is_dir())
        if "META-INF/container.xml" not in names:
            raise _Unreadable("cannot be read: not an EPUB, or damaged")
        container = _parse(_read(archive, "META-INF/container.xml"))
        rootfile = next((e.get("full-path") for e in container.iter() if _local(e.tag) == "rootfile"), None)
        if rootfile not in names:
            raise _Unreadable("cannot be read: the EPUB names no package file")
        opf = _parse(_read(archive, rootfile))
        media = {e.get("href", ""): e.get("media-type", "") for e in opf.iter() if _local(e.tag) == "item"}
        base = rootfile.rsplit("/", 1)[0] + "/" if "/" in rootfile else ""
        xml_names = {base + href for href, kind in media.items() if _is_xml(kind)} | {
            name for name in names if name.startswith("META-INF/") and name.endswith(".xml")}
        for name in names:
            data = _read(archive, name)
            if name == rootfile:
                digest.put("package", _epub_package(data, left_out))
            elif name in xml_names:
                digest.put("part", name, _canonical_xml(data))
            else:
                digest.put("part", name, data)


def _epub_package(data: bytes, left_out: dict) -> bytes:
    root = _parse(data)
    for metadata in (e for e in root if _local(e.tag) == "metadata"):
        for child in list(metadata):
            name = "date" if _local(child.tag) == "date" else child.get("property") or child.get("name")
            if name in EPUB_LEFT_OUT:
                previous = left_out.get(name)
                text = "".join(child.itertext()) or child.get("content", "")
                left_out[name] = _value(text if previous is None else f"{previous}\n{text}")
                metadata.remove(child)
    return _canonical(root)


def _zip(path: Path, digest: _Digest, left_out: dict) -> None:
    """CBZ：里面的每个文件按名字排序，按原样的字节比较；zip 自己的顺序、压缩和时间不算。"""
    with _open_zip(path) as archive:
        for name in sorted(info.filename for info in archive.infolist() if not info.is_dir()):
            digest.put("part", name, _read(archive, name))


# --- 图片 ---------------------------------------------------------------------------------------------

def _pixels(path: Path, digest: _Digest, left_out: dict) -> None:
    """图片：格式、每一帧的模式、尺寸、调色板、像素和时长，以及影响显示的设置和 EXIF 的方向。"""
    try:
        with Image.open(path) as image:
            digest.put("format", image.format, "orientation", str(image.getexif().get(_ORIENTATION)))
            for key in sorted(image.info):
                if key in PICTURE_KEPT:
                    digest.put("info", key, repr(image.info[key]))
                elif key != "duration":
                    left_out[key] = _value(image.info[key])
            for number, frame in enumerate(ImageSequence.Iterator(image)):
                digest.put("frame", str(number), frame.mode, repr(frame.size), repr(frame.info.get("duration")),
                           repr(frame.getpalette()), frame.tobytes())
    except (UnidentifiedImageError, Image.DecompressionBombError, SyntaxError, ValueError) as error:
        raise _Unreadable("not a picture, or damaged") from error


# --- 录像 ---------------------------------------------------------------------------------------------

def _streams(path: Path, digest: _Digest, left_out: dict) -> None:
    """录像：容器的格式名、每个流的设置（不含标签）和它的附加数据的哈希、章节，以及 ffmpeg 不重新编码时
    每个数据包的流、时间、大小和数据的哈希。容器和流的标签都去掉。"""
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters",
                            "-show_data_hash", "sha256", "-of", "json", str(path)], capture_output=True, text=True)
    if probe.returncode != 0:
        raise _Unreadable("cannot be read as a recording")
    found = json.loads(probe.stdout or "{}")
    streams = found.get("streams", [])
    if not streams:
        raise _Unreadable("no sound or picture streams")
    for key, value in found.get("format", {}).get("tags", {}).items():
        left_out[key] = _value(value)
    digest.put("container", found["format"]["format_name"])
    for stream in streams:
        for key, value in stream.pop("tags", {}).items():
            left_out[f"stream {stream['index']} {key}"] = _value(value)
        digest.put("stream", json.dumps(stream, sort_keys=True))
    digest.put("chapters", json.dumps(found.get("chapters", []), sort_keys=True))
    with subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0", "-map", "-0:t", "-c", "copy",
                           "-f", "framehash", "-hash", "sha256", "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as ffmpeg:
        digest.put_stream("packets", iter(lambda: ffmpeg.stdout.read(1 << 16), b""))
    if ffmpeg.returncode != 0:
        raise _Unreadable("cannot be read as a recording")


_READERS: dict[str, Callable[[Path, _Digest, dict], None]] = {
    METHODS["pdf"]: _pdf, METHODS["office"]: _office, METHODS["odf"]: _odf, METHODS["epub"]: _epub,
    METHODS["zip"]: _zip, METHODS["pixels"]: _pixels, METHODS["streams"]: _streams}
