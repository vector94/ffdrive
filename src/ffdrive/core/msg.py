"""Reading Outlook .msg (OLE2/CFB MAPI) files without OpenCV or LibreOffice."""

from __future__ import annotations

import html
import re
import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path

import olefile

from ffdrive.core.kinds import RECORDING_TYPES

_NOT_A_MSG = "not an Outlook message, or damaged"
_FILETIME_EPOCH = datetime(1601, 1, 1, tzinfo=UTC)
# MAPI PtypTime (0x0040) property tags in __properties_version1.0:
# 0x0E06 MessageDeliveryTime, 0x0039 ClientSubmitTime, 0x3008 LastModificationTime, 0x3007 CreationTime
_TIME_PROP_IDS = (0x0E06, 0x0039, 0x3008, 0x3007)
_CHAT_LINE = re.compile(r"^(?P<lead>\s*)\[(?P<hh>\d{1,2}):(?P<mm>\d{2})\](?P<rest>.*)$", re.MULTILINE)
_RECORDING_STAMP = re.compile(r"(?<!\d)(?P<ymd>\d{8})_(?P<hms>\d{6})(?!\d)")


@dataclass(frozen=True)
class MsgContent:
    subject: str | None
    sender: str | None
    recipients: str | None
    date: datetime | None
    body: str


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("style", "script", "head"):
            self._skip += 1
        elif t in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("style", "script", "head") and self._skip > 0:
            self._skip -= 1
        elif t in ("p", "div", "tr", "li"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = "".join(self._parts)
        lines = [line.rstrip() for line in raw.splitlines()]
        return "\n".join(lines).strip()


def read_msg(path: Path) -> MsgContent:
    """Extract MAPI headers, date and body text from an Outlook .msg file. Raises ValueError if unreadable."""
    try:
        if not olefile.isOleFile(str(path)):
            raise ValueError(_NOT_A_MSG)
        ole = olefile.OleFileIO(str(path))
    except OSError:
        raise
    except Exception as error:
        raise ValueError(_NOT_A_MSG) from error
    try:
        with ole:
            streams = {entry[0].upper(): entry[0] for entry in ole.listdir(streams=True, storages=False) if len(entry) == 1}
            if not any(name.startswith("__SUBSTG1.0_") or name == "__PROPERTIES_VERSION1.0" for name in streams):
                raise ValueError(_NOT_A_MSG)
            subject = _first_prop(ole, streams, ("0037", "0E1D", "0070"))
            sender = _first_prop(ole, streams, ("0C1A", "0042", "3FFA", "0C1F"))
            recipients = _first_prop(ole, streams, ("0E04",))
            date = _msg_date(ole, streams)
            body = _first_prop(ole, streams, ("1000",)) or _html_body(ole, streams) or ""
            return MsgContent(
                subject=subject or None,
                sender=sender or None,
                recipients=recipients or None,
                date=date,
                body=body.replace("\r\n", "\n").replace("\r", "\n").strip(),
            )
    except (OSError, ValueError):
        raise
    except Exception as error:
        raise ValueError(_NOT_A_MSG) from error


def _first_prop(ole: olefile.OleFileIO, streams: dict[str, str], tags: tuple[str, ...]) -> str | None:
    for tag in tags:
        uni = streams.get(f"__SUBSTG1.0_{tag.upper()}001F")
        if uni is not None:
            raw = ole.openstream(uni).read()
            text = raw.decode("utf-16-le", errors="replace").rstrip("\x00").strip()
            if text:
                return text
        asc = streams.get(f"__SUBSTG1.0_{tag.upper()}001E")
        if asc is not None:
            raw = ole.openstream(asc).read()
            try:
                text = raw.decode("utf-8").rstrip("\x00").strip()
            except UnicodeDecodeError:
                text = raw.decode("cp1252", errors="replace").rstrip("\x00").strip()
            if text:
                return text
    return None


def _html_body(ole: olefile.OleFileIO, streams: dict[str, str]) -> str | None:
    text = _first_prop(ole, streams, ("1013",))
    if not text:
        bin_name = streams.get("__SUBSTG1.0_10130102")
        if bin_name is not None:
            raw = ole.openstream(bin_name).read()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                text = raw.decode("cp1252", errors="replace")
    if not text:
        return None
    parser = _HtmlTextExtractor()
    parser.feed(text)
    return parser.text()


def _msg_date(ole: olefile.OleFileIO, streams: dict[str, str]) -> datetime | None:
    prop_stream = streams.get("__PROPERTIES_VERSION1.0")
    if prop_stream is not None:
        raw = ole.openstream(prop_stream).read()
        # Top-level message __properties_version1.0 has a 32-byte header, followed by 16-byte property entries.
        if len(raw) >= 48:
            found: dict[int, datetime] = {}
            for offset in range(32, len(raw) - 15, 16):
                prop_type, prop_id, _flags, value = struct.unpack_from("<HHIQ", raw, offset)
                if prop_type == 0x0040 and prop_id in _TIME_PROP_IDS and value > 0:
                    try:
                        dt = _FILETIME_EPOCH + timedelta(microseconds=value // 10)
                        if 1990 <= dt.year <= 2100:
                            found[prop_id] = dt
                    except OverflowError:
                        continue
            for pid in _TIME_PROP_IDS:
                if pid in found:
                    return found[pid]
    for candidate in (ole.root.getmtime(), ole.root.getctime()):
        if candidate is not None and 1990 <= candidate.year <= 2100:
            return candidate.replace(tzinfo=UTC) if candidate.tzinfo is None else candidate.astimezone(UTC)
    return None


def annotate_chat_timestamps(body: str, folder: Path | None, msg_date: datetime | None) -> str:
    """When a sibling Teams recording carries a YYYYMMDD_HHMMSS start stamp on the same date, annotate [HH:MM] lines
    with their relative offset into that recording."""
    if not body or folder is None or not folder.is_dir():
        return body
    sibling = _matching_sibling_recording(folder, msg_date)
    if sibling is None:
        return body
    rec_name, start_seconds = sibling

    def _replace(match: re.Match[str]) -> str:
        lead, hh, mm, rest = match.group("lead"), int(match.group("hh")), int(match.group("mm")), match.group("rest")
        if hh > 23 or mm > 59:
            return match.group(0)
        line_seconds = hh * 3600 + mm * 60
        delta = line_seconds - start_seconds
        if delta < -600 or delta > 6 * 3600:
            return match.group(0)
        if delta >= 0:
            h, rem = divmod(delta, 3600)
            m, s = divmod(rem, 60)
            return f"{lead}[{hh:02d}:{mm:02d} | +{h:02d}:{m:02d}:{s:02d} in {rec_name}]{rest}"
        h, rem = divmod(-delta, 3600)
        m, s = divmod(rem, 60)
        return f"{lead}[{hh:02d}:{mm:02d} | -{h:02d}:{m:02d}:{s:02d} before {rec_name}]{rest}"

    return _CHAT_LINE.sub(_replace, body)


def _matching_sibling_recording(folder: Path, msg_date: datetime | None) -> tuple[str, int] | None:
    try:
        entries = sorted(p for p in folder.iterdir() if p.suffix.lower() in RECORDING_TYPES)
    except OSError:
        return None
    stamped: list[tuple[str, str, int]] = []
    for entry in entries:
        m = _RECORDING_STAMP.search(entry.stem)
        if not m:
            continue
        ymd, hms = m.group("ymd"), m.group("hms")
        hh, mm, ss = int(hms[:2]), int(hms[2:4]), int(hms[4:6])
        if hh <= 23 and mm <= 59 and ss <= 59:
            stamped.append((ymd, entry.name, hh * 3600 + mm * 60 + ss))
    if not stamped:
        return None
    if msg_date is not None:
        target_ymd = msg_date.strftime("%Y%m%d")
        same_day = [(name, secs) for ymd, name, secs in stamped if ymd == target_ymd]
        if len(same_day) == 1:
            return same_day[0]
    if len(stamped) == 1:
        return stamped[0][1], stamped[0][2]
    return None


def msg_to_html(msg: MsgContent, annotated_body: str) -> str:
    """Format an Outlook message as clean HTML for PyMuPDF Story rendering."""
    title = html.escape(msg.subject or "Outlook Message")
    meta_rows: list[str] = []
    if msg.sender:
        meta_rows.append(f"<div><b>From:</b> {html.escape(msg.sender)}</div>")
    if msg.recipients:
        meta_rows.append(f"<div><b>To:</b> {html.escape(msg.recipients)}</div>")
    if msg.date is not None:
        meta_rows.append(f"<div><b>Date:</b> {msg.date.strftime('%Y-%m-%d %H:%M:%S UTC')}</div>")
    header_block = "\n".join(meta_rows)
    escaped_body = html.escape(annotated_body)
    return (
        f"<html><body style='font-family:sans-serif;font-size:10.5pt;line-height:1.4'>"
        f"<h2 style='margin-bottom:6pt'>{title}</h2>"
        f"<div style='color:#333;margin-bottom:10pt;font-size:9.5pt'>{header_block}</div>"
        f"<hr/>"
        f"<p style='white-space:pre-wrap;font-family:sans-serif;font-size:10pt'>{escaped_body}</p>"
        f"</body></html>"
    )


def pack_minimal_msg(
    subject: str,
    sender: str,
    body: str,
    *,
    modified: datetime | None = None,
) -> bytes:
    """Build a valid Microsoft Compound File Binary (OLE2 v3, 512-byte sectors) .msg file in pure Python.
    Uses mini_stream_cutoff_size=0 so every MAPI stream lives directly in regular 512-byte sectors."""
    streams = [
        ("__substg1.0_001A001F", "IPM.Note".encode("utf-16-le")),
        ("__substg1.0_0037001F", subject.encode("utf-16-le")),
        ("__substg1.0_0C1A001F", sender.encode("utf-16-le")),
        ("__substg1.0_1000001F", body.encode("utf-16-le")),
    ]
    # Sector layout:
    # Sector 0: FAT
    # Sector 1..2: Directory (8 entries max; we use 5: Root + 4 streams)
    # Sector 3..N: stream data sectors
    fat: list[int] = [0xFFFFFFFD, 0x00000002, 0xFFFFFFFE]  # sec 0 = FATSECT, sec 1 -> 2 -> ENDOFCHAIN (dir)
    data_sectors = bytearray()
    stream_meta: list[tuple[str, int, int]] = []
    next_sec = 3
    for name, payload in streams:
        if not payload:
            stream_meta.append((name, 0xFFFFFFFE, 0))
            continue
        stored_len = max(4096, len(payload))
        n_sec = (stored_len + 511) // 512
        start_sec = next_sec
        for i in range(n_sec):
            fat.append(next_sec + 1 if i + 1 < n_sec else 0xFFFFFFFE)
            next_sec += 1
        padded = payload + b"\x00" * (n_sec * 512 - len(payload))
        data_sectors.extend(padded)
        stream_meta.append((name, start_sec, stored_len))

    if len(fat) > 128:
        raise ValueError("minimal .msg test fixture exceeds single FAT sector")
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat) + b"\xFF\xFF\xFF\xFF" * (128 - len(fat))

    filetime = 0
    if modified is not None:
        utc_mod = modified.astimezone(UTC) if modified.tzinfo else modified.replace(tzinfo=UTC)
        filetime = max(0, int((utc_mod - _FILETIME_EPOCH).total_seconds() * 10_000_000))

    def _dir_entry(
        name: str, obj_type: int, left: int, right: int, child: int, start_sec: int, size: int, mtime: int = 0
    ) -> bytes:
        utf16 = (name + "\x00").encode("utf-16-le")
        name_buf = utf16[:64].ljust(64, b"\x00")
        return struct.pack(
            "<64sHBBIII16sIQQIQ",
            name_buf,
            len(utf16),
            obj_type,
            1,  # black node in RB-tree
            left & 0xFFFFFFFF,
            right & 0xFFFFFFFF,
            child & 0xFFFFFFFF,
            b"\x00" * 16,
            0,
            mtime,
            mtime,
            start_sec & 0xFFFFFFFF,
            size,
        )

    # Balanced binary search tree on CFB name rules (length first, then case-insensitive UTF-16):
    # All 4 stream names have identical length (20 chars), sorted lexicographically:
    # idx 1: 001A, idx 2: 0037 (root of children), idx 3: 0C1A, idx 4: 1000
    dir_entries = [
        _dir_entry("Root Entry", 5, -1, -1, 2, 0xFFFFFFFE, 0, filetime),
        _dir_entry(stream_meta[0][0], 2, -1, -1, -1, stream_meta[0][1], stream_meta[0][2]),
        _dir_entry(stream_meta[1][0], 2, 1, 3, -1, stream_meta[1][1], stream_meta[1][2]),
        _dir_entry(stream_meta[2][0], 2, -1, 4, -1, stream_meta[2][1], stream_meta[2][2]),
        _dir_entry(stream_meta[3][0], 2, -1, -1, -1, stream_meta[3][1], stream_meta[3][2]),
    ]
    while len(dir_entries) < 8:
        dir_entries.append(b"\x00" * 128)
    dir_bytes = b"".join(dir_entries)

    # CFB v3 header (512 bytes), mini_stream_cutoff_size = 0 so streams use regular sectors
    header = bytearray(512)
    struct.pack_into(
        "<8s16sHHHHHHIII",
        header,
        0,
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        b"\x00" * 16,
        0x003E,  # minor version
        0x0003,  # major version 3 (512-byte sectors)
        0xFFFE,  # little-endian
        9,       # sector shift (2^9 = 512)
        6,       # mini sector shift (2^6 = 64)
        0,       # reserved
        0,       # reserved
        0,       # num dir sectors (0 for v3)
        1,       # num FAT sectors
    )
    struct.pack_into(
        "<IIIII",
        header,
        48,
        1,           # first dir sector = 1
        0,           # transaction signature
        4096,        # standard CFB mini stream cutoff = 4096 bytes
        0xFFFFFFFE,  # first mini FAT sector = ENDOFCHAIN
        0,           # num mini FAT sectors
    )
    struct.pack_into("<II", header, 68, 0xFFFFFFFE, 0)  # DIFAT = ENDOFCHAIN, 0 sectors
    struct.pack_into("<I", header, 76, 0)  # DIFAT[0] = sector 0
    for i in range(1, 109):
        struct.pack_into("<I", header, 76 + i * 4, 0xFFFFFFFF)

    return bytes(header) + fat_bytes + dir_bytes + bytes(data_sectors)
