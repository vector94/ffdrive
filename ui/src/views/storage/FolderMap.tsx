import { useEffect, useMemo, useState } from "react";
import { getJson, messageOf, sendJson, type ContentKind, type FileLeafReply, type FolderNodeReply,
  type MarkImportantReply, type PlaceTreeReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Section } from "../../components/Section";
import { count, size } from "../../lib/format";

const ALL_PLACES = "__all__";
const MAX_RINGS = 3;
const MORE_PAGE = 50; // how many more files the list fetches each time
const MIN_SLICE_RAD = 0.022; // ~1.25°: smaller items merge into a single "Smaller items" arc like DaisyDisk

const KIND_META: Record<ContentKind, { label: string; fill: string; swatch: string }> = {
  recording: { label: "Recording", fill: "var(--color-recording)", swatch: "bg-recording" },
  pdf: { label: "PDF", fill: "var(--color-pdf)", swatch: "bg-pdf" },
  pptx: { label: "PowerPoint", fill: "var(--color-pptx)", swatch: "bg-pptx" },
  document: { label: "Document", fill: "var(--color-document)", swatch: "bg-document" },
  image: { label: "Picture", fill: "var(--color-image)", swatch: "bg-image" },
  other: { label: "Other", fill: "var(--color-other)", swatch: "bg-other" },
};

const RINGS: readonly { inner: number; outer: number; opacity: number }[] = [
  { inner: 58, outer: 96, opacity: 1 },
  { inner: 99, outer: 130, opacity: 0.82 },
  { inner: 133, outer: 154, opacity: 0.65 },
];

interface FocusTarget {
  place: string; // place name, or ALL_PLACES
  path: string; // "" for root of that place
}

interface ArcSlice {
  key: string;
  name: string;
  bytes: number;
  files: number;
  kind: ContentKind;
  depth: number; // 1..3
  startAngle: number;
  endAngle: number;
  drillTo: FocusTarget | null;
  isFolder: boolean;
  isSmallerGroup?: boolean;
}

interface BreakdownEntry {
  key: string;
  name: string;
  bytes: number;
  files: number;
  kind: ContentKind;
  isFolder: boolean;
  drillTo: FocusTarget | null;
  subtitle: string;
  loadMore?: boolean; // smaller files not listed yet; a click fetches one more page
  mark?: Mark; // what the administrator marks important with this row's button
}

/** A file or folder of a place to mark important, with how many of its files are marked already. */
interface Mark {
  place: string;
  path: string; // relative to the place's folder; "" the place itself
  important: number;
  files: number;
}

