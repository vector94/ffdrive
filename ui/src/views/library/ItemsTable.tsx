import { Activity, ArrowDown, ArrowUp, ArrowUpDown, ScanText } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { getJson, messageOf, sendJson, type DeleteReply, type LibraryItem, type PlaceTotals } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { announceChange, useChanges } from "../../lib/changes";
import { clock, count, folderOf, pagesText, percent, placesText, size } from "../../lib/format";
import { KIND_NAMES } from "../../lib/kinds";
import { DANGER, INPUT, SECONDARY } from "../../lib/styles";
import { usePages } from "../../lib/usePages";
import { usePolling } from "../../lib/usePolling";

const TYPES = [
  { value: "", label: "All types" },
  { value: "recording", label: "Recordings" },
  { value: "pdf", label: "PDFs" },
  { value: "pptx", label: "PowerPoint decks" },
  { value: "document", label: "Documents" },
  { value: "image", label: "Pictures" },
] as const;

type Filters = { q: string; kind: string; place: string };
const NO_FILTERS: Filters = { q: "", kind: "", place: "" };
type Column = "name" | "kind" | "length" | "before" | "after" | "saved";
type Sorting = { column: Column; order: "asc" | "desc" } | null; // null: newest first, as the library comes
const CHOICE = "rounded-md border border-line bg-surface px-2 py-2 text-sm text-ink";

/** The library's address for the filters chosen: only what differs from showing everything, newest first. */
function itemsPath(filters: Filters, sorting: Sorting): string {
  const params = new URLSearchParams();
  if (filters.q) params.set("q", filters.q);
  if (filters.kind) params.set("kind", filters.kind);
  if (filters.place) params.set("place", filters.place);
  if (sorting) {
    params.set("sort", sorting.column);
    params.set("order", sorting.order);
  }
  const query = params.toString();
  return query ? `/api/items?${query}` : "/api/items";
}

/** The processed files, 50 at a time: open one to read it, or, for an admin, delete ffdrive's results for it. They
 * can be narrowed by words in the name, type and place, and sorted; the server does both before it pages, so every
 * page is of the whole list. When files finish or change, the rows shown so far are loaded again in place. */
