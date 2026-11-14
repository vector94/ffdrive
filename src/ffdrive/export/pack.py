from __future__ import annotations

import json
import os
import re
import zipfile
from datetime import datetime
from pathlib import Path

import yaml

from ffdrive.core.models import FileRow, PieceRecord
from ffdrive.core.readable import span
from ffdrive.export.group import AS_IS, MAX_FILES, READ, Group, Lines, Link, Member

# What each kind of relation says, for the agent reading the export.
MEANINGS = {
    "same_content": "the two hold the same content, stored as different files",
    "version_of": "the first is a newer version of the second",
    "shares_slides": "the two show some of the same slides or pages",
    "mentions": "the first names the second, by its name or document number, in its text",
    "part_of": "the first is an extracted clip of the second",
    "same_topic": "the two cover the same subject",
}
DATED = {"metadata": "from inside the file", "filename": "from its name", "file_mtime": "the file's modified time"}


def pack_name(group: Group, exported_at: datetime) -> str:
    """The export's file name: what it starts from, and the day."""
    return f"ffdrive-export-{_slug(group.documents[0].main.path.stem)}-{exported_at:%Y-%m-%d}.zip"


def write_pack(group: Group, target: Path, exported_at: datetime) -> None:
    """Write the export as a zip an AI agent reads directly: README.md says how to read it and lists the documents in
    reading order; documents/ holds one Markdown file per document, its details in front matter, then its text part by
    part; chunks.jsonl holds the same text, one part per line, with how to cite it; graph.json holds the documents and
    their relations. Written whole or not at all."""
    staged = target.with_name(f".{target.name}.{os.getpid()}.new")
    with zipfile.ZipFile(staged, "w", zipfile.ZIP_DEFLATED) as pack:
        pack.writestr("README.md", _readme(group, exported_at))
        for member in group.documents:
            pack.writestr(f"documents/{_file_name(member)}", _document(group, member))
        pack.writestr("chunks.jsonl", "".join(json.dumps(chunk, ensure_ascii=False) + "\n"
                                              for member in group.documents for chunk in _chunks(group, member)))
        pack.writestr("graph.json", json.dumps(_graph(group, exported_at), ensure_ascii=False, indent=2) + "\n")
    os.replace(staged, target)


# --- README.md --------------------------------------------------------------------------------------------------------

def _readme(group: Group, exported_at: datetime) -> str:
    starts = [member for member in group.documents if member.reached.step == 0]
    choice = group.choice
    followed = ", ".join(choice.kinds) if choice.kinds and choice.steps else "no relations"
    lines = [f"# Exported from ffdrive: {', '.join(member.main.path.name for member in starts)}", "",
             f"Exported on {exported_at:%d %B %Y} for {group.viewer}, from the files this viewer may view. It starts "
             f"from {_count(len(starts), 'file')} and follows the relation map {_count(choice.steps, 'step')} from "
             f"there, along {followed}, at a strength of at least {choice.min_strength:.2f}."
             + (" Older versions of a document in it are left out." if choice.newest_only else ""), "",
             "## How to read this export", "",
             "- Read the documents in the order listed below: the files the export starts from come first, then those "
             "the relation map leads to, one step at a time.",
             "- `documents/` holds one Markdown file per document. Its front matter says where the file is, where its "
             "copies are, its document number, revision and date, how the export reached it and how it relates to the "
             "other documents. Its text follows, page by page, slide by slide, or stretch by stretch of a recording.",
             "- `chunks.jsonl` holds the same text, one JSON object per page, slide or stretch, each with a `cite` "
             "field naming its source.",
             "- `graph.json` holds the documents and the relations between them, for a program to read.",
             "- When you quote a document, cite it as its `cite` field says. A part marked as changed in a newer "
             "version may be out of date: the newer document says what holds now.", "",
             "## What the relations mean", ""]
    lines += [f"- `{kind}`: {meaning}." for kind, meaning in MEANINGS.items()]
    lines += ["", "## Documents", ""]
    lines += [f"{n}. **{member.key} {member.main.path.name}** ({member.kind}, {_where(group, member.main)}): "
              f"{reached_text(group, member)}. Text: {_text_line(member)}."
              for n, member in enumerate(group.documents, start=1)]
    if group.links:
        lines += ["", "## How they connect", "", "```mermaid", "graph LR"]
        lines += [f'    {member.key}["{_label(member)}"]' for member in group.documents]
        lines += [f"    {link.from_doc} {'-->' if link.directed else '---'}|{link.kind}| {link.to_doc}"
                  for link in group.links]
        lines += ["```"]
    left = [f"- {member.key} {member.main.path.name} ({_where(group, member.main)}): an older version of "
            f"{member.newer}." for member in group.left_out]
    if group.cut:
        left.append(f"- {_count(group.cut, 'more file')} the map led to: an export takes in at most {MAX_FILES} "
                    "files, the weakest links left out first.")
    if left:
        lines += ["", "## Left out", ""] + left
    return "\n".join(lines) + "\n"


