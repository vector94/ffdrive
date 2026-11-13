import type { RelationGraphReply } from "../api/client";

export const RINGS = [0, 130, 235, 315]; // centre, first ring, second ring, earlier centres now farther away
export const VIEW = 345; // canvas spans from -VIEW to VIEW

export type Point = { x: number; y: number };

/** Places the relation graph in concentric rings: focus at the centre, first-step files spaced evenly around ring 1,
 * second-step files grouped within the angular sector of their ring-1 parent, and earlier centres now beyond two steps
 * on ring 3 aligned with any visible neighbour. Starts at twelve o'clock and moves clockwise. */
export function layout(graph: RelationGraphReply): Map<number, Point> {
  const at = new Map<number, Point>();
  const angleOf = new Map<number, number>();
  const place = (id: number, ring: number, angle: number) => {
    angleOf.set(id, angle);
    at.set(id, { x: RINGS[ring] * Math.cos(angle), y: RINGS[ring] * Math.sin(angle) });
  };
  place(graph.focus, 0, -Math.PI / 2);
  const first = graph.nodes.filter((node) => node.depth === 1);
  const share = (2 * Math.PI) / Math.max(1, first.length);
  first.forEach((node, i) => place(node.file_id, 1, -Math.PI / 2 + i * share));
  for (const parent of first) {
    const children = graph.nodes.filter((node) => node.depth === 2 && node.via === parent.file_id);
    const middle = angleOf.get(parent.file_id)!;
    const width = Math.min(share, Math.PI / 2) * 0.8;
    children.forEach((node, i) =>
      place(node.file_id, 2, middle + (children.length === 1 ? 0 : -width / 2 + (i * width) / (children.length - 1))));
  }
  const far = graph.nodes.filter((node) => node.depth === null);
  far.forEach((node, i) => {
    const near = graph.edges.find((edge) => (edge.from_file === node.file_id && angleOf.has(edge.to_file))
      || (edge.to_file === node.file_id && angleOf.has(edge.from_file)));
    const other = near && (near.from_file === node.file_id ? near.to_file : near.from_file);
    place(node.file_id, 3,
      other !== undefined ? angleOf.get(other)! : -Math.PI / 2 + ((i + 1) * Math.PI) / (far.length + 1));
  });
  return at;
}
