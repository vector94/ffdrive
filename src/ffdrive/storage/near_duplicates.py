"""Near-duplicate and superseded document revisions across scanned places.

Exact byte/content copies live in `duplicates.py` (N1.3). This module reports distinct contents that are either:
1. Linked revisions of the same document (`content_versions`, e.g. Ericsson `6/221 09-ABC 100 0001` Rev A vs Rev B), or
2. Processed decks/PDFs with high asymmetric slide containment (>= 50% of the smaller deck's slides shared).

When both contents have been read slide by slide, exact diff counts (`unchanged`, `changed`, `added`, `removed`) and
whether the older deck is a pure unchanged subset are included so the admin can compare before deciding.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from ffdrive.core.catalogue import Catalogue
from ffdrive.core.models import FileRow
from ffdrive.processing.versions import DOCUMENT_KINDS, SHARED_DISTANCE, without_template
from ffdrive.storage.duplicates import _keep_rank
from ffdrive.storage.inventory import Inventory

MIN_SLIDE_CONTAINMENT = 0.5


@dataclass(frozen=True)
class NearDuplicatePair:
    older_content_id: int
    newer_content_id: int
    older_file: FileRow
    newer_file: FileRow
    older_revision: str | None
    newer_revision: str | None
    doc_number: str | None
    older_slides: int
    newer_slides: int
    unchanged_slides: int | None
    changed_slides: int | None
    added_slides: int | None
    removed_slides: int | None
    containment_share: float | None  # share of older's slides paired (unchanged + changed) in newer
    pure_subset: bool  # True only when slides were read and 100% of older's slides exist unchanged in newer
    relation: str  # "version" or "shared_slides"
    in_library: bool = False

    @property
    def shared_slides(self) -> int:
        return int(self.unchanged_slides or 0)

    @property
    def similarity(self) -> float:
        return float(self.containment_share or 0.0)

    @property
    def summary(self) -> str:
        parts: list[str] = []
        if self.older_revision or self.newer_revision:
            rev_txt = f"Rev {self.older_revision or '?'} → Rev {self.newer_revision or '?'}"
            if self.doc_number:
                rev_txt += f" ({self.doc_number})"
            parts.append(rev_txt)
        elif self.doc_number:
            parts.append(f"Document {self.doc_number}")
        if self.unchanged_slides is not None:
            diff_bits = [f"{self.unchanged_slides} unchanged"]
            if self.changed_slides:
                diff_bits.append(f"{self.changed_slides} changed")
            if self.added_slides:
                diff_bits.append(f"{self.added_slides} added")
            if self.removed_slides:
                diff_bits.append(f"{self.removed_slides} removed")
            parts.append(", ".join(diff_bits))
        elif not parts:
            parts.append("Linked document revision")
        return "; ".join(parts)


def find_near_duplicates(catalogue: Catalogue) -> list[NearDuplicatePair]:
    """Return near-duplicate / revision pairs among active PDFs and PowerPoint decks in scanned places."""
    active_docs = [
        row for row in Inventory(catalogue).files(("active",))
        if row.content_id is not None and catalogue_kind(catalogue, row.content_id) in DOCUMENT_KINDS
    ]
    by_content: dict[int, list[FileRow]] = defaultdict(list)
    for row in active_docs:
        assert row.content_id is not None
        by_content[row.content_id].append(row)
    if len(by_content) < 2:
        return []

    rep: dict[int, FileRow] = {cid: sorted(rows, key=_keep_rank)[0] for cid, rows in by_content.items()}
    pairs_seen: set[tuple[int, int]] = set()
    results: list[NearDuplicatePair] = []

    # 1. Explicit revision links (from document number or stem + revision).
    version_rows = catalogue.connection.execute(
        "SELECT older_id, newer_id FROM content_versions ORDER BY newer_id, older_id"
    ).fetchall()
    for older_id, newer_id in version_rows:
        if older_id in rep and newer_id in rep and (older_id, newer_id) not in pairs_seen:
            pairs_seen.add((older_id, newer_id))
            results.append(_build_pair(catalogue, int(older_id), int(newer_id), rep[int(older_id)], rep[int(newer_id)], "version"))

    # 2. High asymmetric slide containment among processed decks/PDFs not already linked as versions.
    slide_ids_by_doc = {cid: catalogue.slides_of_source(cid) for cid in rep}
    processed_ids = [cid for cid, sids in slide_ids_by_doc.items() if len(sids) >= 2]
    if len(processed_ids) >= 2:
        from ffdrive.core.words import same_words

        records = {cid: [catalogue.get_slide(sid) for sid in slide_ids_by_doc[cid]] for cid in processed_ids}
        clean_words = {cid: without_template(records[cid]) for cid in processed_ids}

        for i, cid_a in enumerate(processed_ids):
            for cid_b in processed_ids[i + 1 :]:
                if (cid_a, cid_b) in pairs_seen or (cid_b, cid_a) in pairs_seen:
                    continue
                smaller_id, larger_id = (
                    (cid_a, cid_b)
                    if (len(records[cid_a]), -rep[cid_a].size_bytes) <= (len(records[cid_b]), -rep[cid_b].size_bytes)
                    else (cid_b, cid_a)
                )
                shared = 0
                for s_small in records[smaller_id]:
                    w_small = clean_words[smaller_id].get(s_small.id, s_small.text)
                    if any(
                        (s_small.phash ^ s_large.phash).bit_count() <= SHARED_DISTANCE
                        and same_words(w_small, clean_words[larger_id].get(s_large.id, s_large.text))
                        for s_large in records[larger_id]
                    ):
                        shared += 1
                if shared / len(records[smaller_id]) >= MIN_SLIDE_CONTAINMENT:
                    pairs_seen.add((smaller_id, larger_id))
                    results.append(
                        _build_pair(catalogue, smaller_id, larger_id, rep[smaller_id], rep[larger_id], "shared_slides")
                    )

    return sorted(results, key=lambda p: (-p.older_file.size_bytes, str(p.newer_file.path), str(p.older_file.path)))


def catalogue_kind(catalogue: Catalogue, content_id: int) -> str | None:
    row = catalogue.connection.execute("SELECT kind FROM contents WHERE id = %s", (content_id,)).fetchone()
    return row[0] if row else None


def _build_pair(catalogue: Catalogue, older_id: int, newer_id: int, older_file: FileRow, newer_file: FileRow,
                relation: str) -> NearDuplicatePair:
    older_sids = catalogue.slides_of_source(older_id)
    newer_sids = catalogue.slides_of_source(newer_id)
    unchanged = changed = added = removed = None
    containment: float | None = None
    pure_subset = False
    if older_sids and newer_sids:
        from ffdrive.processing.versions import diff_versions

        diff = diff_versions(catalogue, older_id, newer_id)
        unchanged = sum(1 for d in diff if d.change == "unchanged")
        changed = sum(1 for d in diff if d.change == "changed")
        added = sum(1 for d in diff if d.change == "added")
        removed = sum(1 for d in diff if d.change == "removed")
        containment = round((unchanged + changed) / len(older_sids), 4)
        pure_subset = (changed == 0 and removed == 0 and unchanged == len(older_sids))

    return NearDuplicatePair(
        older_content_id=older_id,
        newer_content_id=newer_id,
        older_file=older_file,
        newer_file=newer_file,
        older_revision=older_file.revision,
        newer_revision=newer_file.revision,
        doc_number=newer_file.doc_number or older_file.doc_number,
        older_slides=len(older_sids),
        newer_slides=len(newer_sids),
        unchanged_slides=unchanged,
        changed_slides=changed,
        added_slides=added,
        removed_slides=removed,
        containment_share=containment,
        pure_subset=pure_subset,
        relation=relation,
        in_library=(newer_id in catalogue.in_library([older_id, newer_id])),
    )
