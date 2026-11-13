from __future__ import annotations

from ffdrive.db.catalogue import Catalogue


def take_rebuild_lock(catalogue: Catalogue) -> None:
    """Inside a transaction: wait until no other process rebuilds the version links, then keep the others out until
    it ends, so a second rebuild reads what the first one wrote."""
    catalogue.connection.execute("SELECT pg_advisory_xact_lock(hashtext('ffdrive-versions'))")


def document_files(catalogue: Catalogue, kinds: tuple[str, ...], states: tuple[str, ...]) -> list[tuple]:
    """Every file of these kinds in these states, in a place or added in the app: (content id, path, revision,
    document number), by content and path."""
    return catalogue.connection.execute(
        "SELECT f.content_id, f.path, f.revision, f.doc_number FROM files f JOIN contents c ON c.id = f.content_id "
        "WHERE c.kind = ANY(%s) AND f.state = ANY(%s) ORDER BY f.content_id, f.path",
        (list(kinds), list(states))).fetchall()


def version_links(catalogue: Catalogue) -> list[tuple[int, int]]:
    """Every link between two versions, as (newer content, older content)."""
    return catalogue.connection.execute("SELECT newer_id, older_id FROM content_versions").fetchall()


def drop_version_links(catalogue: Catalogue, links: list[tuple[int, int]]) -> None:
    with catalogue.connection.cursor() as cursor:
        cursor.executemany("DELETE FROM content_versions WHERE newer_id = %s AND older_id = %s", links)


def add_version_links(catalogue: Catalogue, links: list[tuple[int, int]]) -> None:
    with catalogue.connection.cursor() as cursor:
        cursor.executemany("INSERT INTO content_versions (newer_id, older_id) VALUES (%s, %s) "
                           "ON CONFLICT DO NOTHING", links)


def older_versions_of(catalogue: Catalogue, content_ids: list[int]) -> set[int]:
    """The contents one version before any of these."""
    return {row[0] for row in catalogue.connection.execute(
        "SELECT older_id FROM content_versions WHERE newer_id = ANY(%s)", (content_ids,)).fetchall()}


def newer_versions_of(catalogue: Catalogue, content_ids: list[int]) -> set[int]:
    """The contents one version after any of these."""
    return {row[0] for row in catalogue.connection.execute(
        "SELECT newer_id FROM content_versions WHERE older_id = ANY(%s)", (content_ids,)).fetchall()}


def kind_and_path(catalogue: Catalogue, content_id: int) -> tuple[str, str | None]:
    """A content's kind, and the path it was added under, else the first path it has in a place."""
    return catalogue.connection.execute(
        "SELECT c.kind, COALESCE(c.added_path, (SELECT min(f.path) FROM files f WHERE f.content_id = c.id)) "
        "FROM contents c WHERE c.id = %s", (content_id,)).fetchone()


def recordings_showing(catalogue: Catalogue, content_id: int) -> list[tuple[int, float, int]]:
    """The other contents that show slides this one showed first: (content id, when it first shows one, how many of
    them it shows)."""
    return catalogue.connection.execute(
        "SELECT spans.content_id, min(spans.start_s), count(DISTINCT spans.slide_id) FROM spans "
        "JOIN slides ON slides.id = spans.slide_id WHERE slides.origin_content_id = %(id)s "
        "AND spans.content_id <> %(id)s GROUP BY spans.content_id", {"id": content_id}).fetchall()


def documents_shown(catalogue: Catalogue, content_id: int, kinds: tuple[str, ...]) -> list[tuple[int, float, int]]:
    """The contents of these kinds whose slides this one shows: (content id, when it first shows one, how many of
    them it shows)."""
    return catalogue.connection.execute(
        "SELECT slides.origin_content_id, min(spans.start_s), count(DISTINCT slides.id) FROM spans "
        "JOIN slides ON slides.id = spans.slide_id JOIN contents c ON c.id = slides.origin_content_id "
        "WHERE spans.content_id = %(id)s AND slides.origin_content_id <> %(id)s AND c.kind = ANY(%(kinds)s) "
        "GROUP BY slides.origin_content_id", {"id": content_id, "kinds": list(kinds)}).fetchall()


def slides_shown_by(catalogue: Catalogue, content_id: int) -> list[int]:
    """The slides this content shows on screen."""
    return [row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT slide_id FROM spans WHERE content_id = %s AND slide_id IS NOT NULL", (content_id,))]


def others_showing(catalogue: Catalogue, slide_id: int, content_id: int) -> list[int]:
    """The other contents that show this slide on screen."""
    return [row[0] for row in catalogue.connection.execute(
        "SELECT DISTINCT content_id FROM spans WHERE slide_id = %s AND content_id <> %s", (slide_id, content_id))]
