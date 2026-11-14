"""End-to-end PostgreSQL integration tests for the knowledge graph:
Stage 1 + Stage 2 ingestion, number-lock safety, same_topic file-relation projection,
export pack traversal, orphan pruning on delete, ACL-safe revision superseding,
cross-ACL edge isolation, WRONG tombstones, and multi-hop RAG.
"""

import re
from datetime import UTC, datetime

from conftest import place_with
from decks import make_deck
from ffdrive.core.models import PRESENT_STATES
from ffdrive.engines.embeddings.hashing import HashEmbedder
from ffdrive.engines.extractor.interface import EntityCandidate, ExtractionResult, RelationCandidate
from ffdrive.engines.search_index.interface import QueryVectors, SearchFilters
from ffdrive.export.group import check_choice, gather
from ffdrive.kg import store as kg_store
from ffdrive.kg.service import extract_pending_kg, sync_kg_file_relations
from ffdrive.processing.library import delete_results
from ffdrive.processing.pdfs import add_pdf
from ffdrive.search.ask import answer_question
from ffdrive.search.outbox import drain_outbox
from ffdrive.search.search import search_pieces
from ffdrive.search.vectors import embed_pending
from ffdrive.storage.inventory import Inventory
from ffdrive.storage.relation_map import neighbourhood, relations_among
from ffdrive.storage.relations import run_relations
from ffdrive.storage.scan import scan_place


class MemorySearchIndex:
    """In-memory SearchIndex protocol implementation for deterministic Stage 1 + Stage 2 RAG integration tests."""

    def __init__(self) -> None:
        self._docs: dict[int, dict] = {}

    def status(self) -> tuple[bool, str]:
        return True, "In-memory search index is ready."

    def ensure(self) -> None:
        return None

    def write(self, documents: dict[int, dict | None]) -> dict[int, str]:
        for pid, doc in documents.items():
            if doc is None:
                self._docs.pop(pid, None)
            else:
                self._docs[pid] = dict(doc)
        return {}

    def refresh(self) -> None:
        return None

    def query(
        self,
        text: str,
        vectors: QueryVectors | None,
        allowed: list[str],
        filters: SearchFilters,
        limit: int,
        *,
        codes: list[str] = (),
    ) -> list[tuple[int, float]]:
        allowed_set = set(allowed)
        q_tokens = {tok for tok in re.findall(r"[a-z0-9]+", text.lower()) if len(tok) >= 2}
        code_set = {c.lower() for c in codes}
        scored: list[tuple[int, float]] = []
        for pid, doc in self._docs.items():
            if not (set(doc.get("allowed_principals", ())) & allowed_set):
                continue
            if filters.places is not None and not (set(doc.get("place_names", ())) & set(filters.places)):
                continue
            if filters.kinds is not None and doc.get("content_kind") not in filters.kinds:
                continue
            doc_tokens = set(re.findall(r"[a-z0-9]+", str(doc.get("resolved_text", "")).lower()))
            doc_codes = {str(c).lower() for c in doc.get("exact_codes", ())}
            score = float(len(q_tokens & doc_tokens)) + 2.0 * float(len(code_set & doc_codes))
            if score > 0.0:
                scored.append((pid, score))
        scored.sort(key=lambda item: (-item[1], item[0]))
        return scored[:limit]

    def drop(self) -> None:
        self._docs.clear()


class ScriptedExtractor:
    """Deterministic test extractor returning scripted entities and relations by substring match."""

    model = "fake-extractor"

    def __init__(self, rules: list[tuple[str, ExtractionResult]]) -> None:
        self.rules = rules

    def status(self) -> tuple[bool, str]:
        return True, "Extractor is available."

    def extract(self, text: str, exact_codes=()) -> ExtractionResult:
        for needle, result in self.rules:
            if needle in text:
                return result
        return ExtractionResult()


def _doc(cat, path) -> int:
    return cat.get_slide(add_pdf(cat, path)[0]).origin_source_id


def _files_by_name(cat) -> dict[str, int]:
    return {row.path.name: row.id for row in Inventory(cat).files(PRESENT_STATES)}


