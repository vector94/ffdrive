"""Pure-NumPy damped bidirectional Personalized PageRank and interpretable path tracing."""

from __future__ import annotations

import heapq
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import numpy as np

from ffdrive.core.number_lock import GraphEdge, RelationKind


@dataclass(frozen=True, slots=True)
class ReasoningHop:
    """One directed traversal step along an active knowledge-graph edge."""

    from_thing_id: int
    to_thing_id: int
    relation_kind: RelationKind
    is_along_relation: bool
    edge_weight: float
    link_id: int = 0


@dataclass(frozen=True, slots=True)
class PprNodeResult:
    """Steady-state PPR score and shortest high-confidence reasoning chain for an entity."""

    thing_id: int
    ppr_score: float
    seed_weight: float
    hop_distance: int
    hops: tuple[ReasoningHop, ...]


class PprEngine:
    """Bidirectional damped Personalized PageRank with dangling-node mass conservation.

    1. Asymmetric edge propagation: primary direction gets `1.0 * w(e)` and reverse direction gets
       `reverse_damping * w(e)` so bottom-up queries (fault/part -> product/project) diffuse cleanly.
    2. Dangling-node mass conservation: zero-outdegree nodes redistribute mass back into `v0` on
       every iteration so total stationary mass `sum(r) == 1.0`.
    3. Hop-penalized maximum-probability Dijkstra traces the clearest reasoning chain per node.
    """

    def __init__(
        self,
        alpha: float = 0.85,
        reverse_damping: float = 0.65,
        max_iter: int = 40,
        tol: float = 1e-6,
        hop_penalty: float = 0.35,
    ) -> None:
        if not (0.0 < alpha < 1.0):
            raise ValueError(f"PPR damping factor alpha must be in (0, 1), got {alpha}.")
        if not (0.0 <= reverse_damping <= 1.0):
            raise ValueError(f"reverse_damping must be in [0, 1], got {reverse_damping}.")
        self._alpha = alpha
        self._reverse_damping = reverse_damping
        self._max_iter = max_iter
        self._tol = tol
        self._hop_penalty = hop_penalty

    def run(
        self,
        edges: Sequence[GraphEdge],
        seed_weights: Mapping[int, float],
        min_score: float = 1e-4,
    ) -> dict[int, PprNodeResult]:
        positive_seeds = {int(tid): float(w) for tid, w in seed_weights.items() if float(w) > 0.0}
        if not positive_seeds:
            return {}

        node_set: set[int] = set(positive_seeds.keys())
        for edge in edges:
            if edge.weight > 0.0:
                node_set.add(edge.thing_a_id)
                node_set.add(edge.thing_b_id)

        idx_to_tid = sorted(node_set)
        tid_to_idx = {tid: idx for idx, tid in enumerate(idx_to_tid)}
        n_nodes = len(idx_to_tid)

        v0 = np.zeros(n_nodes, dtype=np.float64)
        for tid, w in positive_seeds.items():
            v0[tid_to_idx[tid]] = w
        v0 /= float(v0.sum())

        adj: list[list[tuple[int, float, RelationKind, bool, float, int]]] = [[] for _ in range(n_nodes)]
        rows: list[int] = []
        cols: list[int] = []
        vals: list[float] = []
        out_sums = np.zeros(n_nodes, dtype=np.float64)

        for edge in edges:
            if edge.weight <= 0.0:
                continue
            head_tid = edge.thing_a_id if edge.is_forward else edge.thing_b_id
            tail_tid = edge.thing_b_id if edge.is_forward else edge.thing_a_id
            u_idx = tid_to_idx[head_tid]
            v_idx = tid_to_idx[tail_tid]

            fwd_w = float(edge.weight)
            adj[u_idx].append((v_idx, fwd_w, edge.dominant_relation, True, fwd_w, edge.link_id))
            rows.append(v_idx)
            cols.append(u_idx)
            vals.append(fwd_w)
            out_sums[u_idx] += fwd_w

            if self._reverse_damping > 0.0:
                rev_w = fwd_w * self._reverse_damping
                adj[v_idx].append((u_idx, rev_w, edge.dominant_relation, False, fwd_w, edge.link_id))
                rows.append(u_idx)
                cols.append(v_idx)
                vals.append(rev_w)
                out_sums[v_idx] += rev_w

        row_arr = np.asarray(rows, dtype=np.intp)
        col_arr = np.asarray(cols, dtype=np.intp)
        norm_val_arr = np.asarray(
            [val / out_sums[col_idx] for val, col_idx in zip(vals, cols, strict=True)],
            dtype=np.float64,
        )
        dangling_mask = out_sums <= 1e-12

        r = v0.copy()
        for _ in range(self._max_iter):
            step = np.zeros(n_nodes, dtype=np.float64)
            if norm_val_arr.size:
                np.add.at(step, row_arr, norm_val_arr * r[col_arr])
            dangling_mass = float(r[dangling_mask].sum())
            r_next = self._alpha * (step + dangling_mass * v0) + (1.0 - self._alpha) * v0
            if float(np.abs(r_next - r).sum()) < self._tol:
                r = r_next
                break
            r = r_next

        hop_dists, paths = self._trace_best_paths(idx_to_tid, v0, adj)

        results: dict[int, PprNodeResult] = {}
        for idx, score in enumerate(r):
            f_score = float(score)
            if f_score < min_score or idx not in hop_dists:
                continue
            tid = idx_to_tid[idx]
            results[tid] = PprNodeResult(
                thing_id=tid,
                ppr_score=round(f_score, 8),
                seed_weight=round(float(v0[idx]), 8),
                hop_distance=hop_dists[idx],
                hops=tuple(paths[idx]),
            )
        return results

    def trace_bounded_hops(
        self,
        edges: Sequence[GraphEdge],
        seeds: Iterable[int],
        max_hops: int = 2,
    ) -> dict[int, PprNodeResult]:
        """Fast O(deg^max_hops) shortest high-confidence path search without full-graph power iteration."""
        seed_list = sorted({int(tid) for tid in seeds})
        if not seed_list or not edges:
            return {}

        adj: dict[int, list[tuple[int, float, RelationKind, bool, float, int]]] = {}
        for edge in edges:
            if edge.weight <= 0.0:
                continue
            head_tid = edge.thing_a_id if edge.is_forward else edge.thing_b_id
            tail_tid = edge.thing_b_id if edge.is_forward else edge.thing_a_id
            fwd_w = float(edge.weight)
            adj.setdefault(head_tid, []).append((tail_tid, fwd_w, edge.dominant_relation, True, fwd_w, edge.link_id))
            if self._reverse_damping > 0.0:
                rev_w = fwd_w * self._reverse_damping
                adj.setdefault(tail_tid, []).append((head_tid, rev_w, edge.dominant_relation, False, fwd_w, edge.link_id))

        seed_prob = 1.0 / len(seed_list)
        init_cost = -math.log(max(seed_prob, 1e-6))
        best_cost: dict[int, float] = {}
        hop_dists: dict[int, int] = {}
        paths: dict[int, list[ReasoningHop]] = {}
        heap: list[tuple[float, int, int]] = []

        for tid in seed_list:
            best_cost[tid] = init_cost
            hop_dists[tid] = 0
            paths[tid] = []
            heapq.heappush(heap, (init_cost, 0, tid))

        while heap:
            cost, hops_so_far, u_tid = heapq.heappop(heap)
            if cost > best_cost.get(u_tid, math.inf) + 1e-12 or hops_so_far >= max_hops:
                continue
            for v_tid, dir_weight, rel_kind, is_along, raw_edge_w, link_id in adj.get(u_tid, ()):
                step_cost = self._hop_penalty - math.log(max(dir_weight, 1e-4))
                new_cost = cost + step_cost
                if new_cost + 1e-12 < best_cost.get(v_tid, math.inf):
                    best_cost[v_tid] = new_cost
                    hop_dists[v_tid] = hops_so_far + 1
                    hop = ReasoningHop(
                        from_thing_id=u_tid,
                        to_thing_id=v_tid,
                        relation_kind=rel_kind,
                        is_along_relation=is_along,
                        edge_weight=raw_edge_w,
                        link_id=link_id,
                    )
                    paths[v_tid] = [*paths[u_tid], hop]
                    heapq.heappush(heap, (new_cost, hops_so_far + 1, v_tid))

        return {
            tid: PprNodeResult(
                thing_id=tid,
                ppr_score=0.0,
                seed_weight=round(seed_prob if dist == 0 else 0.0, 8),
                hop_distance=dist,
                hops=tuple(paths[tid]),
            )
            for tid, dist in hop_dists.items()
            if 1 <= dist <= max_hops
        }

    def _trace_best_paths(
        self,
        idx_to_tid: list[int],
        v0: np.ndarray,
        adj: list[list[tuple[int, float, RelationKind, bool, float, int]]],
    ) -> tuple[dict[int, int], dict[int, list[ReasoningHop]]]:
        best_cost: dict[int, float] = {}
        hop_dists: dict[int, int] = {}
        paths: dict[int, list[ReasoningHop]] = {}
        heap: list[tuple[float, int, int]] = []

        for idx, seed_prob in enumerate(v0):
            if seed_prob > 0.0:
                init_cost = -math.log(max(float(seed_prob), 1e-6))
                best_cost[idx] = init_cost
                hop_dists[idx] = 0
                paths[idx] = []
                heapq.heappush(heap, (init_cost, 0, idx))

        while heap:
            cost, hops_so_far, u_idx = heapq.heappop(heap)
            if cost > best_cost.get(u_idx, math.inf) + 1e-12:
                continue

            u_tid = idx_to_tid[u_idx]
            for v_idx, dir_weight, rel_kind, is_along, raw_edge_w, link_id in adj[u_idx]:
                step_cost = self._hop_penalty - math.log(max(dir_weight, 1e-4))
                new_cost = cost + step_cost
                if new_cost + 1e-12 < best_cost.get(v_idx, math.inf):
                    best_cost[v_idx] = new_cost
                    hop_dists[v_idx] = hops_so_far + 1
                    hop = ReasoningHop(
                        from_thing_id=u_tid,
                        to_thing_id=idx_to_tid[v_idx],
                        relation_kind=rel_kind,
                        is_along_relation=is_along,
                        edge_weight=raw_edge_w,
                        link_id=link_id,
                    )
                    paths[v_idx] = [*paths[u_idx], hop]
                    heapq.heappush(heap, (new_cost, hops_so_far + 1, v_idx))

        return hop_dists, paths


def format_reasoning_path(node_res: PprNodeResult, thing_names: Mapping[int, str]) -> str:
    """Format a multi-hop PPR traversal into a human-readable arrow chain."""
    if not node_res.hops:
        name = thing_names.get(node_res.thing_id, f"#{node_res.thing_id}")
        return f"direct match: {name}"

    first_name = thing_names.get(node_res.hops[0].from_thing_id, f"#{node_res.hops[0].from_thing_id}")
    segments: list[str] = [first_name]
    for hop in node_res.hops:
        target_name = thing_names.get(hop.to_thing_id, f"#{hop.to_thing_id}")
        arrow = f"--[{hop.relation_kind}]-->" if hop.is_along_relation else f"<--[{hop.relation_kind}]--"
        segments.append(f"{arrow} {target_name}")
    return " ".join(segments)
