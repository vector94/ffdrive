import { useState, type KeyboardEvent } from "react";
import type { ContentKind, GraphEdgeReply, GraphNodeReply, RelationGraphReply } from "../../api/client";
import { size } from "../../lib/format";
import { layout, RINGS, VIEW, type Point } from "../../lib/graphLayout";

export const KINDS: { kind: ContentKind; label: string }[] = [
  { kind: "document", label: "Document" },
  { kind: "pdf", label: "PDF" },
  { kind: "pptx", label: "Deck" },
  { kind: "recording", label: "Recording" },
  { kind: "image", label: "Picture" },
  { kind: "other", label: "Other" },
];

export const RELATIONS: Record<string, { label: string; dash: string }> = {
  same_content: { label: "Same content", dash: "" },
  version_of: { label: "Version of", dash: "10 5" },
  shares_slides: { label: "Shares slides", dash: "6 4" },
  mentions: { label: "Mentions", dash: "10 4 2 4" },
  part_of: { label: "Part of", dash: "2 4" },
  same_topic: { label: "Same topic", dash: "4 3" },
};

export const kindLabel = (kind: string) => KINDS.find((k) => k.kind === kind)?.label ?? "Other";

/** Shape for a file kind centred at (0, 0) with approximate radius `r`. */
export function Shape({ kind, r, className = "" }: { kind: string; r: number; className?: string }) {
  if (kind === "pdf") {
    return <rect x={-r * 0.85} y={-r * 0.85} width={r * 1.7} height={r * 1.7} rx={2} className={className} />;
  }
  if (kind === "pptx") {
    return <rect x={-r * 1.1} y={-r * 0.72} width={r * 2.2} height={r * 1.44} rx={2.5} className={className} />;
  }
  if (kind === "recording") {
    return <path d={`M0 ${-r * 1.1} L${r * 1.05} ${r * 0.75} L${-r * 1.05} ${r * 0.75} Z`} className={className} />;
  }
  if (kind === "image") {
    return <path d={`M0 ${-r * 1.15} L${r * 1.15} 0 L0 ${r * 1.15} L${-r * 1.15} 0 Z`} className={className} />;
  }
  if (kind === "other") {
    const corners = Array.from({ length: 6 }, (_, i) => {
      const a = (Math.PI / 3) * i + Math.PI / 6;
      return `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
    });
    return <path d={`M${corners.join(" L")} Z`} className={className} />;
  }
  return <circle r={r} className={className} />;
}

/** Two-step relation map: focus file at the centre, related files up to two steps away on concentric rings, and
 * earlier centres kept on the map. Clicking a file moves the centre to it. */
export function RelationGraph({ graph, trail, onPick }: {
  graph: RelationGraphReply;
  trail: number[];
  onPick: (fileId: number) => void;
}) {
  const [pointing, setPointing] = useState<number | null>(null);
  const at = layout(graph);
  const byId = new Map(graph.nodes.map((node) => [node.file_id, node]));
  const pairs = strongestPerPair(graph.edges);
  const focus = byId.get(graph.focus)!;
  const pointed = pointing === null ? undefined : byId.get(pointing);

  return (
    <div>
      <Legend />
      <div className="relative mt-3">
        <svg viewBox={`${-VIEW} ${-VIEW} ${2 * VIEW} ${2 * VIEW}`} className="mx-auto block max-h-[640px] w-full"
          role="group" aria-label={`Files related to ${focus.name}, up to two steps away`}>
          <defs>
            <marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7"
              orient="auto-start-reverse">
              <path d="M0 0 L10 5 L0 10 Z" className="fill-muted" />
            </marker>
          </defs>
          {[1, 2].map((ring) => (
            <circle key={ring} r={RINGS[ring]} className="fill-none stroke-line" strokeDasharray="2 6" />
          ))}
          {pairs.map((edge) => {
            const from = at.get(edge.from_file);
            const to = at.get(edge.to_file);
            if (!from || !to) return null;
            const [a, b] = shortened(from, to, radius(byId.get(edge.from_file)!, graph.focus),
              radius(byId.get(edge.to_file)!, graph.focus) + (edge.directed ? 4 : 0));
            const lit = pointing !== null && (edge.from_file === pointing || edge.to_file === pointing);
            return (
              <line key={`${edge.from_file}-${edge.to_file}`} x1={a.x} y1={a.y} x2={b.x} y2={b.y}
                className={lit ? "stroke-ink" : "stroke-muted"} strokeOpacity={lit ? 1 : 0.7}
                strokeWidth={1 + 2 * edge.strength} strokeDasharray={RELATIONS[edge.kind]?.dash}
                markerEnd={edge.directed ? "url(#arrow)" : undefined} />
            );
          })}
          {graph.nodes.map((node) => {
            const point = at.get(node.file_id)!;
            const isFocus = node.file_id === graph.focus;
            const earlier = trail.includes(node.file_id);
            const labelled = isFocus || node.depth === 1 || earlier || node.file_id === pointing;
            const pick = () => { if (!isFocus) onPick(node.file_id); };
            const keys = (event: KeyboardEvent) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                pick();
              }
            };
            return (
              <g key={node.file_id} transform={`translate(${point.x} ${point.y})`} role="button"
                tabIndex={0} aria-label={`${node.name}, ${kindLabel(node.kind)} in ${node.place}${isFocus ? ", in focus"
                  : earlier ? ", looked at before" : ""}`} aria-current={isFocus ? "true" : undefined}
                className={`outline-none ${isFocus ? "" : "cursor-pointer"}`} onClick={pick} onKeyDown={keys}
                onMouseEnter={() => setPointing(node.file_id)} onMouseLeave={() => setPointing(null)}
                onFocus={() => setPointing(node.file_id)} onBlur={() => setPointing(null)}>
                <circle r={radius(node, graph.focus) + 10} className="fill-transparent" />
                {earlier && <circle r={radius(node, graph.focus) + 6} className="fill-none stroke-cobalt" strokeWidth={2}
                  strokeDasharray="3 3" />}
                <Shape kind={node.kind} r={radius(node, graph.focus)}
                  className={isFocus ? "fill-cobalt stroke-surface" : node.file_id === pointing
                    ? "fill-cobalt-soft stroke-cobalt" : `fill-surface ${node.depth === 2 ? "stroke-muted" : "stroke-ink"}`} />
                {labelled && (
                  <text y={radius(node, graph.focus) + 15} textAnchor="middle"
                    className={`fill-ink text-[12px] ${isFocus ? "font-semibold" : ""}`}>{short(node.name)}</text>
                )}
                {node.more > 0 && (
                  <text x={radius(node, graph.focus) + 4} y={-radius(node, graph.focus)}
                    className="fill-muted text-[11px]">
                    {`+${node.more}`}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
        {pointed && <Tip node={pointed} point={at.get(pointed.file_id)!} focus={pointed.file_id === graph.focus} />}
      </div>
      <Connections graph={graph} byId={byId} onPick={onPick} />
    </div>
  );
}

function Legend() {
  return (
    <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm text-muted">
      <ul className="flex flex-wrap gap-x-4 gap-y-1" aria-label="File kinds">
        {KINDS.map(({ kind, label }) => (
          <li key={kind} className="flex items-center gap-1.5">
            <svg viewBox="-10 -10 20 20" className="size-4" aria-hidden="true">
              <Shape kind={kind} r={6.5} className="fill-surface stroke-ink" />
            </svg>
            {label}
          </li>
        ))}
      </ul>
      <ul className="flex flex-wrap gap-x-4 gap-y-1" aria-label="Relations">
        {Object.entries(RELATIONS).map(([kind, { label, dash }]) => (
          <li key={kind} className="flex items-center gap-1.5">
            <svg viewBox="0 0 28 8" className="h-2 w-7" aria-hidden="true">
              <line x1="0" y1="4" x2="28" y2="4" className="stroke-muted" strokeWidth={2} strokeDasharray={dash} />
            </svg>
            {label}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Tip({ node, point, focus }: { node: GraphNodeReply; point: Point; focus: boolean }) {
  const left = ((point.x + VIEW) / (2 * VIEW)) * 100;
  const top = ((point.y + VIEW) / (2 * VIEW)) * 100;
  return (
    <div role="tooltip" style={{ left: `${left}%`, top: `${top}%` }}
      className="pointer-events-none absolute z-10 mt-6 max-w-72 -translate-x-1/2 rounded-md border border-line bg-surface px-3 py-2 text-sm shadow-md">
      <p className="font-medium break-all">{node.name}</p>
      <p className="text-muted break-all">{`${kindLabel(node.kind)} · ${size(node.size_bytes)} · ${node.place}`}</p>
      <p className="text-muted break-all">{node.path}</p>
      <p className="mt-1">{focus ? "In focus" : "Click to put it in focus"}
        {node.more > 0 ? ` · ${node.more} more ${node.more === 1 ? "connection" : "connections"} beyond this map` : ""}</p>
    </div>
  );
}

function Connections({ graph, byId, onPick }: {
  graph: RelationGraphReply;
  byId: Map<number, GraphNodeReply>;
  onPick: (fileId: number) => void;
}) {
  const own = graph.edges.filter((edge) => edge.from_file === graph.focus || edge.to_file === graph.focus);
  const focus = byId.get(graph.focus)!;
  return (
    <section aria-label={`Connections of ${focus.name}`} className="mt-4">
      <h3 className="font-semibold">{`Connections of ${focus.name}`}</h3>
      {!own.length ? <p className="text-muted">No connections worked out for this file yet.</p> : (
        <ul className="mt-2 grid gap-1.5 text-sm">
          {own.filter((edge, i) => !own.slice(0, i).some((earlier) => reverses(earlier, edge))).map((edge) => {
            const other = byId.get(edge.from_file === graph.focus ? edge.to_file : edge.from_file)!;
            // the same link both ways, such as two versions mentioning the same document, is one row
            const both = own.some((another) => reverses(another, edge));
            const direction = !edge.directed ? "" : both ? " ↔ " : edge.from_file === graph.focus ? " → " : " ← ";
            return (
              <li key={`${edge.from_file}-${edge.to_file}-${edge.kind}`} className="flex flex-wrap gap-x-2">
                <span className="font-medium">{`${RELATIONS[edge.kind]?.label ?? edge.kind}${direction}`}</span>
                <button type="button" onClick={() => onPick(other.file_id)} className="text-cobalt underline break-all">
                  {other.name}
                </button>
                <span className="text-muted">
                  {`${Math.round(edge.strength * 100)}% · ${edge.evidence}`}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function strongestPerPair(edges: GraphEdgeReply[]): GraphEdgeReply[] {
  const seen = new Set<string>();
  return edges.filter((edge) => {
    const key = [edge.from_file, edge.to_file].sort((a, b) => a - b).join("-");
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

const radius = (node: GraphNodeReply, focus: number) => (node.file_id === focus ? 15 : node.depth === 2 ? 8 : 10);

function shortened(from: Point, to: Point, startGap: number, endGap: number): [Point, Point] {
  const length = Math.hypot(to.x - from.x, to.y - from.y) || 1;
  const ux = (to.x - from.x) / length;
  const uy = (to.y - from.y) / length;
  return [{ x: from.x + ux * startGap, y: from.y + uy * startGap }, { x: to.x - ux * endGap, y: to.y - uy * endGap }];
}

// the start and the end of a long name: versions such as "…final.pptx" and "…final2.pptx" differ only at the end
const short = (name: string) => (name.length > 24 ? `${name.slice(0, 10)}…${name.slice(-13)}` : name);

/** Whether `one` is `other` the other way round: the same kind of link between the same two files. */
const reverses = (one: GraphEdgeReply, other: GraphEdgeReply) =>
  one !== other && one.kind === other.kind && one.from_file === other.to_file && one.to_file === other.from_file;
