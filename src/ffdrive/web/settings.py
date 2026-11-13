from __future__ import annotations

import getpass
from collections.abc import Callable, Iterator
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel

from ffdrive.cleanup.propose import refresh_proposals
from ffdrive.core.models import Rules
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.rules import load_rules
from ffdrive.storage.importance import AuditRefused, import_audit_log
from ffdrive.storage.rules import RulesRefused, save_rules

LargeKind = Literal["recording", "pdf", "document", "image", "other"]


class SettingsBody(BaseModel):
    large_bytes: dict[LargeKind, int]
    leave_alone_from: float
    skip_rules: list[str]
    important_rules: list[str]


class SettingsReply(SettingsBody):
    changed_by: str | None
    changed_at: datetime | None


class AuditImportReply(BaseModel):
    lines: int
    recorded: int
    repeated: int
    unknown: int
    unknown_examples: list[str]


def settings_router(catalogue: Callable[[], Iterator[Catalogue]]) -> APIRouter:
    router = APIRouter(prefix="/api/settings")
    me = getpass.getuser()

    @router.get("", response_model=SettingsReply)
    def read(cat: Catalogue = Depends(catalogue)):
        return _settings_reply(load_rules(cat))

    @router.put("", response_model=SettingsReply)
    def save(body: SettingsBody, cat: Catalogue = Depends(catalogue)):
        now = datetime.now(UTC)
        try:
            saved = save_rules(cat, Rules(dict(body.large_bytes), body.leave_alone_from, tuple(body.skip_rules),
                                          tuple(body.important_rules)), me, now)
        except RulesRefused as refused:
            raise HTTPException(422, str(refused)) from None
        refresh_proposals(cat, now, saved)
        return _settings_reply(saved)

    @router.post("/access-log", response_model=AuditImportReply)
    def access_log(log: UploadFile, cat: Catalogue = Depends(catalogue)):
        try:
            text = log.file.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(400, "the log is not text in UTF-8; export it as a CSV file") from None
        try:
            report = import_audit_log(cat, text.splitlines())
        except AuditRefused as refused:
            raise HTTPException(422, str(refused)) from None
        refresh_proposals(cat, datetime.now(UTC))
        return asdict(report)

    return router


def _settings_reply(rules: Rules) -> dict:
    return {"large_bytes": rules.large_bytes, "leave_alone_from": rules.leave_alone_from,
            "skip_rules": list(rules.skip_rules), "important_rules": list(rules.important_rules),
            "changed_by": rules.changed_by, "changed_at": rules.changed_at}