export function FolderMap({
  trees,
  error,
  preferredPlace,
  onMarked,
}: {
  trees: PlaceTreeReply[] | undefined;
  error: unknown;
  preferredPlace?: string;
  onMarked: () => void; // a file or folder was marked important or unmarked
}) {
  const [focus, setFocus] = useState<FocusTarget>({ place: ALL_PLACES, path: "" });
  const [hoveredKey, setHoveredKey] = useState<string | null>(null);

  // When a scan completes, jump straight to that scanned place's root folder.
  useEffect(() => {
    if (preferredPlace) {
      setFocus({ place: preferredPlace, path: "" });
      setHoveredKey(null);
    }
  }, [preferredPlace]);

  const resolvedFocus = useMemo<FocusTarget>(() => {
    if (!trees?.length) return { place: ALL_PLACES, path: "" };
    if (trees.length === 1) {
      const only = trees[0].name;
      return focus.place === only ? focus : { place: only, path: "" };
    }
    if (focus.place !== ALL_PLACES && !trees.some((t) => t.name === focus.place)) {
      return { place: ALL_PLACES, path: "" };
    }
    return focus;
  }, [trees, focus]);

  const { current, breadcrumbs, parentTarget } = useMemo(
    () => resolveView(trees ?? [], resolvedFocus),
    [trees, resolvedFocus],
  );

  const slices = useMemo(
    () => (current && current.bytes > 0 ? buildSunburst(current, resolvedFocus, trees ?? []) : []),
    [current, resolvedFocus, trees],
  );

  // Smaller files of the current folder the tree left out: pages fetched so far, by folder. A new scan clears them.
  const [more, setMore] = useState<Record<string, FileLeafReply[]>>({});
  const [loadingMore, setLoadingMore] = useState(false);
  const [moreError, setMoreError] = useState<string | null>(null);
  useEffect(() => {
    setMore({});
    setMoreError(null);
  }, [trees]);
  const folderKey = `${resolvedFocus.place}\n${current?.path ?? ""}`;
  const extra = useMemo(() => more[folderKey] ?? [], [more, folderKey]);

  const entries = useMemo(
    () => (current ? buildBreakdown(current, resolvedFocus, trees ?? [], extra) : []),
    [current, resolvedFocus, trees, extra],
  );

  async function loadMore() {
    if (!current) return;
    setLoadingMore(true);
    setMoreError(null);
    const query = new URLSearchParams({ place: resolvedFocus.place, path: current.path, limit: String(MORE_PAGE),
      offset: String(current.items.length + extra.length) });
    try {
      const page = (await getJson<FileLeafReply[]>(`/api/tree/files?${query}`)).data;
      setMore((now) => ({ ...now, [folderKey]: [...(now[folderKey] ?? []), ...page] }));
    } catch (failure) {
      setMoreError(messageOf(failure));
    } finally {
      setLoadingMore(false);
    }
  }

  const hovered = useMemo(() => {
    if (!hoveredKey) return null;
    const slice = slices.find((s) => s.key === hoveredKey);
    if (slice) return { name: slice.name, bytes: slice.bytes, files: slice.files, isFolder: slice.isFolder };
    const row = entries.find((e) => e.key === hoveredKey);
    if (row) return { name: row.name, bytes: row.bytes, files: row.files, isFolder: row.isFolder };
    return null;
  }, [hoveredKey, slices, entries]);

  function selectTarget(target: FocusTarget) {
    setFocus(target);
    setHoveredKey(null);
  }

  const [marking, setMarking] = useState(false);
  const [said, setSaid] = useState<{ text: string; problem: boolean } | null>(null);

  async function markImportant(mark: Mark, name: string, important: boolean) {
    setMarking(true);
    setSaid(null);
    try {
      const reply = await sendJson<MarkImportantReply>("PUT", "/api/important",
        { place: mark.place, path: mark.path, important });
      const what = mark.files === 1 && reply.files === 1 ? name : `${count(reply.files)} files in ${name}`;
      setSaid({ text: `${what} ${important ? "marked important" : "no longer marked important"}.`, problem: false });
      onMarked();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setMarking(false);
    }
  }

  return (
    <Section
      title="Space map"
      aside={
        current && trees?.length ? (
          <span className="text-sm text-muted tabular-nums">
            {count(current.files)} {current.files === 1 ? "file" : "files"} · {size(current.bytes)}
          </span>
        ) : undefined
      }
    >
      {error ? (
        <Failure what="The space map" error={error} />
      ) : !trees ? (
        <p className="text-muted">Loading…</p>
      ) : !trees.length ? (
        <p className="text-muted">Scan a folder above to explore how space is used across its folders.</p>
      ) : (
        <div className="rounded-lg border border-line bg-surface p-4 sm:p-5">
          {trees.length > 1 && (
            <div role="group" aria-label="Scanned places" className="mb-4 flex flex-wrap gap-2">
              <PlacePill
                active={resolvedFocus.place === ALL_PLACES}
                onClick={() => selectTarget({ place: ALL_PLACES, path: "" })}
                label="All places"
                bytes={trees.reduce((sum, t) => sum + t.tree.bytes, 0)}
              />
              {trees.map((place) => (
                <PlacePill
                  key={place.name}
                  active={resolvedFocus.place === place.name}
                  onClick={() => selectTarget({ place: place.name, path: "" })}
                  label={place.name}
                  bytes={place.tree.bytes}
                />
              ))}
            </div>
          )}

          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <nav aria-label="Folder path" className="flex flex-wrap items-center gap-1 text-sm">
            {breadcrumbs.map((crumb, idx) => {
              const last = idx === breadcrumbs.length - 1;
              return (
                <span key={`${crumb.target.place}:${crumb.target.path}`} className="flex items-center gap-1">
                  {idx > 0 && <span aria-hidden="true" className="text-muted">/</span>}
                  {last ? (
                    <span className="rounded px-1.5 py-0.5 font-semibold text-ink">{crumb.label}</span>
                  ) : (
                    <button
                      type="button"
                      onClick={() => selectTarget(crumb.target)}
                      className="rounded px-1.5 py-0.5 text-cobalt hover:bg-cobalt-soft hover:underline"
                    >
                      {crumb.label}
                    </button>
                  )}
                </span>
              );
            })}
          </nav>
          {current && resolvedFocus.place !== ALL_PLACES && current.files > 0 && (
            <MarkButton isFolder busy={marking} onMark={(mark, name, important) => void markImportant(mark, name,
              important)} name={breadcrumbs.at(-1)?.label ?? resolvedFocus.place}
              mark={{ place: resolvedFocus.place, path: current.path, important: current.important_files,
                files: current.files }} />
          )}
          </div>
          {said && (
            <p role={said.problem ? "alert" : "status"} className={`mb-3 text-sm ${said.problem ? "text-bad" : ""}`}>
              {said.text}
            </p>
          )}

          {!current || current.bytes === 0 ? (
            <p className="py-6 text-sm text-muted">
              {current && current.files > 0
                ? `This folder holds ${count(current.files)} empty ${current.files === 1 ? "file" : "files"} (0 B).`
                : "This folder holds no files."}
            </p>
          ) : (
            <div className="grid items-start gap-6 md:grid-cols-[300px_1fr]">
              <div className="flex flex-col items-center">
                <SunburstChart
                  current={current}
                  slices={slices}
                  hovered={hovered}
                  hoveredKey={hoveredKey}
                  parentTarget={parentTarget}
                  onHover={setHoveredKey}
                  onDrill={selectTarget}
                />
                <KindLegend byKind={current.by_kind} />
              </div>

              <BreakdownList
                entries={entries}
                totalBytes={current.bytes}
                hoveredKey={hoveredKey}
                parentTarget={parentTarget}
                onHover={setHoveredKey}
                onDrill={selectTarget}
                onLoadMore={loadMore}
                loadingMore={loadingMore}
                moreError={moreError}
                marking={marking}
                onMark={(mark, name, important) => void markImportant(mark, name, important)}
              />
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

function PlacePill({
  active,
  onClick,
  label,
  bytes,
}: {
  active: boolean;
  onClick: () => void;
  label: string;
  bytes: number;
}) {
  return (
    <button
      type="button"
      aria-pressed={active}
      onClick={onClick}
      className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
        active
          ? "border-cobalt bg-cobalt text-white"
          : "border-line bg-paper text-ink hover:border-cobalt hover:bg-cobalt-soft"
      }`}
    >
      {label} <span className="opacity-85 tabular-nums">({size(bytes)})</span>
    </button>
  );
}

function SunburstChart({
  current,
  slices,
  hovered,
  hoveredKey,
  parentTarget,
  onHover,
  onDrill,
}: {
  current: FolderNodeReply;
  slices: ArcSlice[];
  hovered: { name: string; bytes: number; files: number; isFolder: boolean } | null;
  hoveredKey: string | null;
  parentTarget: FocusTarget | null;
  onHover: (key: string | null) => void;
  onDrill: (target: FocusTarget) => void;
}) {
  const shownName = hovered ? hovered.name : current.name;
  const shownBytes = hovered ? hovered.bytes : current.bytes;
  const shownShare = hovered ? shareText(hovered.bytes, current.bytes) : countFilesLabel(current.files);

  return (
    <div className="relative size-[290px] sm:size-[300px]">
      <svg
        viewBox="0 0 320 320"
        role="img"
        aria-label={`Folder size map for ${current.name}`}
        className="size-full select-none"
        onMouseLeave={() => onHover(null)}
      >
        {slices.map((slice) => {
          const ring = RINGS[slice.depth - 1];
          const d = donutArcPath(160, 160, ring.inner, ring.outer, slice.startAngle, slice.endAngle);
          const isHovered = hoveredKey === slice.key;
          const fill = slice.isSmallerGroup ? "var(--color-line)" : KIND_META[slice.kind].fill;
          const opacity = hoveredKey && !isHovered ? ring.opacity * 0.48 : ring.opacity;
          const label = `${slice.name}: ${size(slice.bytes)} (${shareText(slice.bytes, current.bytes)})`;

          return (
            <path
              key={slice.key}
              d={d}
              fill={fill}
              fillOpacity={opacity}
              stroke="var(--color-surface)"
              strokeWidth={isHovered ? 2.2 : 1.4}
              className={slice.drillTo ? "cursor-pointer transition-opacity" : "transition-opacity"}
              onMouseEnter={() => onHover(slice.key)}
              onClick={slice.drillTo ? () => onDrill(slice.drillTo!) : undefined}
            >
              <title>{label}</title>
            </path>
          );
        })}
      </svg>

      {parentTarget ? (
        <button
          type="button"
          onClick={() => onDrill(parentTarget)}
          aria-label={`Zoom out from ${current.name}`}
          className="absolute inset-[96px] flex flex-col items-center justify-center rounded-full border border-line bg-surface px-2 text-center shadow-xs hover:border-cobalt hover:bg-cobalt-soft"
        >
          <span className="max-w-[92px] truncate text-xs font-medium text-ink" title={shownName}>
            {shownName}
          </span>
          <span className="mt-0.5 text-sm font-semibold tabular-nums text-ink">{size(shownBytes)}</span>
          <span className="text-[11px] text-muted tabular-nums">{shownShare}</span>
          <span className="mt-0.5 text-[11px] font-medium text-cobalt">↑ Up</span>
        </button>
      ) : (
        <div className="pointer-events-none absolute inset-[96px] flex flex-col items-center justify-center rounded-full border border-line bg-surface px-2 text-center">
          <span className="max-w-[92px] truncate text-xs font-medium text-ink" title={shownName}>
            {shownName}
          </span>
          <span className="mt-0.5 text-sm font-semibold tabular-nums text-ink">{size(shownBytes)}</span>
          <span className="text-[11px] text-muted tabular-nums">{shownShare}</span>
        </div>
      )}
    </div>
  );
}

function KindLegend({ byKind }: { byKind: Record<string, number> }) {
  const present = (Object.keys(KIND_META) as ContentKind[]).filter((k) => (byKind[k] ?? 0) > 0);
  if (!present.length) return null;
  return (
    <ul aria-label="Content kinds" className="mt-3 flex flex-wrap justify-center gap-x-3 gap-y-1 text-xs text-muted">
      {present.map((kind) => (
        <li key={kind} className="flex items-center gap-1.5">
          <span aria-hidden="true" className={`size-2.5 rounded-sm ${KIND_META[kind].swatch}`} />
          {KIND_META[kind].label}s
        </li>
      ))}
    </ul>
  );
}

function BreakdownList({
  entries,
  totalBytes,
  hoveredKey,
  parentTarget,
  onHover,
  onDrill,
  onLoadMore,
  loadingMore,
  moreError,
  marking,
  onMark,
}: {
  entries: BreakdownEntry[];
  totalBytes: number;
  hoveredKey: string | null;
  parentTarget: FocusTarget | null;
  onHover: (key: string | null) => void;
  onDrill: (target: FocusTarget) => void;
  onLoadMore: () => void;
  loadingMore: boolean;
  moreError: string | null;
  marking: boolean;
  onMark: (mark: Mark, name: string, important: boolean) => void;
}) {
  return (
    <div className="min-w-0">
      <div className="mb-2 flex items-center justify-between text-xs font-medium text-muted">
        <span>Folders and files (largest first)</span>
        {parentTarget && (
          <button
            type="button"
            onClick={() => onDrill(parentTarget)}
            className="text-cobalt hover:underline"
          >
            ↑ Parent folder
          </button>
        )}
      </div>

      <ul aria-label="Folders and files in current view" className="divide-y divide-line border-t border-line text-sm">
        {entries.map((entry) => {
          const pct = totalBytes > 0 ? Math.min(100, (entry.bytes / totalBytes) * 100) : 0;
          const active = hoveredKey === entry.key;
          const swatch = entry.key.endsWith(":smaller") ? "bg-other" : KIND_META[entry.kind].swatch;

          const content = (
            <>
              <div className="flex min-w-0 items-center justify-between gap-3">
                <div className="flex min-w-0 items-center gap-2">
                  <span aria-hidden="true" className={`size-2.5 shrink-0 rounded-sm ${swatch}`} />
                  <span className="truncate font-medium text-ink" title={entry.name}>
                    {entry.isFolder ? `${entry.name}/` : entry.name}
                  </span>
                  <span className="shrink-0 text-xs text-muted">{entry.subtitle}</span>
                </div>
                <div className="shrink-0 text-right tabular-nums">
                  <span className="font-medium text-ink">{size(entry.bytes)}</span>
                  <span className="ml-2 inline-block w-12 text-xs text-muted">
                    {shareText(entry.bytes, totalBytes)}
                  </span>
                </div>
              </div>
              <div aria-hidden="true" className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-paper">
                <div className={`h-full rounded-full ${swatch}`} style={{ width: `${Math.max(pct, 0.8)}%` }} />
              </div>
            </>
          );

          return (
            <li
              key={entry.key}
              onMouseEnter={() => onHover(entry.key)}
              onMouseLeave={() => onHover(null)}
              className={`flex items-stretch gap-1 ${active ? "bg-cobalt-soft/55" : ""}`}
            >
              {entry.drillTo ? (
                <button
                  type="button"
                  onClick={() => onDrill(entry.drillTo!)}
                  className="block min-w-0 flex-1 px-2 py-2.5 text-left hover:bg-cobalt-soft/45"
                >
                  {content}
                </button>
              ) : entry.loadMore ? (
                <button
                  type="button"
                  onClick={onLoadMore}
                  disabled={loadingMore}
                  className="block min-w-0 flex-1 px-2 py-2.5 text-left hover:bg-cobalt-soft/45 disabled:opacity-60"
                >
                  {content}
                </button>
              ) : (
                <div className="min-w-0 flex-1 px-2 py-2.5">{content}</div>
              )}
              {entry.mark && (
                <MarkButton mark={entry.mark} name={entry.name} isFolder={entry.isFolder} busy={marking}
                  onMark={onMark} />
              )}
            </li>
          );
        })}
      </ul>
      {moreError && <p role="alert" className="mt-2 text-sm text-bad">{`The smaller files could not load: ${moreError}`}</p>}
    </div>
  );
}

// --- Tree resolution & sunburst geometry ----------------------------------------------------------------

function resolveView(
  trees: PlaceTreeReply[],
  focus: FocusTarget,
): {
  current: FolderNodeReply | null;
  breadcrumbs: { label: string; target: FocusTarget }[];
  parentTarget: FocusTarget | null;
} {
  if (!trees.length) return { current: null, breadcrumbs: [], parentTarget: null };

  if (focus.place === ALL_PLACES && trees.length > 1) {
    const byKind: Record<string, number> = {};
    for (const place of trees) {
      for (const [k, b] of Object.entries(place.tree.by_kind)) {
        byKind[k] = (byKind[k] ?? 0) + b;
      }
    }
    const orderedPlaces = [...trees]
      .map((p) => p.tree)
      .sort((a, b) => b.bytes - a.bytes || b.files - a.files || a.name.localeCompare(b.name));
    const allRoot: FolderNodeReply = {
      name: "All places",
      path: "",
      bytes: orderedPlaces.reduce((s, n) => s + n.bytes, 0),
      files: orderedPlaces.reduce((s, n) => s + n.files, 0),
      important_files: orderedPlaces.reduce((s, n) => s + n.important_files, 0),
      by_kind: byKind,
      folders: orderedPlaces,
      items: [],
      smaller_files: 0,
      smaller_bytes: 0,
    };
    return {
      current: allRoot,
      breadcrumbs: [{ label: "All places", target: { place: ALL_PLACES, path: "" } }],
      parentTarget: null,
    };
  }

  const place = trees.find((t) => t.name === focus.place) ?? trees[0];
  const crumbs: { label: string; target: FocusTarget }[] = [];
  if (trees.length > 1) {
    crumbs.push({ label: "All places", target: { place: ALL_PLACES, path: "" } });
  }
  crumbs.push({ label: place.name, target: { place: place.name, path: "" } });

  let node = place.tree;
  if (focus.path) {
    const segments = focus.path.split("/").filter(Boolean);
    let walked = "";
    for (const seg of segments) {
      const next = node.folders.find((f) => f.name === seg);
      if (!next) break;
      walked = walked ? `${walked}/${seg}` : seg;
      node = next;
      crumbs.push({ label: seg, target: { place: place.name, path: walked } });
    }
  }

  const parentTarget = crumbs.length >= 2 ? crumbs[crumbs.length - 2].target : null;
  return { current: node, breadcrumbs: crumbs, parentTarget };
}

function buildSunburst(
  root: FolderNodeReply,
  focus: FocusTarget,
  trees: PlaceTreeReply[],
): ArcSlice[] {
  const out: ArcSlice[] = [];
  const total = root.bytes;
  if (total <= 0) return out;

  function addRing(
    node: FolderNodeReply,
    nodePlace: string,
    depth: number,
    startAngle: number,
    endAngle: number,
  ) {
    if (depth > MAX_RINGS || node.bytes <= 0) return;

    const rawChildren = immediateChildren(node, nodePlace, trees);
    let cursor = startAngle;
    let smallBytes = 0;
    let smallFiles = 0;

    for (const child of rawChildren) {
      if (child.bytes <= 0) continue;
      const span = (( child.bytes / total ) * Math.PI * 2);
      if (span < MIN_SLICE_RAD) {
        smallBytes += child.bytes;
        smallFiles += child.files;
        continue;
      }
      const nextAngle = Math.min(endAngle, cursor + span);
      out.push({
        key: child.key,
        name: child.name,
        bytes: child.bytes,
        files: child.files,
        kind: child.kind,
        depth,
        startAngle: cursor,
        endAngle: nextAngle,
        drillTo: child.drillTo,
        isFolder: child.isFolder,
      });
      if (child.folderNode && child.folderPlace) {
        addRing(child.folderNode, child.folderPlace, depth + 1, cursor, nextAngle);
      }
      cursor = nextAngle;
    }

    if (smallBytes > 0 && cursor < endAngle) {
      const span = Math.min(endAngle - cursor, (smallBytes / total) * Math.PI * 2);
      if (span > 0.004) {
        out.push({
          key: `${nodePlace}:${node.path}:d${depth}:smaller`,
          name: `Smaller items (${count(smallFiles)})`,
          bytes: smallBytes,
          files: smallFiles,
          kind: "other",
          depth,
          startAngle: cursor,
          endAngle: cursor + span,
          drillTo: null,
          isFolder: false,
          isSmallerGroup: true,
        });
      }
    }
  }

  addRing(root, focus.place, 1, -Math.PI / 2, Math.PI * 1.5);
  return out;
}

/** Everything in the current folder, largest first: subfolders, the files in the tree, and the smaller files fetched
 * so far. While some files are not listed yet, the last row says how many are left and how large; a click fetches
 * one more page. */
function buildBreakdown(
  root: FolderNodeReply,
  focus: FocusTarget,
  trees: PlaceTreeReply[],
  extra: FileLeafReply[],
): BreakdownEntry[] {
  const listed: BreakdownEntry[] = immediateChildren(root, focus.place, trees)
    .filter((c) => !c.key.endsWith(":smaller"))
    .map((c) => ({
      key: c.key,
      name: c.name,
      bytes: c.bytes,
      files: c.files,
      kind: c.kind,
      isFolder: c.isFolder,
      drillTo: c.drillTo,
      subtitle: c.subtitle,
      mark: c.mark,
    }));
  for (const item of extra) {
    listed.push({ key: `file:${focus.place}:${item.path}`, name: item.name, bytes: item.bytes, files: 1,
      kind: item.kind, isFolder: false, drillTo: null,
      subtitle: `${KIND_META[item.kind].label}${item.important ? " · Important" : ""}`,
      mark: { place: focus.place, path: item.path, important: item.important ? 1 : 0, files: 1 } });
  }
  listed.sort((a, b) => b.bytes - a.bytes || a.name.localeCompare(b.name));
  const leftFiles = root.smaller_files - extra.length;
  if (leftFiles > 0) {
    listed.push({
      key: `${focus.place}:${root.path}:smaller`,
      name: `${count(leftFiles)} smaller ${leftFiles === 1 ? "file" : "files"}`,
      bytes: root.smaller_bytes - extra.reduce((sum, item) => sum + item.bytes, 0),
      files: leftFiles,
      kind: "other",
      isFolder: false,
      drillTo: null,
      subtitle: `Show ${count(Math.min(MORE_PAGE, leftFiles))} more`,
      loadMore: true,
    });
  }
  return listed;
}

function immediateChildren(
  node: FolderNodeReply,
  nodePlace: string,
  trees: PlaceTreeReply[],
) {
  const inAllOverview = nodePlace === ALL_PLACES && trees.length > 1 && node.path === "";
  const list: {
    key: string;
    name: string;
    bytes: number;
    files: number;
    kind: ContentKind;
    isFolder: boolean;
    drillTo: FocusTarget | null;
    subtitle: string;
    folderNode?: FolderNodeReply;
    folderPlace?: string;
    mark?: Mark;
  }[] = [];

  for (const sub of node.folders) {
    const targetPlace = inAllOverview ? sub.name : nodePlace;
    const targetPath = inAllOverview ? "" : sub.path;
    list.push({
      key: `folder:${targetPlace}:${targetPath}`,
      name: sub.name,
      bytes: sub.bytes,
      files: sub.files,
      kind: dominantKind(sub.by_kind),
      isFolder: true,
      drillTo: { place: targetPlace, path: targetPath },
      subtitle: `${ inAllOverview ? "Place" : "Folder" } · ${countFilesLabel(sub.files)}${markedText(sub)}`,
      folderNode: sub,
      folderPlace: targetPlace,
      mark: { place: targetPlace, path: targetPath, important: sub.important_files, files: sub.files },
    });
  }

  for (const item of node.items) {
    list.push({
      key: `file:${nodePlace}:${item.path}`,
      name: item.name,
      bytes: item.bytes,
      files: 1,
      kind: item.kind,
      isFolder: false,
      drillTo: null,
      subtitle: `${KIND_META[item.kind].label}${item.important ? " · Important" : ""}`,
      mark: nodePlace === ALL_PLACES ? undefined
        : { place: nodePlace, path: item.path, important: item.important ? 1 : 0, files: 1 },
    });
  }

  list.sort((a, b) => b.bytes - a.bytes || a.name.localeCompare(b.name));

  if (node.smaller_files > 0) {
    list.push({
      key: `${nodePlace}:${node.path}:smaller`,
      name: `${count(node.smaller_files)} smaller files`,
      bytes: node.smaller_bytes,
      files: node.smaller_files,
      kind: "other",
      isFolder: false,
      drillTo: null,
      subtitle: "Grouped",
    });
  }

  return list;
}

function dominantKind(byKind: Record<string, number>): ContentKind {
  let best: ContentKind = "other";
  let bestBytes = -1;
  for (const kind of Object.keys(KIND_META) as ContentKind[]) {
    const b = byKind[kind] ?? 0;
    if (b > bestBytes) {
      bestBytes = b;
      best = kind;
    }
  }
  return bestBytes > 0 ? best : "other";
}

function donutArcPath(
  cx: number,
  cy: number,
  innerR: number,
  outerR: number,
  startAngle: number,
  endAngle: number,
): string {
  const span = Math.max(0.002, endAngle - startAngle);
  // Full-circle ring: draw as two 180° arcs so SVG never collapses start == end.
  if (span >= Math.PI * 2 - 1e-4) {
    const mid = startAngle + Math.PI;
    return [
      halfRing(cx, cy, innerR, outerR, startAngle, mid),
      halfRing(cx, cy, innerR, outerR, mid, startAngle + Math.PI * 2),
    ].join(" ");
  }
  const large = span > Math.PI ? 1 : 0;
  const x0 = cx + outerR * Math.cos(startAngle);
  const y0 = cy + outerR * Math.sin(startAngle);
  const x1 = cx + outerR * Math.cos(endAngle);
  const y1 = cy + outerR * Math.sin(endAngle);
  const x2 = cx + innerR * Math.cos(endAngle);
  const y2 = cy + innerR * Math.sin(endAngle);
  const x3 = cx + innerR * Math.cos(startAngle);
  const y3 = cy + innerR * Math.sin(startAngle);
  return [
    `M ${x0.toFixed(2)} ${y0.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`,
    `L ${x2.toFixed(2)} ${y2.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 ${large} 0 ${x3.toFixed(2)} ${y3.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function halfRing(cx: number, cy: number, innerR: number, outerR: number, a0: number, a1: number): string {
  const x0 = cx + outerR * Math.cos(a0);
  const y0 = cy + outerR * Math.sin(a0);
  const x1 = cx + outerR * Math.cos(a1);
  const y1 = cy + outerR * Math.sin(a1);
  const x2 = cx + innerR * Math.cos(a1);
  const y2 = cy + innerR * Math.sin(a1);
  const x3 = cx + innerR * Math.cos(a0);
  const y3 = cy + innerR * Math.sin(a0);
  return [
    `M ${x0.toFixed(2)} ${y0.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 0 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`,
    `L ${x2.toFixed(2)} ${y2.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 0 0 ${x3.toFixed(2)} ${y3.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function shareText(part: number, whole: number): string {
  if (whole <= 0) return "0.0%";
  return `${((part / whole) * 100).toFixed(1)}%`;
}

/** How many of a folder's files are marked important, when any are. */
function markedText(folder: FolderNodeReply): string {
  if (!folder.important_files) return "";
  return folder.important_files === folder.files ? " · All important" : ` · ${count(folder.important_files)} important`;
}

/** Marks a file or every file of a folder important, or takes the mark off when all of them have it. */
function MarkButton({ mark, name, isFolder, busy, onMark }: {
  mark: Mark;
  name: string;
  isFolder: boolean;
  busy: boolean;
  onMark: (mark: Mark, name: string, important: boolean) => void;
}) {
  const all = mark.files > 0 && mark.important === mark.files;
  const text = all ? (isFolder ? "Unmark all" : "Unmark") : (isFolder ? "Mark all important" : "Mark important");
  return (
    <button type="button" disabled={busy} onClick={() => onMark(mark, name, !all)}
      aria-label={`${all ? "Unmark" : "Mark"} ${name}${isFolder ? " and everything in it" : ""} as important`}
      className="shrink-0 self-center rounded px-2 py-1 text-xs font-medium text-cobalt hover:bg-cobalt-soft
        disabled:opacity-60">
      {text}
    </button>
  );
}

function countFilesLabel(n: number): string {
  return `${count(n)} ${n === 1 ? "file" : "files"}`;
}
