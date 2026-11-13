"""Every property a file carries about itself, read once per unique content when it is scanned, so that clean data for
AI can hand it on with the file, even after clean-up has replaced or removed the original.

What is read, by kind:
- a PDF: its whole information dictionary, with its dates in UTC;
- an Office file (.docx, .pptx, .xlsx): `docProps/core.xml` and `docProps/app.xml`;
- an OpenDocument file (.odt, .odp, ...): `meta.xml`, with its statistics;
- a picture: its EXIF tags, and a PNG's text;
- an Outlook message (.msg): its subject, sender, recipients and date;
- a recording: its container, its streams and its tags, from the ffprobe reading that `storage/large.py` makes.

Values are plain text, whole numbers, numbers or true and false. Where a picture or recording was taken (GPS and
location tags) is never kept: it tells where people were.
"""

from __future__ import annotations

import re
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pymupdf
from PIL import ExifTags, Image, TiffImagePlugin, UnidentifiedImageError

from ffdrive.core.msg import read_msg

Value = str | int | float | bool
MAX_PART_BYTES = 1 << 20  # a properties part larger than this is not read
OOXML_TYPES = {".docx", ".pptx", ".xlsx", ".docm", ".pptm", ".xlsm"}
ODF_TYPES = {".odt", ".odp", ".ods", ".odg"}
_PRIVATE = re.compile(r"gps|location|latitude|longitude|geotag", re.IGNORECASE)
_PDF_DATE = re.compile(r"(?:D:)?(\d{4})(\d{2})?(\d{2})?(\d{2})?(\d{2})?(\d{2})?(?:(Z)|([+-])(\d{2})'?(\d{2})?)?")
_PDF_DATE_KEYS = {"creationDate", "modDate"}
_EXIF_IFD, _GPS_IFD = 0x8769, 0x8825
_BINARY_EXIF = {"MakerNote", "UserComment", "PrintImageMatching", "ComponentsConfiguration", "FileSource",
                "SceneType", "ExifVersion", "FlashPixVersion", "InteroperabilityIndex"}
_STREAM_FIELDS = {"codec_name": "codec", "profile": "profile", "width": "width", "height": "height",
                  "r_frame_rate": "frame_rate", "pix_fmt": "pixel_format", "sample_rate": "sample_rate",
                  "channels": "channels", "channel_layout": "channel_layout", "bit_rate": "bit_rate"}


def pdf_date(raw: str | None) -> datetime | None:
    """A date as a PDF writes it, such as "D:20260315110000+01'00'", in UTC; None when blank or not a real date. A date
    without its time zone is taken as UTC."""
    match = _PDF_DATE.match((raw or "").strip())
    if match is None:
        return None
    year, month, day, hour, minute, second, zulu, sign, tz_hours, tz_minutes = match.groups()
    try:
        moment = datetime(int(year), int(month or 1), int(day or 1), int(hour or 0), int(minute or 0),
                          int(second or 0), tzinfo=UTC)
    except ValueError:  # such as month 13
        return None
    if sign and not zulu:
        offset = timedelta(hours=int(tz_hours), minutes=int(tz_minutes or 0))
        moment -= offset if sign == "+" else -offset
    return moment


def file_properties(path: Path, kind: str) -> dict[str, Value]:
    """What a file says about itself, by name; {} when it says nothing or cannot be read. Never raises. A recording's
    come from `recording_properties` instead, from the reading its media details already make."""
    suffix = path.suffix.lower()
    try:
        if kind == "pdf":
            found = _pdf(path)
        elif suffix in OOXML_TYPES:
            found = _ooxml(path)
        elif suffix in ODF_TYPES:
            found = _odf(path)
        elif kind == "image":
            found = _picture(path)
        elif suffix == ".msg":
            found = _mail(path)
        else:
            return {}
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, ElementTree.ParseError,
            pymupdf.FileDataError, UnidentifiedImageError, Image.DecompressionBombError, SyntaxError):
        return {}
    return _kept(found)