export function ItemsTable({ admin }: { admin: boolean }) {
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [typed, setTyped] = useState(""); // the name box: applied a moment after typing stops, not on every key
  useEffect(() => {
    const wait = setTimeout(() => setFilters((now) => (now.q === typed.trim() ? now : { ...now, q: typed.trim() })), 250);
    return () => clearTimeout(wait);
  }, [typed]);
  const [sorting, setSorting] = useState<Sorting>(null);
  const path = useMemo(() => itemsPath(filters, sorting), [filters, sorting]);
  const narrowed = filters.q !== "" || filters.kind !== "" || filters.place !== "";
  /** A column's sort, a click at a time: ascending, then descending, then off again (newest first). */
  const cycle = (column: Column) => setSorting((now) =>
    now?.column !== column ? { column, order: "asc" } : now.order === "asc" ? { column, order: "desc" } : null);
  const places = usePolling((signal) => getJson<PlaceTotals[]>("/api/places", { signal }).then((r) => r.data), 0, false);
  const { rows: items, total, busy, error, more, refresh, setRows, setTotal } =
    usePages<LibraryItem>(path, 50, (item) => item.id);
  useChanges(refresh);
  const [asking, setAsking] = useState<number | null>(null); // the file whose delete is being confirmed
  const [deleting, setDeleting] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const deleteButtons = useRef(new Map<number, HTMLButtonElement>());
  const said = useRef<HTMLParagraphElement>(null);

  async function remove(item: LibraryItem) {
    setDeleting(true);
    setRefused(null);
    try {
      await sendJson<DeleteReply>("DELETE", `/api/items/${item.id}`);
      setRows((shown) => shown.filter((other) => other.id !== item.id));
      setTotal((was) => (was === null ? was : was - 1));
      setAsking(null);
      setDone(`Deleted ffdrive's results for ${item.name}. The file itself is untouched.`);
      setTimeout(() => said.current?.focus()); // the keyboard stays near the list, not at the top of the page
      announceChange();
    } catch (failure) {
      setRefused(messageOf(failure));
    } finally {
      setDeleting(false);
    }
  }

  function ask(id: number) {
    setAsking(id);
    setRefused(null);
    setDone(null);
  }

  function keep(id: number) {
    setAsking(null);
    setRefused(null);
    deleteButtons.current.get(id)?.focus(); // back where the question started
  }

  function clear() {
    setTyped("");
    setFilters(NO_FILTERS);
  }

  const files = (n: number) => (n === 1 ? "file" : "files");
  const empty = total === 0 && !narrowed; // nothing processed at all, not merely nothing matching
  return (
    <Section title="Files">
      {!empty && (
        <div role="search" aria-label="Filter the files" className="mb-4 flex flex-wrap items-end gap-3">
          <label className="grid gap-1 text-sm">
            <span className="text-muted">Name</span>
            <input type="search" value={typed} onChange={(event) => setTyped(event.target.value)}
              placeholder="Words in the name" className={`${INPUT} w-60 py-1.5 text-sm`} />
          </label>
          <label className="grid gap-1 text-sm">
            <span className="text-muted">Type</span>
            <select value={filters.kind} onChange={(event) => setFilters({ ...filters, kind: event.target.value })}
              className={CHOICE}>
              {TYPES.map((type) => <option key={type.value} value={type.value}>{type.label}</option>)}
            </select>
          </label>
          <label className="grid gap-1 text-sm">
            <span className="text-muted">Place</span>
            <select value={filters.place} onChange={(event) => setFilters({ ...filters, place: event.target.value })}
              className={CHOICE}>
              <option value="">All places</option>
              {(places.data ?? []).map((place) => <option key={place.name} value={place.name}>{place.name}</option>)}
            </select>
          </label>
          {narrowed && <button type="button" onClick={clear} className={SECONDARY}>Clear filters</button>}
        </div>
      )}
      {error ? <Failure what="The library" error={error} className="mb-3" /> : null}
      <p ref={said} role="status" tabIndex={-1} className={done ? "mb-3 text-sm" : "sr-only"}>{done ?? ""}</p>
      {empty && (
        <p className="text-muted">
          Nothing here yet. Recordings, PDFs, PowerPoint decks, documents and pictures appear here once they are
          processed.
        </p>
      )}
      {total === 0 && narrowed && <p className="text-muted">No files match these filters.</p>}
      {!!total && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-left text-sm">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <SortHeader column="name" label="Name" sorting={sorting} onSort={cycle} />
                <th scope="col" className="py-2 pr-4 font-medium">From</th>
                <SortHeader column="kind" label="Type" sorting={sorting} onSort={cycle} />
                <SortHeader column="length" label="Length" sorting={sorting} onSort={cycle} />
                <SortHeader column="before" label="Before" sorting={sorting} onSort={cycle} right />
                <SortHeader column="after" label="After" sorting={sorting} onSort={cycle} right />
                <SortHeader column="saved" label="Saved" sorting={sorting} onSort={cycle} right />
                <th scope="col" className="py-2 font-medium"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <Row key={item.id} item={item} admin={admin} asking={asking === item.id} deleting={deleting}
                  refused={refused} onAsk={ask} onKeep={keep} onDelete={remove}
                  deleteButton={(button) => {
                    if (button) deleteButtons.current.set(item.id, button);
                    else deleteButtons.current.delete(item.id);
                  }} />
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!!total && (
        <div className="mt-4 flex flex-wrap items-center gap-4">
          <p className="text-sm text-muted tabular-nums">
            {items.length < total
              ? `${count(items.length)} of ${count(total)} ${narrowed ? "matching " : ""}${files(total)}`
              : `${count(total)} ${narrowed ? "matching " : ""}${files(total)}`}
          </p>
          {items.length < total && (
            <button type="button" onClick={more} disabled={busy} className={SECONDARY}>Show more</button>
          )}
        </div>
      )}
    </Section>
  );
}