def reached_text(group: Group, member: Member) -> str:
    """How the export reached a document, in words, such as "D02 mentions D01 (names Roadmap.pdf; strength 0.80)"."""
    how = member.reached
    if how.step == 0:
        return "the export starts from it"
    other = member.reached_from or "a document left out"
    if how.kind in ("version_of", "mentions", "part_of"):
        said = f"{other} {_verb(how.kind)} {member.key}" if how.forward \
            else f"{member.key} {_verb(how.kind)} {other}"
    else:
        said = f"{_verb(how.kind)} {other}"
    return f"{said} ({how.evidence}; strength {how.strength:.2f})"


def _verb(kind: str) -> str:
    return {"same_content": "the same content as", "version_of": "is a newer version of",
            "shares_slides": "shares slides with", "mentions": "mentions",
            "part_of": "is part of", "same_topic": "the same topic as"}[kind]


def _text_line(member: Member) -> str:
    if member.text == READ:
        return f"{_count(len(member.pieces), _unit(member))} read"
    if member.text == AS_IS:
        return f"the file's own text as it is, {_count(member.lines[-1].last if member.lines else 0, 'line')}"
    return f"none ({member.why})"


def _label(member: Member) -> str:
    return f"{member.key} {member.main.path.name}".replace('"', "#quot;")


# --- documents/ -------------------------------------------------------------------------------------------------------

def _document(group: Group, member: Member) -> str:
    details = {"id": member.key, "name": member.main.path.name, "title": member.title, "kind": member.kind,
               "place": member.main.place_name, "path": _path(group, member.main),
               "copies": [{"place": row.place_name, "path": _path(group, row)} for row in member.files[1:]],
               "document_number": member.main.doc_number, "revision": member.main.revision,
               "date": member.main.doc_date.date().isoformat() if member.main.doc_date else None,
               "date_source": DATED.get(member.main.date_source),
               "reached": reached_text(group, member), "relations": _relations(group, member),
               "text": _text_line(member)}
    front = yaml.safe_dump(details, sort_keys=False, allow_unicode=True, width=1000)
    later = _later(group)
    parts = [f"---\n{front}---", f"# {member.main.path.name}"]
    parts += [_part(member, piece, later) for piece in member.pieces]
    parts += [_lines(member, lines) for lines in member.lines]
    if member.text not in (READ, AS_IS):
        parts.append(f"No text: {member.why}.")
    return "\n\n".join(parts) + "\n"


def _lines(member: Member, lines: Lines) -> str:
    """A part of a plain-text file, fenced so that nothing in it reads as Markdown."""
    fence = "`" * max([3, *(len(run) + 1 for run in re.findall(r"`+", lines.text))])
    return (f"## Lines {lines.first}–{lines.last}\n\n{fence}{member.main.path.suffix.lstrip('.').lower()}\n"
            f"{lines.text}\n{fence}")


def _part(member: Member, piece: PieceRecord, later: dict[int, str]) -> str:
    lines = [f"## {_heading(member, piece)}"]
    if piece.start_s is not None:  # a stretch of a recording: what was on screen, then what was said
        if piece.slide_text.strip():
            lines += ["", "On the slide:", "", piece.slide_text.strip()]
        if piece.spoken_text.strip():
            lines += ["", f"Said{f' ({piece.speaker})' if piece.speaker else ''}:", "", piece.spoken_text.strip()]
    elif piece.slide_text.strip():
        lines += ["", piece.slide_text.strip()]
    if piece.superseded_in in later:
        lines += ["", f"_A newer version, {later[piece.superseded_in]}, changed or dropped this part._"]
    return "\n".join(lines)


def _heading(member: Member, piece: PieceRecord) -> str:
    if piece.start_s is not None and piece.end_s is not None:
        return span(piece.start_s, piece.end_s)
    if piece.page_number is None:
        return f"Part {piece.ordinal}"
    return f"{'Slide' if member.kind == 'pptx' else 'Page'} {piece.page_number}"


