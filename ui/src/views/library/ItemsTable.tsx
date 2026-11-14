import { Activity, ScanText } from "lucide-react";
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

const SORTS = [
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
  { value: "name", label: "Name (A–Z)" },
  { value: "largest", label: "Largest first" },
  { value: "saved", label: "Most saved" },
  { value: "longest", label: "Longest first" },
] as const;

type Filters = { q: string; kind: string; place: string; sort: string };
const NO_FILTERS: Filters = { q: "", kind: "", place: "", sort: "newest" };
const CHOICE = "rounded-md border border-line bg-surface px-2 py-2 text-sm text-ink";

/** The library's address for the filters chosen: only what differs from showing everything, newest first. */
function itemsPath(filters: Filters): string {
  const params = new URLSearchParams();
  if (filters.q) params.set("q", filters.q);
  if (filters.kind) params.set("kind", filters.kind);
  if (filters.place) params.set("place", filters.place);
  if (filters.sort !== "newest") params.set("sort", filters.sort);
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
  const path = useMemo(() => itemsPath(filters), [filters]);
  const narrowed = filters.q !== "" || filters.kind !== "" || filters.place !== "";
  const changed = narrowed || filters.sort !== "newest";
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
  const empty = total === 0 && !changed; // nothing processed at all, not merely nothing matching
  return (
    <Section title="Files">
      {!empty && (
        <div role="search" aria-label="Filter and sort the files" className="mb-4 flex flex-wrap items-end gap-3">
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
          <label className="grid gap-1 text-sm">
            <span className="text-muted">Sort by</span>
            <select value={filters.sort} onChange={(event) => setFilters({ ...filters, sort: event.target.value })}
              className={CHOICE}>
              {SORTS.map((sort) => <option key={sort.value} value={sort.value}>{sort.label}</option>)}
            </select>
          </label>
          {changed && <button type="button" onClick={clear} className={SECONDARY}>Clear filters</button>}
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
      {total === 0 && changed && <p className="text-muted">No files match these filters.</p>}
      {!!total && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[860px] text-left text-sm">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-2 pr-4 font-medium">Name</th>
                <th scope="col" className="py-2 pr-4 font-medium">From</th>
                <th scope="col" className="py-2 pr-4 font-medium">Type</th>
                <th scope="col" className="py-2 pr-4 font-medium">Length</th>
                <th scope="col" className="py-2 pr-4 text-right font-medium">Before</th>
                <th scope="col" className="py-2 pr-4 text-right font-medium">After</th>
                <th scope="col" className="py-2 pr-4 text-right font-medium">Saved</th>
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
