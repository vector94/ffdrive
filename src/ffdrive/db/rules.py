from __future__ import annotations

from datetime import datetime

from psycopg.types.json import Jsonb

from ffdrive.core.models import DEFAULT_LARGE_BYTES, Rules
from ffdrive.db.catalogue import Catalogue


def load_rules(catalogue: Catalogue) -> Rules:
    rows = dict(catalogue.connection.execute("SELECT name, value FROM settings").fetchall())
    large = dict(rows["large_bytes"]) if "large_bytes" in rows else dict(DEFAULT_LARGE_BYTES)
    cutoff = float(rows["leave_alone_from"]) if "leave_alone_from" in rows else 0.5
    skip = tuple(rows.get("skip_rules", ()))
    important = tuple(rows.get("important_rules", ()))
    meta = rows.get("rules_meta") or {}
    changed_at = datetime.fromisoformat(meta["changed_at"]) if meta.get("changed_at") else None
    return Rules(large, cutoff, skip, important, meta.get("changed_by"), changed_at)


def store_rules(catalogue: Catalogue, rules: Rules, by_whom: str, now: datetime) -> None:
    entries = [
        ("large_bytes", Jsonb(rules.large_bytes)),
        ("leave_alone_from", Jsonb(rules.leave_alone_from)),
        ("skip_rules", Jsonb(list(rules.skip_rules))),
        ("important_rules", Jsonb(list(rules.important_rules))),
        ("rules_meta", Jsonb({"changed_by": by_whom, "changed_at": now.isoformat()})),
    ]
    with catalogue.connection.cursor() as cur:
        cur.executemany(
            "INSERT INTO settings (name, value) VALUES (%s, %s) "
            "ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value",
            entries,
        )
