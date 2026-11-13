import { useEffect, useRef, useState } from "react";
import {
  ApiError, type AskReply, failureText, getJson, type GraphReply, type Health, messageOf, type PlaceTotals,
  type RelationSearchReply, type SearchReply, sendJson,
} from "../api/client";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { size } from "../lib/format";
import { SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";
import { AnswerCard } from "./search/AnswerCard";
import { HowFound } from "./search/HowFound";
import { PassageList } from "./search/PassageList";
import { kindLabel, RelationGraph } from "./search/RelationGraph";
import { type Choices, SearchBox } from "./search/SearchBox";

const ASKING = new Set(["what", "when", "where", "who", "why", "how", "which", "is", "are", "does", "do", "can",
  "should", "could", "summarise", "summarize", "explain", "list", "compare", "describe", "tell"]);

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
type Step = { id: number; name: string };

/** One box for anything: passages with where each one is, an answer built only from them, and a two-step map of how
 * scanned files connect. */
export function SearchView({ q, health }: { q: string | null; health: Health | undefined }) {
  const [text, setText] = useState(q ?? "");
  const [choices, setChoices] = useState<Choices>({ kind: "all", place: "", older: false });
  const [viewAs, setViewAs] = useState("");
  const [tab, setTab] = useState<"passages" | "map">("passages");
  const [search, setSearch] = useState<Load<SearchReply>>({ state: "idle" });
  const [answer, setAnswer] = useState<Load<AskReply>>({ state: "idle" });
  const [asked, setAsked] = useState("");
  const [askedAs, setAskedAs] = useState("");
  const [mapFiles, setMapFiles] = useState<RelationSearchReply | null>(null);
  const [trail, setTrail] = useState<Step[]>([]);
  const [graph, setGraph] = useState<GraphReply | null>(null);
  const [mapBusy, setMapBusy] = useState(false);
  const [mapProblem, setMapProblem] = useState<string | null>(null);
  const places = usePolling((signal) => getJson<PlaceTotals[]>("/api/places", { signal }).then((r) => r.data), 0, false);
  const latest = useRef(0);

  function body(query: string, field: "query" | "question") {
    const kinds = KINDS[choices.kind];
    const viewer = viewAs.trim();
    return {
      [field]: query,
      ...(kinds ? { kinds } : {}),
      ...(choices.place ? { places: [choices.place] } : {}),
      include_older_versions: choices.older,
      ...(viewer ? { view_as: viewer } : {}),
    };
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
    setAskedAs(viewAs.trim());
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
    if (viewAs.trim()) params.set("viewer", viewAs.trim());
    for (const step of steps) params.append("keep", String(step.id));
    try {
      const reply = (await getJson<GraphReply>(`/api/relations/graph?${params}`)).data;
      const focus = reply.nodes.find((node) => node.file_id === reply.focus)!;
      setGraph(reply);
      setTrail([...steps, { id: focus.file_id, name: focus.name }]);
    } catch (error) {
      setMapProblem(messageOf(error));
    }
  }

  async function loadMapFiles(query: string, focusId?: number) {
    setMapBusy(true);
    setMapProblem(null);
    const params = new URLSearchParams();
    if (query.trim()) params.set("q", query.trim());
    if (viewAs.trim()) params.set("viewer", viewAs.trim());
    const qs = params.toString();
    try {
      const reply = (await getJson<RelationSearchReply>(`/api/relations/files${qs ? `?${qs}` : ""}`)).data;
      setMapFiles(reply);
      const chosen = focusId ?? reply.hits[0]?.file_id;
      if (chosen !== undefined) {
        await showGraph(chosen, []);
      } else {
        setGraph(null);
        setTrail([]);
      }
    } catch (error) {
      setMapProblem(messageOf(error));
    } finally {
      setMapBusy(false);
    }
  }

  useEffect(() => {
    if (q?.trim()) {
      setText(q);
      void run(q);
    }
  }, [q]); // a new address runs its search; the choices apply to the next one

  function submit(query: string) {
    if (tab === "map") {
      void loadMapFiles(query);
      if (!query) return;
    }
    if (!query) return;
    const hash = `#/search?q=${encodeURIComponent(query)}`;
    if (window.location.hash === hash) void run(query);
    else window.location.hash = hash; // the address changes, and with it the search
  }

  function openMap(focusId?: number) {
    setTab("map");
    if (focusId !== undefined) {
      if (mapFiles) void showGraph(focusId, []);
      else void loadMapFiles(text, focusId);
      return;
    }
    if (!mapFiles) void loadMapFiles(text);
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
      <SearchBox text={text} onText={setText} choices={choices} onChoices={setChoices} viewAs={viewAs}
        onViewAs={setViewAs} onSubmit={submit} allowEmptySubmit={tab === "map"}
        places={(places.data ?? []).map((place) => place.name)} busy={search.state === "loading" || mapBusy} />
      <div role="tablist" aria-label="Search results view" className="mt-5 flex gap-2 border-b border-line">
        <button type="button" role="tab" aria-selected={tab === "passages"} onClick={() => setTab("passages")}
          className={`border-b-2 px-3 py-2 text-sm font-medium ${tab === "passages"
            ? "border-cobalt text-cobalt" : "border-transparent text-muted hover:text-ink"}`}>
          Passages
        </button>
        <button type="button" role="tab" aria-selected={tab === "map"} onClick={() => openMap()}
          className={`border-b-2 px-3 py-2 text-sm font-medium ${tab === "map"
            ? "border-cobalt text-cobalt" : "border-transparent text-muted hover:text-ink"}`}>
          Map
        </button>
      </div>

      {tab === "passages" ? (
        <>
          {answer.state === "loading" && (
            <p className="mt-6 text-muted" role="status">Writing an answer from the passages…</p>
          )}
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
          {trace && <HowFound key={`${trace}:${askedAs}`} traceId={trace} viewAs={askedAs} />}
        </>
      ) : (
        <>
          {mapProblem && <p role="alert" className="mt-4 text-sm text-bad"><Message text={mapProblem} /></p>}
          {mapFiles && (
            <Section title={mapFiles.query ? `Files for “${mapFiles.query}”` : "Files you may view"} aside={
              <p className="text-sm text-muted">{`${mapFiles.hits.length} found, as ${mapFiles.viewer}`}</p>}>
              {!mapFiles.hits.length ? <p className="text-muted">No file you may view matches.</p> : (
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
              <RelationGraph graph={graph} trail={trail.slice(0, -1).map((step) => step.id)} onPick={pickNode} />
            </Section>
          )}
        </>
      )}
    </div>
  );
}