def test_stage1_stage2_same_topic_projection_wrong_tombstone_and_delete_pruning(cat, tmp_path):
    team = tmp_path / "team"
    team.mkdir()
    roadmap = make_deck(team / "Radio 4490 Roadmap.pdf", ["Falcon Radio deployment schedule for Q4."])
    arch = make_deck(team / "Radio 4490 Spec.pdf", ["Radio 4490 integrates RF power amplifier PA-20."])
    fault = make_deck(team / "Thermal Memo.pdf", ["PA-20 suffers from PA thermal throttling above 55C."])
    sibling = make_deck(team / "Radio 4480 Spec.pdf", ["Radio 4480 uses legacy amplifier PA-10."])

    arch_cid = _doc(cat, arch)
    _doc(cat, roadmap)
    fault_cid = _doc(cat, fault)
    _doc(cat, sibling)
    scan_place(cat, team, name="Team")

    extractor = ScriptedExtractor([
        (
            "Falcon Radio deployment",
            ExtractionResult(entities=[EntityCandidate("Falcon Radio", "product")], relations=[]),
        ),
        (
            "Radio 4490 integrates",
            ExtractionResult(
                entities=[
                    EntityCandidate("Radio 4490", "product", ("Falcon Radio", "Radio 4480")),  # 4480 alias rejected!
                    EntityCandidate("PA-20", "part"),
                ],
                relations=[
                    RelationCandidate(
                        "Radio 4490",
                        "PA-20",
                        "has_part",
                        "Radio 4490 integrates RF power amplifier PA-20.",
                        0.9,
                    )
                ],
            ),
        ),
        (
            "PA thermal throttling",
            ExtractionResult(
                entities=[
                    EntityCandidate("PA-20", "part"),
                    EntityCandidate("PA thermal throttling", "topic"),
                ],
                relations=[
                    RelationCandidate(
                        "PA thermal throttling",
                        "PA-20",
                        "affects",
                        "PA-20 suffers from PA thermal throttling above 55C.",
                        0.85,
                    )
                ],
            ),
        ),
    ])

    stats = extract_pending_kg(cat, extractor, batch_size=25)
    assert stats.relations_accepted == 2
    assert stats.aliases_rejected >= 1  # Radio 4480 alias on Radio 4490 blocked by number lock!

    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    run_relations(cat, now)

    ids = _files_by_name(cat)
    # Roadmap mentions only Falcon Radio (merged into Radio 4490), yet connects 2 hops across PA-20 to Thermal Memo!
    roadmap_graph = neighbourhood(cat, ids["Radio 4490 Roadmap.pdf"], frozenset({"*"}))
    same_topic_edges = [e for e in roadmap_graph.edges if e.kind == "same_topic"]
    assert any(
        {e.from_file, e.to_file} == {ids["Radio 4490 Roadmap.pdf"], ids["Thermal Memo.pdf"]}
        for e in same_topic_edges
    )
    assert all(ids["Radio 4480 Spec.pdf"] not in (e.from_file, e.to_file) for e in same_topic_edges)
    raw_rels = relations_among(cat, {ids["Radio 4490 Roadmap.pdf"], ids["Thermal Memo.pdf"]})
    assert any(kind == "same_topic" and source == "kg" for _, _, kind, _, _, source in raw_rels)

    # Export pack gathering follows the KG-projected same_topic relation across files.
    choice = check_choice([ids["Radio 4490 Roadmap.pdf"]], steps=1, kinds=["same_topic"], min_strength=0.1, newest_only=True)
    exported = gather(cat, choice, viewer="engineer", principals=frozenset({"*"}))
    exported_names = {member.main.path.name for member in exported.documents}
    assert "Thermal Memo.pdf" in exported_names
    assert "Radio 4480 Spec.pdf" not in exported_names

    # Mark (Radio 4490, PA-20) as WRONG -> tombstones the link and severs Roadmap <-> Thermal Memo!
    r4490 = kg_store.find_thing_by_alias(cat, "Radio 4490")
    pa20 = kg_store.find_thing_by_alias(cat, "PA-20")
    assert r4490 is not None and pa20 is not None
    kg_store.mark_pair_wrong(cat, r4490.id, pa20.id, actor="engineer", reason="wrong board rev")
    sync_kg_file_relations(cat, now)
    after_wrong = relations_among(cat, {ids["Radio 4490 Roadmap.pdf"], ids["Thermal Memo.pdf"]})
    assert not [r for r in after_wrong if r[2] == "same_topic"]

    # Reset back to auto and delete Thermal Memo -> PA thermal throttling orphan Thing is pruned!
    for lid in kg_store.all_link_ids(cat):
        kg_store.set_link_curation(cat, lid, "auto", actor="engineer")
    delete_results(cat, fault_cid, data_dir=tmp_path / "data", out_dir=tmp_path / "out")
    assert kg_store.find_thing_by_alias(cat, "PA thermal throttling") is None
    assert arch_cid is not None


