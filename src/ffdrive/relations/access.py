from __future__ import annotations

from collections.abc import Iterable

from ffdrive.db import relations as db
from ffdrive.db.catalogue import Catalogue
from ffdrive.db.inventory import UnknownPlaceError

EVERYONE = "*"


class AccessRefused(ValueError):
    pass


def principals_for(catalogue: Catalogue, who: str | Iterable[str]) -> frozenset[str]:
    names = [who] if isinstance(who, str) else list(who)
    return db.resolve_principals(catalogue, names)


def visible_places(catalogue: Catalogue, who: str | Iterable[str]) -> set[int]:
    names = [who] if isinstance(who, str) else list(who)
    return db.visible_places(catalogue, names)


def place_access(catalogue: Catalogue) -> list[tuple[str, list[str]]]:
    return db.place_access(catalogue)


def set_place_access(catalogue: Catalogue, name: str, viewers: list[str]) -> list[str]:
    cleaned = [viewer.strip() for viewer in viewers]
    if any(not viewer or "," in viewer for viewer in cleaned):
        raise AccessRefused("each viewer is one name of a person or a group, with no commas")
    if len({viewer.lower() for viewer in cleaned}) != len(cleaned):
        raise AccessRefused("a viewer is written twice")
    if not db.set_place_viewers(catalogue, name, cleaned):
        raise UnknownPlaceError(f"no place called '{name}'")
    return cleaned
