"""Governance rules, bin retention and place-level access settings API (UC6, N2.2)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel

from ffdrive.cleanup.bin import bin_days
from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.cleanup.rules import CleanupRules, cleanup_rules, preview_rules, set_cleanup_rules, validate_rules
from ffdrive.core.catalogue import Catalogue
from ffdrive.storage.importance import AccessLogRefused, import_access_log
from ffdrive.storage.inventory import Inventory, UnknownPlaceError
from ffdrive.web.cleanup import BinDays, Me


class RulesReply(BaseModel):
    unchanged_days: int
    leave_alone_from: float
    large_bytes: dict[str, int]
    protected_places: list[str]
    important_globs: list[str]
    auto_approve_subclips: bool = True
    precise_after_days: int = 365  # precise compression: only files not saved for this many days
    precise_min_share: float = 0.25  # and only when at least this share of the file repeats in other files
    rebuilt_max_bytes: int = 2_000_000_000  # what copies rebuilt for opening compressed files may take
    changed_by: str | None = None
    changed_at: datetime | None = None


class RulesRequest(BaseModel):
    unchanged_days: int | None = None
    leave_alone_from: float | None = None
    large_bytes: dict[str, int] | None = None
    protected_places: list[str] | None = None
    important_globs: list[str] | None = None
    auto_approve_subclips: bool | None = None
    precise_after_days: int | None = None
    precise_min_share: float | None = None
    rebuilt_max_bytes: int | None = None


class RulesPreviewReply(BaseModel):
    would_propose_files: int
    would_propose_bytes: int
    protected_files: int
    protected_bytes: int


class PlaceAccessReply(BaseModel):
    name: str
    kind: str
    principals: list[str]


class PlaceAccessRequest(BaseModel):
    name: str
    principals: list[str]
    affected_contents: int | None = None


class PlaceAccessUpdatedReply(BaseModel):
    name: str
    principals: list[str]
    affected_contents: int


class SettingsReply(BaseModel):
    rules: RulesReply
    bin_days: BinDays
    places: list[PlaceAccessReply]


class AccessLogReply(BaseModel):
    lines: int
    recorded: int
    repeated: int
    unknown: int
    unknown_examples: list[str]


def _rules_reply(rules: CleanupRules) -> dict:
    return {
        "unchanged_days": rules.unchanged_days,
        "leave_alone_from": rules.leave_alone_from,
        "large_bytes": dict(rules.large_bytes),
        "protected_places": list(rules.protected_places),
        "important_globs": list(rules.important_globs),
        "auto_approve_subclips": rules.auto_approve_subclips,
        "precise_after_days": rules.precise_after_days,
        "precise_min_share": rules.precise_min_share,
        "rebuilt_max_bytes": rules.rebuilt_max_bytes,
        "changed_by": rules.changed_by,
        "changed_at": rules.changed_at,
    }


def settings_router(catalogue: Callable[[], Iterator[Catalogue]]) -> APIRouter:
    router = APIRouter(prefix="/api/settings")

    @router.get("", response_model=SettingsReply)
    def get_settings(cat: Catalogue = Depends(catalogue)):
        places = [
            {"name": name, "kind": kind, "principals": acl}
            for name, kind, acl in Inventory(cat).place_access_list()
        ]
        return {
            "rules": _rules_reply(cleanup_rules(cat)),
            "bin_days": bin_days(cat),
            "places": places,
        }

    @router.put("/rules", response_model=RulesReply)
    def put_rules(request: RulesRequest, me: Me, cat: Catalogue = Depends(catalogue)):
        now = datetime.now(UTC)
        try:
            updated = set_cleanup_rules(
                cat,
                unchanged_days=request.unchanged_days,
                leave_alone_from=request.leave_alone_from,
                large_bytes=request.large_bytes,
                protected_places=request.protected_places,
                important_globs=request.important_globs,
                auto_approve_subclips=request.auto_approve_subclips,
                precise_after_days=request.precise_after_days,
                precise_min_share=request.precise_min_share,
                rebuilt_max_bytes=request.rebuilt_max_bytes,
                changed_by=me,
                changed_at=now,
            )
        except ValueError as wrong:
            raise HTTPException(422, str(wrong)) from None
        refresh_proposals(cat, now)
        return _rules_reply(updated)

    @router.post("/rules/preview", response_model=RulesPreviewReply)
    def post_preview(request: RulesRequest, cat: Catalogue = Depends(catalogue)):
        current = cleanup_rules(cat)
        try:
            candidate = validate_rules(
                unchanged_days=current.unchanged_days if request.unchanged_days is None else request.unchanged_days,
                leave_alone_from=(
                    current.leave_alone_from if request.leave_alone_from is None else request.leave_alone_from
                ),
                large_bytes=(
                    current.large_bytes if request.large_bytes is None else (dict(current.large_bytes) | request.large_bytes)
                ),
                protected_places=(
                    current.protected_places if request.protected_places is None else request.protected_places
                ),
                important_globs=(
                    current.important_globs if request.important_globs is None else request.important_globs
                ),
                auto_approve_subclips=(
                    current.auto_approve_subclips
                    if request.auto_approve_subclips is None
                    else request.auto_approve_subclips
                ),
                precise_after_days=(current.precise_after_days if request.precise_after_days is None
                                    else request.precise_after_days),
                precise_min_share=(current.precise_min_share if request.precise_min_share is None
                                   else request.precise_min_share),
                rebuilt_max_bytes=(current.rebuilt_max_bytes if request.rebuilt_max_bytes is None
                                   else request.rebuilt_max_bytes),
            )
        except ValueError as wrong:
            raise HTTPException(422, str(wrong)) from None
        return asdict(preview_rules(cat, candidate, datetime.now(UTC)))

    @router.put("/places-access", response_model=PlaceAccessUpdatedReply)
    def put_place_access(request: PlaceAccessRequest, cat: Catalogue = Depends(catalogue)):
        cleaned = [p.strip() for p in request.principals if p and p.strip()]
        try:
            affected = Inventory(cat).set_place_access(request.name, cleaned)
        except UnknownPlaceError as missing:
            raise HTTPException(404, str(missing)) from None
        return {
            "name": request.name,
            "principals": sorted(set(cleaned)),
            "affected_contents": affected,
        }

    @router.post("/access-log", response_model=AccessLogReply)
    def post_access_log(log: UploadFile, cat: Catalogue = Depends(catalogue)):
        try:
            text = log.file.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(422, "the log is not text in UTF-8") from None
        try:
            report = import_access_log(cat, text.splitlines())
        except AccessLogRefused as refused:
            raise HTTPException(422, str(refused)) from None
        refresh_proposals(cat, datetime.now(UTC))
        return asdict(report)

    return router