def test_restricted_newer_revision_preserves_public_graph_link_without_cross_acl_leakage(
    cat, tmp_path, fake_decision, fake_writer
):
    index = MemorySearchIndex()
    rev_b = make_deck(tmp_path / "Radio Guide Rev B.pdf", ["Radio 4490 integrates RF module PA-20."])
    rev_c = make_deck(tmp_path / "Radio Guide Rev C.pdf", ["Radio 4490 moves to RF module PA-30."])
    memo = make_deck(tmp_path / "Field Advisory.pdf", ["PA-20 exhibits severe PA thermal throttling at high load."])
    pa30_note = make_deck(tmp_path / "PA30 Public Sheet.pdf", ["PA-30 nominal supply voltage is 48V."])

    scan_place(cat, place_with(tmp_path / "open", rev_b, memo, pa30_note), name="open")
    scan_place(cat, place_with(tmp_path / "hr", rev_c), name="hr")
    Inventory(cat).set_place_access("hr", ["hr"])

    _doc(cat, rev_b)
    _doc(cat, rev_c)
    memo_cid = _doc(cat, memo)
    pa30_cid = _doc(cat, pa30_note)

    extractor = ScriptedExtractor([
        (
            "module PA-20",
            ExtractionResult(
                entities=[EntityCandidate("Radio 4490", "product"), EntityCandidate("PA-20", "part")],
                relations=[
                    RelationCandidate(
                        "Radio 4490", "PA-20", "has_part", "Radio 4490 integrates RF module PA-20.", 0.9
                    )
                ],
            ),
        ),
        (
            "module PA-30",
            ExtractionResult(
                entities=[EntityCandidate("Radio 4490", "product"), EntityCandidate("PA-30", "part")],
                relations=[
                    RelationCandidate("Radio 4490", "PA-30", "has_part", "Radio 4490 moves to RF module PA-30.", 0.9)
                ],
            ),
        ),
        (
            "PA thermal throttling",
            ExtractionResult(
                entities=[EntityCandidate("PA-20", "part"), EntityCandidate("PA thermal throttling", "topic")],
                relations=[
                    RelationCandidate(
                        "PA thermal throttling",
                        "PA-20",
                        "affects",
                        "PA-20 exhibits severe PA thermal throttling at high load.",
                        0.88,
                    )
                ],
            ),
        ),
        (
            "PA-30 nominal",
            ExtractionResult(entities=[EntityCandidate("PA-30", "part")], relations=[]),
        ),
    ])
    extract_pending_kg(cat, extractor, batch_size=25)
    embed_pending(cat, HashEmbedder(), tmp_path / "data")
    drain_outbox(cat, index)

    # Guest cannot open Rev C ('hr'):
    # 1. Rev B's Radio 4490 -> PA-20 link remains active and recalls Field Advisory across 2 hops!
    # 2. Rev C's restricted Radio 4490 -> PA-30 link MUST NOT leak into guest's search hits, trace paths, or public map!
    guest_res = search_pieces(cat, index, HashEmbedder(), "Radio 4490", principals=frozenset({"guest"}))
    guest_cids = {h.content_id for h in guest_res.hits}
    assert memo_cid in guest_cids
    assert pa30_cid not in guest_cids
    graph_steps = [s for s in guest_res.steps if s.get("step") == "graph"]
    assert graph_steps
    assert all("PA-30" not in path for s in graph_steps for path in s.get("paths", []))

    now = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    run_relations(cat, now)
    ids = _files_by_name(cat)
    pub_graph = neighbourhood(cat, ids["Radio Guide Rev B.pdf"], frozenset({"*"}))
    assert all(ids["PA30 Public Sheet.pdf"] not in (e.from_file, e.to_file) for e in pub_graph.edges)

    ans = answer_question(
        cat,
        index,
        HashEmbedder(),
        "What thermal issue affects Radio 4490?",
        principals=frozenset({"guest"}),
        decision=fake_decision(),
        writer=fake_writer("Radio 4490 uses PA-20 [1], which exhibits PA thermal throttling [2]."),
    )
    assert ans.status == "answered"
    assert len(ans.citations) == 2

    # Once 'hr' becomes public ('*'), set_place_access reconciles thing_links so Rev C replaces Rev B's PA-20 link!
    Inventory(cat).set_place_access("hr", ["*"])
    drain_outbox(cat, index)
    after_public = search_pieces(cat, index, HashEmbedder(), "Radio 4490", principals=frozenset({"guest"}))
    assert memo_cid not in {h.content_id for h in after_public.hits}
    assert pa30_cid in {h.content_id for h in after_public.hits}
