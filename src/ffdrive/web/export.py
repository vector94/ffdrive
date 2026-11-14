from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from ffdrive.core.kinds import content_kind
from ffdrive.core.catalogue import Catalogue
from ffdrive.export.group import NOT_READ, Choice, ExportRefused, Group, Member, check_choice, gather
from ffdrive.export.pack import pack_name, reached_text, write_pack
from ffdrive.storage.relation_map import NotVisible
from ffdrive.storage.relations import KINDS
from ffdrive.web.accounts import account_name
from ffdrive.web.jobs import JobQueue
from ffdrive.web.schemas import ContentKind

Me = Annotated[str, Depends(account_name)]  # who the export is made for, as its plan and pack name them
RelationKind = Literal["same_content", "version_of", "shares_slides", "mentions", "part_of", "same_topic"]
TextState = Literal["read", "as is", "not read", "no text", "cannot be read"]


class ExportDocumentReply(BaseModel):
    """A document the export holds: a file and its copies, how the export reached it, and how much of it was read."""
    id: str  # D01, D02, ... in reading order
    file_id: int
    name: str
    title: str
    kind: ContentKind
    place: str
    path: str  # inside its place
    copies: int  # other files with the same content, exported once
    step: int  # 0 for a file the export starts from
    reached_from: str | None
    reached_by: RelationKind | None
    how: str  # how the export reached it, in words
    text: TextState
    why: str | None  # why there is no text
    parts: int  # pages, slides or stretches of a recording read, or parts of a plain-text file
    characters: int


class ExportLinkReply(BaseModel):
    from_doc: str
    to_doc: str
    kind: RelationKind
    directed: bool
    strength: float
    evidence: str


class ExportLeftReply(BaseModel):
    """An older version left out, with the newer one in the export."""
    id: str
    name: str
    place: str
    path: str
    newer: str


class ExportPlanReply(BaseModel):
    """What an export would hold, before it is downloaded."""
    viewer: str
    documents: list[ExportDocumentReply]
    links: list[ExportLinkReply]
    left_out: list[ExportLeftReply]
    cut: int  # files the map led to beyond the most an export takes in
    characters: int  # of text in all
    file_name: str


class ExportReadReply(BaseModel):
    queued: list[str]


def export_router(catalogue: Callable[[], Iterator[Catalogue]], data_dir: Path, jobs: JobQueue,
                  principals: Callable[[], frozenset[str]]) -> APIRouter:
    """The export API: a group of files the relation map ties together, as a pack an AI agent reads directly, of the
    files the app's principals may view (`principals`, the demo persona chosen or those the app started with)."""
    router = APIRouter(prefix="/api/export")

    def choice(seed: list[int] = Query([]), steps: int = 1, kind: list[RelationKind] = Query(list(KINDS)),
               min_strength: float = 0.0, newest_only: bool = False) -> Choice:
        try:
            return check_choice(seed, steps, kind, min_strength, newest_only)
        except ExportRefused as refused:
            raise HTTPException(400, str(refused)) from None

    def group_of(cat: Catalogue, chosen: Choice, who: str) -> Group:
        try:
            return gather(cat, chosen, who, principals())
        except NotVisible as hidden:
            raise HTTPException(404, str(hidden)) from None

    @router.get("/plan", response_model=ExportPlanReply)
    def plan(me: Me, chosen: Choice = Depends(choice), cat: Catalogue = Depends(catalogue)):
        group = group_of(cat, chosen, me)
        documents = [_document(group, member) for member in group.documents]
        return {"viewer": group.viewer, "documents": documents,
                "links": [vars(link) for link in group.links],
                "left_out": [_left(group, member) for member in group.left_out], "cut": group.cut,
                "characters": sum(document["characters"] for document in documents),
                "file_name": pack_name(group, datetime.now(UTC))}

    @router.post("/read", response_model=ExportReadReply)
    def read(me: Me, chosen: Choice = Depends(choice), cat: Catalogue = Depends(catalogue)):
        """Add the documents whose text is not read yet to the library, so the next export holds their text."""
        from ffdrive.extraction.preview import NotExtractable, extracted_file

        group = group_of(cat, chosen, me)
        paths: list[Path] = []
        for member in group.documents:
            if member.text != NOT_READ:
                continue
            if member.main.state == "compressed":
                try:
                    paths.append(extracted_file(cat, member.main, data_dir))
                except NotExtractable:
                    continue
            else:
                paths.append(member.main.path)
        queued = jobs.add(paths)
        return {"queued": [job.name for job in queued]}

    @router.get("/pack")
    def pack(me: Me, chosen: Choice = Depends(choice), cat: Catalogue = Depends(catalogue)):
        """The export as a zip file, made for this download and deleted once sent."""
        group = group_of(cat, chosen, me)
        now = datetime.now(UTC)
        folder = data_dir / "work" / "exports"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{uuid.uuid4().hex}.zip"
        write_pack(group, target, now)
        return FileResponse(target, media_type="application/zip", filename=pack_name(group, now),
                            background=BackgroundTask(target.unlink))

    return router


def _document(group: Group, member: Member) -> dict:
    how = member.reached
    return {"id": member.key, "file_id": member.main.id, "name": member.main.path.name, "title": member.title,
            "kind": content_kind(member.main.path), "place": member.main.place_name,
            "path": member.main.path.relative_to(group.roots[member.main.place_name]).as_posix(),
            "copies": len(member.files) - 1, "step": how.step, "reached_from": member.reached_from,
            "reached_by": how.kind, "how": reached_text(group, member), "text": member.text, "why": member.why,
            "parts": len(member.pieces) + len(member.lines), "characters": member.characters}


def _left(group: Group, member: Member) -> dict:
    return {"id": member.key, "name": member.main.path.name, "place": member.main.place_name,
            "path": member.main.path.relative_to(group.roots[member.main.place_name]).as_posix(),
            "newer": member.newer}
