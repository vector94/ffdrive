import { Download } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  ApiError, type AskReply, type ExportSummaryReply, failureText, type FileHitsReply, getJson, type Health, messageOf,
  type PlaceTotals, type RelationGraphReply, type RelationsRunReply, type SearchReply, sendJson,
} from "../api/client";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { TabList } from "../components/Tabs";
import { useChanges } from "../lib/changes";
import { count, size } from "../lib/format";
import { INPUT, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";
import { AnswerCard } from "./search/AnswerCard";
import { FilePreview } from "./search/FilePreview";
import { HowFound } from "./search/HowFound";
import { PassageList } from "./search/PassageList";
import { kindLabel, RelationGraph } from "./search/RelationGraph";
import { type Choices, SearchBox } from "./search/SearchBox";

const ASKING = new Set(["what", "when", "where", "who", "why", "how", "which", "is", "are", "does", "do", "can",
  "should", "could", "summarise", "summarize", "explain", "list", "compare", "describe", "tell"]);

const SHOW_TABS = [
  ["passages", "Passages"],
  ["map", "Map"],
] as const;

type ShowTab = (typeof SHOW_TABS)[number][0];
type Step = { id: number; name: string };

/** A question or a request gets an answer at once; a keyword gets passages, and a button to ask for one. */
export function isQuestion(text: string): boolean {
  const trimmed = text.trim();
  return trimmed.endsWith("?") || ASKING.has(trimmed.split(/\s+/)[0]?.toLowerCase() ?? "");
}

/** Why a search or an answer failed: search's own reason when it is search that is down (503), not the database. */
function reason(what: string, error: unknown): string {
  return error instanceof ApiError && error.status === 503 ? messageOf(error) : failureText(what, error);
}

/** The kinds of file each Files choice searches; all of them when none. Decks and PDFs are documents too. */
const KINDS: Record<Choices["kind"], string[] | null> = {
  all: null, recordings: ["recording"], documents: ["pdf", "pptx", "document"], pictures: ["image"],
};

type Load<T> = { state: "idle" } | { state: "loading" } | { state: "done"; reply: T } | { state: "failed"; error: string };

/** One box for anything: passages with where each one is, an answer built only from them, and a two-step map of how
 * scanned files connect. `admin`: clean export and working out relations again are an admin's. */
export function SearchView({ q, health, admin = true }: { q: string | null; health: Health | undefined; admin?: boolean }) {
  const [text, setText] = useState(q ?? "");
  const [choices, setChoices] = useState<Choices>({ kind: "all", place: "", older: false });
  const [tab, setTab] = useState<ShowTab>("passages");
  const [search, setSearch] = useState<Load<SearchReply>>({ state: "idle" });
  const [answer, setAnswer] = useState<Load<AskReply>>({ state: "idle" });
  const [asked, setAsked] = useState("");
  const [findQuery, setFindQuery] = useState("");
  const [mapFiles, setMapFiles] = useState<FileHitsReply | null>(null);
  const [trail, setTrail] = useState<Step[]>([]);
  const [graph, setGraph] = useState<RelationGraphReply | null>(null);
  const [mapBusy, setMapBusy] = useState(false);
  const [mapProblem, setMapProblem] = useState<string | null>(null);
  const [rerunNote, setRerunNote] = useState<string | null>(null);
  const [rerunBusy, setRerunBusy] = useState(false);
  const places = usePolling((signal) => getJson<PlaceTotals[]>("/api/places", { signal }).then((r) => r.data), 0, false);
  const latest = useRef(0);
  const latestFiles = useRef(0);

  function body(query: string, field: "query" | "question") {
    const kinds = KINDS[choices.kind];
    return { [field]: query, ...(kinds ? { kinds } : {}), ...(choices.place ? { places: [choices.place] } : {}),
      include_older_versions: choices.older };
  }

  async function ask(query: string, run: number) {
    setAnswer({ state: "loading" });
    try {
      const reply = await sendJson<AskReply>("POST", "/api/ask", body(query, "question"));
      if (run === latest.current) setAnswer({ state: "done", reply });
    } catch (error) {
      if (run === latest.current) setAnswer({ state: "failed", error: reason("The answer", error) });
    }
  }

  async function run(query: string) {
    const run = ++latest.current;
    setAsked(query);
    setAnswer({ state: "idle" });
    setSearch({ state: "loading" });
    if (isQuestion(query)) void ask(query, run);
    try {
      const reply = await sendJson<SearchReply>("POST", "/api/search", body(query, "query"));
      if (run === latest.current) setSearch({ state: "done", reply });
    } catch (error) {
      if (run === latest.current) setSearch({ state: "failed", error: reason("Passages", error) });
    }
  }

  async function showGraph(fileId: number, steps: Step[]) {
    setMapProblem(null);
    const params = new URLSearchParams({ file: String(fileId) });
    if (steps.length > 0) params.set("keep", steps.map((step) => step.id).join(","));
    try {
      const reply = (await getJson<RelationGraphReply>(`/api/relations/graph?${params}`)).data;
      const focus = reply.nodes.find((node) => node.file_id === reply.focus)!;
      setGraph(reply);
      setTrail([...steps, { id: focus.file_id, name: focus.name }]);
    } catch (error) {
      setMapProblem(messageOf(error));
    }
  }

  async function loadMapFiles(query: string, focusId?: number, autoSelectFirst = false) {
    const req = ++latestFiles.current;
    setMapBusy(true);
    setMapProblem(null);
    const params = new URLSearchParams();
    if (query.trim()) params.set("q", query.trim());
    const qs = params.toString();
    try {
      const reply = (await getJson<FileHitsReply>(`/api/relations/files${qs ? `?${qs}` : ""}`)).data;
      if (req !== latestFiles.current) return;
      setMapFiles(reply);
      const chosen = focusId ?? (autoSelectFirst ? reply.hits[0]?.file_id : undefined);
      if (chosen !== undefined) {
        await showGraph(chosen, []);
      }
    } catch (error) {
      if (req === latestFiles.current) setMapProblem(messageOf(error));
    } finally {
      if (req === latestFiles.current) setMapBusy(false);
    }
  }

  async function rerunRelations() {
    setRerunBusy(true);
    setMapProblem(null);
    try {
      const reply = await sendJson<RelationsRunReply>("POST", "/api/relations/run");
      const noun = reply.added === 1 ? "link" : "links";
      setRerunNote(`${count(reply.added)} ${noun} added, ${count(reply.updated)} changed, ${count(reply.removed)} removed.`);
      if (graph) await showGraph(graph.focus, trail.slice(0, -1));
    } catch (error) {
      setMapProblem(messageOf(error));
    } finally {
      setRerunBusy(false);
    }
  }

  useEffect(() => {
    if (q?.trim()) {
      setText(q);
      void run(q);
    }
  }, [q]); // a new address runs its search

  const ranWith = useRef(choices); // the filters the search on screen was run with
  useEffect(() => {
    if (ranWith.current === choices) return;
    ranWith.current = choices;
    if (asked.trim()) void run(asked); // a changed filter applies at once: the passages always match the filters shown
  }, [choices]);

  useChanges(() => {
    places.reload();
    if (asked.trim()) void run(asked);
  });

  function submit(query: string) {
    const hash = `#/search?q=${encodeURIComponent(query)}`;
    if (window.location.hash === hash) void run(query);
    else window.location.hash = hash; // the address changes, and with it the search
  }

  function openMap(focusId?: number) {
    setTab("map");
    if (focusId !== undefined) {
      if (mapFiles) void showGraph(focusId, []);
      else void loadMapFiles(findQuery, focusId, false);
      return;
    }
    if (!mapFiles) void loadMapFiles(findQuery, undefined, true);
  }

  function changeTab(next: ShowTab) {
    if (next === "map") openMap();
    else setTab("passages");
  }

  const pickNode = (fileId: number) => {
    const back = trail.findIndex((step) => step.id === fileId);
    void showGraph(fileId, back >= 0 ? trail.slice(0, back) : trail);
  };

  const answerReply = answer.state === "done" ? answer.reply : null;
  const nothing = answerReply?.status === "nothing_found";
  const trace = answerReply?.trace_id ?? (search.state === "done" ? search.reply.trace_id : null);
  return (
    <div className={tab === "map" ? "max-w-6xl" : "max-w-4xl"}>
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Search</h1>
      {health?.search === "down" && tab === "passages" && (
        <Notice tone="problem" title="Search is not running"><Message text={health.search_message} /></Notice>
      )}
      {health?.answers === "down" && tab === "passages" && (
        <Notice title="Written answers are not available"><Message text={health.answers_message} /></Notice>
      )}
      {health?.meaning === "off" && tab === "passages" && (
        <Notice title="Search by meaning is off"><Message text={health.meaning_message} /></Notice>
      )}
      <SearchBox text={text} onText={setText} choices={choices} onChoices={setChoices} onSubmit={submit}
        places={(places.data ?? []).map((place) => place.name)} busy={search.state === "loading"} />
      <div className="mt-5">
        <TabList label="Show" tabs={SHOW_TABS} current={tab} onChange={changeTab} prefix="search" />
      </div>

      {tab === "passages" ? (
        <div id="search-passages-panel" role="tabpanel" aria-labelledby="search-passages-tab">
          {answer.state === "loading" && <p className="mt-6 text-muted" role="status">Writing an answer from the passages…</p>}
          {answer.state === "failed" && <p className="mt-6 text-bad" role="alert"><Message text={answer.error} /></p>}
          {answerReply && <AnswerCard reply={answerReply} />}
          {search.state === "failed" && <p className="mt-6 text-bad" role="alert"><Message text={search.error} /></p>}
          {search.state === "done" && (
            <>
              {answer.state === "idle" && search.reply.hits.length > 0 && (
                <button type="button" onClick={() => void ask(asked, latest.current)}
                  className="mt-6 rounded-md border border-line bg-surface px-3 py-1.5 text-sm font-medium hover:bg-paper">
                  Answer from these passages
                </button>
              )}
              <PassageList title={nothing ? "Closest passages" : "Passages"} hits={search.reply.hits} query={asked}
                onShowOnMap={(fileId) => openMap(fileId)} />
            </>
          )}
          {trace && <HowFound key={trace} traceId={trace} />}
          {admin && <CleanExportBar choices={choices} />}
        </div>
      ) : (
        <div id="search-map-panel" role="tabpanel" aria-labelledby="search-map-tab">
          {mapProblem && <p role="alert" className="mt-4 text-sm text-bad"><Message text={mapProblem} /></p>}
          <form className="mt-6 flex flex-wrap items-end gap-3"
            onSubmit={(event) => { event.preventDefault(); void loadMapFiles(findQuery, undefined, false); }}>
            <label className="grid flex-1 gap-1 text-sm">
              <span className="font-medium">Find a file</span>
              <input type="search" value={findQuery}
                onChange={(event) => {
                  const next = event.target.value;
                  setFindQuery(next);
                  void loadMapFiles(next, undefined, false);
                }}
                placeholder="Name, title or words inside a scanned file"
                className={INPUT} />
            </label>
            <button type="submit" className={SECONDARY} disabled={mapBusy}>Find</button>
            {admin && (
              <button type="button" className={SECONDARY} disabled={rerunBusy} onClick={() => void rerunRelations()}>
                Work out relations again
              </button>
            )}
          </form>
          {rerunNote && <p className="mt-2 text-sm text-muted" role="status">{rerunNote}</p>}

          {mapFiles && (
            <Section title={mapFiles.query ? `Files for “${mapFiles.query}”` : "Files you may open"} aside={
              <p className="text-sm text-muted">{`${count(mapFiles.hits.length)} found`}</p>}>
              {!mapFiles.hits.length ? <p className="text-muted">No file you may open matches.</p> : (
                <ul className="grid max-h-72 gap-1 overflow-y-auto">
                  {mapFiles.hits.map((hit) => (
                    <li key={hit.file_id}>
                      <button type="button" onClick={() => void showGraph(hit.file_id, [])}
                        aria-pressed={graph?.focus === hit.file_id}
                        className={`w-full rounded-md px-3 py-2 text-left hover:bg-paper ${graph?.focus === hit.file_id
                          ? "bg-cobalt-soft" : ""}`}>
                        <span className="font-medium break-all">{hit.name}</span>
                        <span className="block text-sm text-muted break-all">
                          {`${kindLabel(hit.kind)} · ${size(hit.size_bytes)} · ${hit.place} / ${hit.path}`
                            + (mapFiles.query ? ` · matched in its ${hit.matched_in}` : "")}
                        </span>
                        {hit.snippet && <span className="block text-sm">{hit.snippet}</span>}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </Section>
          )}

          {graph && (
            <Section title="How it connects" aside={
              <button type="button" className={SECONDARY} onClick={() => void showGraph(trail[0].id, [])}
                disabled={trail.length < 2}>Back to the first file</button>}>
              <nav aria-label="Files looked at" className="mb-3 text-sm">
                <ol className="flex flex-wrap items-center gap-1">
                  {trail.map((step, i) => (
                    <li key={step.id} className="flex items-center gap-1">
                      {i > 0 && <span aria-hidden="true" className="text-muted">›</span>}
                      {i === trail.length - 1 ? <span className="font-medium" aria-current="page">{step.name}</span> : (
                        <button type="button" className="text-cobalt underline" onClick={() => pickNode(step.id)}>
                          {step.name}
                        </button>
                      )}
                    </li>
                  ))}
                </ol>
              </nav>
              <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
                <RelationGraph graph={graph} trail={trail.slice(0, -1).map((step) => step.id)} onPick={pickNode} />
                <FilePreview fileId={graph.focus} />
              </div>
            </Section>
          )}
        </div>
      )}
    </div>
  );
}

function exportQuery(choices: Choices, format?: "bundle" | "jsonl" | "markdown"): string {
  const params = new URLSearchParams();
  if (format) params.set("format", format);
  const kinds = KINDS[choices.kind];
  if (kinds) {
    for (const k of kinds) params.append("kinds", k);
  }
  if (choices.place) params.append("places", choices.place);
  if (choices.older) params.set("include_older_versions", "true");
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}

function CleanExportBar({ choices }: { choices: Choices }) {
  const qs = exportQuery(choices);
  const summary = usePolling(
    (signal) => getJson<ExportSummaryReply>(`/api/export/summary${qs}`, { signal }).then((r) => r.data),
    0,
    false,
  );
  useEffect(() => {
    summary.reload();
  }, [qs]);
  useChanges(summary.reload);

  if (!summary.data || summary.data.items === 0) return null;
  const s = summary.data;
  return (
    <section aria-label="Clean data for AI and analytics"
      className="mt-8 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-line bg-surface px-4 py-3 text-sm">
      <div>
        <h2 className="font-medium">Clean data for AI &amp; analytics</h2>
        <p className="text-muted tabular-nums">
          {`${count(s.items)} ${s.items === 1 ? "file" : "files"} · ${count(s.passages)} ${s.passages === 1 ? "passage" : "passages"} · `
            + `${count(s.unique_slides)} unique ${s.unique_slides === 1 ? "slide" : "slides"}`}
          {s.deduplicated_slide_uses > 0 && ` (${count(s.deduplicated_slide_uses)} repeated slide uses deduplicated)`}
          {s.deduplicated_file_copies > 0
            && ` · ${count(s.deduplicated_file_copies)} duplicate ${s.deduplicated_file_copies === 1 ? "copy" : "copies"} collapsed`}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <a href={`/api/export${exportQuery(choices, "bundle")}`} download
          title="Text, each slide's picture, the speech as sound and the transcripts, with every detail of each file"
          className="inline-flex items-center gap-1.5 rounded-md border border-cobalt bg-cobalt px-3 py-1.5 font-medium text-white hover:bg-cobalt/90">
          <Download aria-hidden="true" className="size-4" />
          Download with slides and sound (zip)
        </a>
        <a href={`/api/export${exportQuery(choices, "jsonl")}`} download
          className="inline-flex items-center gap-1.5 rounded-md border border-line bg-paper px-3 py-1.5 font-medium hover:border-cobalt">
          <Download aria-hidden="true" className="size-4 text-cobalt" />
          Download JSONL
        </a>
        <a href={`/api/export${exportQuery(choices, "markdown")}`} download
          className="inline-flex items-center gap-1.5 rounded-md border border-line bg-paper px-3 py-1.5 font-medium hover:border-cobalt">
          <Download aria-hidden="true" className="size-4 text-cobalt" />
          Download Markdown
        </a>
      </div>
    </section>
  );
}