def _relations(group: Group, member: Member) -> list[dict]:
    names = {other.key: other.main.path.name for other in group.documents}
    found = []
    for link in group.links:
        if member.key not in (link.from_doc, link.to_doc):
            continue
        other = link.to_doc if link.from_doc == member.key else link.from_doc
        said = (f"{link.from_doc} {_verb(link.kind)} {link.to_doc}" if link.directed
                else f"{_verb(link.kind)} {other}")
        found.append({"relation": link.kind, "with": other, "name": names[other], "says": said,
                      "evidence": link.evidence, "strength": round(link.strength, 2)})
    return found


def _later(group: Group) -> dict[int, str]:
    """The documents of the export by their contents' ids, to name the newer version that changed a part."""
    return {row.content_id: member.key for member in group.documents for row in member.files
            if row.content_id is not None}


# --- chunks.jsonl and graph.json --------------------------------------------------------------------------------------

def _chunks(group: Group, member: Member) -> list[dict]:
    later = _later(group)
    chunks = []
    for piece in member.pieces:
        text = "\n\n".join(part.strip() for part in (piece.slide_text, piece.spoken_text) if part.strip())
        chunks.append({"id": f"{member.key}-{piece.ordinal}", "document": member.key,
                       "name": member.main.path.name, "place": member.main.place_name,
                       "path": _path(group, member.main), "kind": member.kind, "page": piece.page_number,
                       "start_s": piece.start_s, "end_s": piece.end_s, "speaker": piece.speaker,
                       "header": piece.resolved_text.splitlines()[0], "text": text,
                       "cite": f"{member.main.path.name}, {_heading(member, piece).lower()}",
                       "changed_in": later.get(piece.superseded_in)})
    for lines in member.lines:
        chunks.append({"id": f"{member.key}-L{lines.first}", "document": member.key,
                       "name": member.main.path.name, "place": member.main.place_name,
                       "path": _path(group, member.main), "kind": member.kind, "page": None, "start_s": None,
                       "end_s": None, "speaker": None, "header": f"[File: {member.main.path.name}]",
                       "text": lines.text, "cite": f"{member.main.path.name}, lines {lines.first}–{lines.last}",
                       "changed_in": None})
    return chunks


def _graph(group: Group, exported_at: datetime) -> dict:
    choice = group.choice
    return {"exported_at": exported_at.isoformat(), "viewer": group.viewer,
            "followed": {"steps": choice.steps, "kinds": list(choice.kinds), "min_strength": choice.min_strength,
                         "newest_only": choice.newest_only},
            "documents": [_node(group, member) for member in group.documents],
            "relations": [_edge(link) for link in group.links],
            "left_out": [_node(group, member) | {"newer": member.newer} for member in group.left_out],
            "more_files_left_out": group.cut}


def _node(group: Group, member: Member) -> dict:
    how = member.reached
    return {"id": member.key, "name": member.main.path.name, "title": member.title, "kind": member.kind,
            "place": member.main.place_name, "path": _path(group, member.main),
            "copies": [{"place": row.place_name, "path": _path(group, row)} for row in member.files[1:]],
            "document_number": member.main.doc_number, "revision": member.main.revision,
            "date": member.main.doc_date.date().isoformat() if member.main.doc_date else None,
            "step": how.step, "reached_from": member.reached_from, "reached_by": how.kind,
            "text": member.text, "why_no_text": member.why, "parts": len(member.pieces) + len(member.lines),
            "file": f"documents/{_file_name(member)}"}


def _edge(link: Link) -> dict:
    return {"from": link.from_doc, "to": link.to_doc, "kind": link.kind, "directed": link.directed,
            "strength": round(link.strength, 2), "evidence": link.evidence}


# --- names ------------------------------------------------------------------------------------------------------------

def _file_name(member: Member) -> str:
    return f"{member.key}-{_slug(member.main.path.stem)}.md"


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].rstrip("-") or "document"


def _path(group: Group, row: FileRow) -> str:
    return row.path.relative_to(group.roots[row.place_name]).as_posix()


def _where(group: Group, row: FileRow) -> str:
    return f"{row.place_name} / {_path(group, row)}"


def _unit(member: Member) -> str:
    return "stretch" if member.kind == "recording" else "slide" if member.kind == "pptx" else "page"


def _count(n: int, unit: str) -> str:
    plural = {"stretch": "stretches"}.get(unit, f"{unit}s")
    return f"{n} {unit if n == 1 else plural}"