def recording_properties(probe: dict[str, Any]) -> dict[str, Value]:
    """A recording's container, streams and tags, from ffprobe's reading (`-show_format -show_streams`): the format
    and its tags as `tag.<name>`, and the first video and first audio stream as `video.<field>` and `audio.<field>`,
    with the audio's language. Where it was filmed is left out."""
    form = probe.get("format") or {}
    found: dict[str, Any] = {"format": form.get("format_long_name") or form.get("format_name"),
                             "bit_rate": form.get("bit_rate")}
    found |= {f"tag.{name}": value for name, value in (form.get("tags") or {}).items()}
    for kind in ("video", "audio"):
        stream = next((s for s in probe.get("streams") or []
                       if s.get("codec_type") == kind and not (s.get("disposition") or {}).get("attached_pic")), None)
        if stream is None:
            continue
        found |= {f"{kind}.{label}": stream.get(field) for field, label in _STREAM_FIELDS.items()}
        found[f"{kind}.language"] = (stream.get("tags") or {}).get("language")
    return _kept(found)


def _kept(found: dict[str, Any]) -> dict[str, Value]:
    """The properties worth keeping: no empty ones, none about location, and numbers written as text made numbers.
    Text is made storable, as the scan does with a title: NUL characters are dropped, and a character that cannot be
    written as UTF-8, such as half of a broken character pair, becomes "?"."""
    kept: dict[str, Value] = {}
    for name, value in found.items():
        name = _storable(str(name)).strip()
        if value is None or not name or _PRIVATE.search(name):
            continue
        if isinstance(value, str):
            value = " ".join(_storable(value).split())
            if not value:
                continue
            if re.fullmatch(r"-?\d{1,15}", value) and not (len(value) > 1 and value.startswith("0")):
                value = int(value)
        elif isinstance(value, float) and value != value:  # NaN
            continue
        elif not isinstance(value, (bool, int, float)):
            continue
        kept[name] = value
    return kept


def _pdf(path: Path) -> dict[str, Any]:
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            return {}
        found: dict[str, Any] = dict(doc.metadata or {})
    for key in _PDF_DATE_KEYS & found.keys():
        moment = pdf_date(found[key])
        found[key] = moment.isoformat() if moment is not None else found[key]
    return found


def _ooxml(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as archive:
        found = _xml_fields(archive, "docProps/core.xml")
        found |= {name: value for name, value in _xml_fields(archive, "docProps/app.xml").items() if name not in found}
    return found


def _odf(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as archive:
        if "meta.xml" not in archive.namelist() or archive.getinfo("meta.xml").file_size > MAX_PART_BYTES:
            return {}
        root = ElementTree.fromstring(archive.read("meta.xml"))
    found: dict[str, Any] = {}
    for element in root.iter():
        name = _local(element.tag)
        if name == "document-statistic":
            found |= {_local(attribute): value for attribute, value in element.attrib.items()}
        elif name == "user-defined":
            found[next((v for a, v in element.attrib.items() if _local(a) == "name"), "user-defined")] = element.text
        elif len(element) == 0 and element.text and element.text.strip():
            found[name] = element.text
    return found


def _xml_fields(archive: zipfile.ZipFile, part: str) -> dict[str, Any]:
    """The simple elements of an Office properties part, by their local name; lists and nested parts are left out."""
    if part not in archive.namelist() or archive.getinfo(part).file_size > MAX_PART_BYTES:
        return {}
    root = ElementTree.fromstring(archive.read(part))
    return {_local(child.tag): child.text for child in root if len(child) == 0 and child.text and child.text.strip()}


def _picture(path: Path) -> dict[str, Any]:
    with Image.open(path) as image:
        exif = image.getexif()
        found: dict[str, Any] = {ExifTags.TAGS.get(tag, f"exif.{tag}"): value for tag, value in exif.items()
                                 if tag not in (_EXIF_IFD, _GPS_IFD)}
        found |= {ExifTags.TAGS.get(tag, f"exif.{tag}"): value for tag, value in exif.get_ifd(_EXIF_IFD).items()}
        found |= {f"text.{name}": value for name, value in (image.info or {}).items() if isinstance(value, str)}
    kept: dict[str, Any] = {}
    for name, value in found.items():
        if name in _BINARY_EXIF:
            continue
        if isinstance(value, TiffImagePlugin.IFDRational):
            value = float(value) if value.denominator else None
        elif isinstance(value, bytes):
            continue
        elif isinstance(value, tuple):
            value = ", ".join(str(float(v) if isinstance(v, TiffImagePlugin.IFDRational) else v) for v in value)
        kept[name] = value
    return kept


def _mail(path: Path) -> dict[str, Any]:
    message = read_msg(path)
    return {"subject": message.subject, "sender": message.sender, "recipients": message.recipients,
            "date": message.date.isoformat() if message.date else None}


def _storable(text: str) -> str:
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _local(tag: str) -> str:
    """An XML name without its namespace: "{...}title" and "dc:title" become "title"."""
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]
