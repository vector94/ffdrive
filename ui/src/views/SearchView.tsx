import { Download } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import {
  ApiError, type AskReply, type ExportSummaryReply, failureText, getJson, type Health, messageOf, type PlaceTotals,
  type SearchReply, sendJson,
} from "../api/client";
import { Message, Notice } from "../components/Notice";
import { useChanges } from "../lib/changes";
import { count } from "../lib/format";
import { usePolling } from "../lib/usePolling";
import { AnswerCard } from "./search/AnswerCard";
import { HowFound } from "./search/HowFound";
import { PassageList } from "./search/PassageList";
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

/** One box for anything: passages with where each one is, and for a question an answer built only from them. */
/** `admin`: the clean export, which takes everything out, is an admin's; a user searches and reads. */
export function SearchView({ q, health, admin = true }: { q: string | null; health: Health | undefined; admin?: boolean }) {
  const [text, setText] = useState(q ?? "");
  const [choices, setChoices] = useState<Choices>({ kind: "all", place: "", older: false });
  const [search, setSearch] = useState<Load<SearchReply>>({ state: "idle" });
  const [answer, setAnswer] = useState<Load<AskReply>>({ state: "idle" });
  const [asked, setAsked] = useState("");
  const places = usePolling((signal) => getJson<PlaceTotals[]>("/api/places", { signal }).then((r) => r.data), 0, false);
  const latest = useRef(0);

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

  useEffect(() => {
    if (q?.trim()) {
      setText(q);
      void run(q);
    }
  }, [q]); // a new address runs its search; the choices apply to the next one

  useChanges(() => {
    places.reload();
    if (asked.trim()) void run(asked);
  });

  function submit(query: string) {
    const hash = `#/search?q=${encodeURIComponent(query)}`;
    if (window.location.hash === hash) void run(query);
    else window.location.hash = hash; // the address changes, and with it the search
  }

  const answerReply = answer.state === "done" ? answer.reply : null;
  const nothing = answerReply?.status === "nothing_found";
  const trace = answerReply?.trace_id ?? (search.state === "done" ? search.reply.trace_id : null);
  return (
    <div className="max-w-4xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Search</h1>
      {health?.search === "down" && (
        <Notice tone="problem" title="Search is not running"><Message text={health.search_message} /></Notice>
      )}
      {health?.answers === "down" && (
        <Notice title="Written answers are not available"><Message text={health.answers_message} /></Notice>
      )}
      {health?.meaning === "off" && (
        <Notice title="Search by meaning is off"><Message text={health.meaning_message} /></Notice>
      )}
      <SearchBox text={text} onText={setText} choices={choices} onChoices={setChoices} onSubmit={submit}
        places={(places.data ?? []).map((place) => place.name)} busy={search.state === "loading"} />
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
          <PassageList title={nothing ? "Closest passages" : "Passages"} hits={search.reply.hits} query={asked} />
        </>
      )}
      {trace && <HowFound key={trace} traceId={trace} />}
      {admin && <CleanExportBar choices={choices} />}
    </div>
  );
}

function exportQuery(choices: Choices, format?: "jsonl" | "markdown"): string {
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
          {s.deduplicated_file_copies > 0 && ` · ${count(s.deduplicated_file_copies)} duplicate copies collapsed`}
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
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
