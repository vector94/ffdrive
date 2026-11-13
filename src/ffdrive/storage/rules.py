from __future__ import annotations

from datetime import datetime
from fnmatch import fnmatchcase
from pathlib import Path

from ffdrive.core.models import Rules
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import Inventory
from ffdrive.db.rules import load_rules, store_rules

KINDS = ("recording", "pdf", "document", "image", "other")


class RulesRefused(ValueError):
    pass


def save_rules(catalogue: Catalogue, rules: Rules, by_whom: str, now: datetime) -> Rules:
    _check(rules)
    with catalogue.transaction():
        store_rules(catalogue, rules, by_whom, now)
        apply_important_rules(catalogue, rules.important_rules)
    return load_rules(catalogue)


def apply_important_rules(catalogue: Catalogue, important_rules: tuple[str, ...],
                          place_id: int | None = None) -> int:
    inventory = Inventory(catalogue)
    changed = 0
    for file_id, root, path, current in inventory.important_rule_targets(place_id):
        rule = matching_rule(important_rules, root, path)
        if rule != current:
            inventory.set_important_rule(file_id, rule)
            changed += 1
    return changed


def _check(rules: Rules) -> None:
    if sorted(rules.large_bytes) != sorted(KINDS):
        raise RulesRefused(f"a large-file size is needed for each of {', '.join(KINDS)}")
    for kind, size_bytes in rules.large_bytes.items():
        if size_bytes <= 0:
            raise RulesRefused(f"the large-file size for {kind} must be more than 0")
    if not 0 < rules.leave_alone_from <= 1:
        raise RulesRefused("the importance cut-off must be more than 0 and at most 1")
    for name, entries in (("skip", rules.skip_rules), ("important", rules.important_rules)):
        for rule in entries:
            if not rule.strip() or rule != rule.strip():
                raise RulesRefused(f"a {name} rule cannot be empty or start or end with a space: '{rule}'")
            if rule in ("/", "*", "*/"):
                raise RulesRefused(f"the {name} rule '{rule}' would take in every file")
        if len(set(entries)) != len(entries):
            raise RulesRefused(f"a {name} rule is written twice")


def matching_rule(rules: tuple[str, ...], root: Path, path: Path) -> str | None:
    parts = [part.lower() for part in Path(path).relative_to(root).parts]
    folders, name = parts[:-1], parts[-1]
    for rule in rules:
        pattern = rule.lower()
        if pattern.endswith("/"):
            if any(fnmatchcase(folder, pattern[:-1]) for folder in folders):
                return rule
        elif any(fnmatchcase(part, pattern) for part in [*folders, name]):
            return rule
    return None


def skips_folder(rules: tuple[str, ...], name: str) -> bool:
    return any(fnmatchcase(name.lower(), rule.lower().removesuffix("/")) for rule in rules)


def skips_file(rules: tuple[str, ...], name: str) -> bool:
    return any(fnmatchcase(name.lower(), rule.lower()) for rule in rules if not rule.endswith("/"))