function Row({ item, admin, asking, deleting, refused, onAsk, onKeep, onDelete, deleteButton }: {
  item: LibraryItem;
  admin: boolean; // only an admin deletes
  asking: boolean;
  deleting: boolean;
  refused: string | null;
  onAsk: (id: number) => void;
  onKeep: (id: number) => void;
  onDelete: (item: LibraryItem) => void;
  deleteButton: (button: HTMLButtonElement | null) => void;
}) {
  const recording = item.kind === "recording";
  const length = recording
    ? (item.duration_s === null ? "–" : clock(item.duration_s))
    : pagesText(item.kind, item.pages);
  // a file read page by page with no smaller copy is kept as it is; a recording without one is not processed yet
  const after = item.size_after === null ? (recording ? "–" : "Kept") : size(item.size_after);
  const saved = item.size_after !== null ? percent(1 - item.size_after / item.size_before) : "–";
  return (
    <>
      <tr className="border-b border-line align-top">
        <td className="py-3 pr-4">
          <a href={`#/library/${item.id}`} className="font-medium hover:text-cobalt hover:underline">{item.name}</a>
          <div className="mt-0.5 text-xs" title={item.path}><Path path={folderOf(item.path)} className="text-muted" /></div>
          {item.kind === "recording" && item.partly_read_slides > 0 && (
            <div className="mt-1 flex items-center gap-1 text-xs text-warn">
              <ScanText aria-hidden="true" className="size-3.5" />
              {`${count(item.partly_read_slides)} ${item.partly_read_slides === 1 ? "slide" : "slides"} only partly read`}
            </div>
          )}
          {recording && item.size_after === null && (
            <div className="mt-1 text-xs text-muted">Not processed yet: nothing in it can be searched or asked about</div>
          )}
          {item.kind === "recording" && item.motion_warning && (
            <div className="mt-1 flex items-center gap-1 text-xs text-warn">
              <Activity aria-hidden="true" className="size-3.5" />
              Shows continuous motion: the slides kept may miss what moved
            </div>
          )}
        </td>
        <td className="py-3 pr-4">{placesText(item.places) || "–"}</td>
        <td className="py-3 pr-4 whitespace-nowrap">{KIND_NAMES[item.kind]}</td>
        <td className="py-3 pr-4 whitespace-nowrap tabular-nums">{length}</td>
        <td className="py-3 pr-4 text-right whitespace-nowrap tabular-nums">{size(item.size_before)}</td>
        <td className="py-3 pr-4 text-right whitespace-nowrap tabular-nums">{after}</td>
        <td className="py-3 pr-4 text-right whitespace-nowrap tabular-nums">{saved}</td>
        <td className="py-2.5 text-right whitespace-nowrap">
          <a href={`#/library/${item.id}`} aria-label={`Open ${item.name}`} className={SECONDARY}>Open</a>{" "}
          {admin && (
            <button type="button" ref={deleteButton} onClick={() => onAsk(item.id)} aria-label={`Delete ${item.name}`}
              className={SECONDARY}>
              Delete
            </button>
          )}
        </td>
      </tr>
      {asking && (
        <tr className="border-b border-line">
          <td colSpan={8} className="py-3">
            <div className="rounded-md border border-bad/40 bg-bad-soft px-4 py-3">
              <p>{`Delete ffdrive's results for ${item.name}? The file itself stays where it is.`}</p>
              <div className="mt-2 flex gap-2">
                <button type="button" onClick={() => onDelete(item)} disabled={deleting} className={DANGER}>
                  Delete results
                </button>
                <button type="button" onClick={() => onKeep(item.id)} className={SECONDARY} autoFocus>Keep</button>
              </div>
              {refused && (
                <p role="alert" className="mt-2 text-bad"><Message text={refused} /></p>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

/** A column heading that sorts the files by it: each click goes ascending, descending, then back to newest first. The
 * small arrow shows which; screen readers hear it through aria-sort. */
function SortHeader({ column, label, sorting, onSort, right = false }: {
  column: Column;
  label: string;
  sorting: Sorting;
  onSort: (column: Column) => void;
  right?: boolean; // the size columns line up on the right
}) {
  const order = sorting?.column === column ? sorting.order : null;
  const Icon = order === "asc" ? ArrowUp : order === "desc" ? ArrowDown : ArrowUpDown;
  const next = order === null ? "ascending" : order === "asc" ? "descending" : "newest first again";
  return (
    <th scope="col" aria-sort={order === "asc" ? "ascending" : order === "desc" ? "descending" : "none"}
      className={`py-2 pr-4 font-medium ${right ? "text-right" : ""}`}>
      <button type="button" onClick={() => onSort(column)} title={`Sort by ${label.toLowerCase()}: ${next}`}
        className={`inline-flex items-center gap-1 rounded hover:text-ink ${order ? "text-ink" : ""} ${right ? "flex-row-reverse" : ""}`}>
        {label}
        <Icon aria-hidden="true" className={`size-3.5 ${order ? "" : "opacity-50"}`} />
      </button>
    </th>
  );
}
