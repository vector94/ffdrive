import { X } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import {
  type ExportDocumentReply, type ExportPlanReply, type ExportReadReply, type FileHitReply, type FileHitsReply, getJson,
  messageOf, sendJson,
} from "../api/client";
import { Message } from "../components/Notice";
import { Section } from "../components/Section";
import { count } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";
import { kindLabel, RELATIONS } from "./search/RelationGraph";

const STEPS = [
  { steps: 0, label: "Only these files" },
  { steps: 1, label: "1 step" },
  { steps: 2, label: "2 steps" },
  { steps: 3, label: "3 steps" },
];
const STRENGTHS = [0, 0.3, 0.5, 0.7, 0.9];

type Plan = { state: "idle" } | { state: "loading" } | { state: "done"; reply: ExportPlanReply } | {
  state: "failed"; error: string };

/** How much of a document the export holds, in words. */
function textOf(document: ExportDocumentReply): string {
  if (document.text === "read") {
    const unit = document.kind === "recording" ? "stretch" : document.kind === "pptx" ? "slide" : "page";
    const plural = unit === "stretch" ? "stretches" : `${unit}s`;
    return `${count(document.parts)} ${document.parts === 1 ? unit : plural} read`;
  }
  if (document.text === "as is") return "its own text, as it is";
  return document.text === "not read" ? "not read yet" : `no text: ${document.why}`;
}

/** Picks files to start from, follows the relation map from them, and downloads what it gathers as one pack an AI
 * agent reads directly. */
export function ExportView() {
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<FileHitsReply | null>(null);
  const [finding, setFinding] = useState(false);
  const [findProblem, setFindProblem] = useState<string | null>(null);
  const [seeds, setSeeds] = useState<FileHitReply[]>([]);
  const [steps, setSteps] = useState(2);
  const [kinds, setKinds] = useState<string[]>(Object.keys(RELATIONS));
  const [least, setLeast] = useState(0);
  const [newestOnly, setNewestOnly] = useState(true);
  const [plan, setPlan] = useState<Plan>({ state: "idle" });
  const [again, setAgain] = useState(0); // asked to look again, after files were read
  const [reading, setReading] = useState<{ queued: string[] } | { problem: string } | null>(null);

  const params = new URLSearchParams();
  for (const seed of seeds) params.append("seed", String(seed.file_id));
  params.set("steps", String(kinds.length ? steps : 0)); // no kind ticked: nothing to follow
  for (const kind of kinds) params.append("kind", kind);
  params.set("min_strength", String(least));
  params.set("newest_only", String(newestOnly));
  const asked = params.toString();

  useEffect(() => {
    if (!seeds.length) {
      setPlan({ state: "idle" });
      return;
    }
    const stop = new AbortController();
    setPlan({ state: "loading" });
    getJson<ExportPlanReply>(`/api/export/plan?${asked}`, { signal: stop.signal })
      .then((reply) => setPlan({ state: "done", reply: reply.data }))
      .catch((error) => {
        if (!stop.signal.aborted) setPlan({ state: "failed", error: messageOf(error) });
      });
    return () => stop.abort();
  }, [asked, again, seeds.length]);

  async function find(event: FormEvent) {
    event.preventDefault();
    setFinding(true);
    setFindProblem(null);
    const search = new URLSearchParams();
    if (query.trim()) search.set("q", query.trim());
    try {
      setFound((await getJson<FileHitsReply>(`/api/relations/files?${search}`)).data);
    } catch (error) {
      setFindProblem(messageOf(error));
    } finally {
      setFinding(false);
    }
  }

  function toggleSeed(hit: FileHitReply) {
    setReading(null);
    setSeeds((chosen) => chosen.some((seed) => seed.file_id === hit.file_id)
      ? chosen.filter((seed) => seed.file_id !== hit.file_id) : [...chosen, hit]);
  }

  async function readUnread() {
    try {
      setReading(await sendJson<ExportReadReply>("POST", `/api/export/read?${asked}`));
    } catch (error) {
      setReading({ problem: messageOf(error) });
    }
  }

  const reply = plan.state === "done" ? plan.reply : null;
  const unread = reply?.documents.filter((document) => document.text === "not read").length ?? 0;
  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-2 text-[22px] font-semibold tracking-tight">Export</h1>
      <p className="max-w-3xl text-muted">
        Choose the files to start from. The export follows the relation map from them and gathers the files it leads
        to into one pack an AI agent reads directly: a guide with the reading order, one Markdown file per document
        with its text, the text in parts that say how to cite them, and the map itself.
      </p>

      <Section title="Start from">
        <form onSubmit={(event) => void find(event)} className="flex flex-wrap items-end gap-3">
          <label className="flex min-w-60 flex-1 flex-col gap-1.5 text-sm font-medium">
            Find files
            <input type="search" value={query} onChange={(event) => setQuery(event.target.value)}
              placeholder="A name, a title, or words in the file"
              className="rounded-md border border-line bg-surface px-3 py-2 text-[15px] font-normal" />
          </label>
          <button type="submit" disabled={finding} className={SECONDARY}>Find</button>
        </form>
        {findProblem && <p role="alert" className="mt-3 text-sm text-bad"><Message text={findProblem} /></p>}
        {found && (
          !found.hits.length ? <p className="mt-3 text-muted">No file you may view matches.</p> : (
            <ul aria-label="Files found" className="mt-3 grid max-h-64 gap-1 overflow-y-auto">
              {found.hits.map((hit) => {
                const chosen = seeds.some((seed) => seed.file_id === hit.file_id);
                return (
                  <li key={hit.file_id}>
                    <button type="button" aria-pressed={chosen} onClick={() => toggleSeed(hit)}
                      className={`w-full rounded-md px-3 py-2 text-left hover:bg-paper ${chosen ? "bg-cobalt-soft" : ""}`}>
                      <span className="font-medium break-all">{hit.name}</span>
                      <span className="block text-sm text-muted break-all">
                        {`${kindLabel(hit.kind)} · ${hit.place} / ${hit.path}`}
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          ))}
        {seeds.length > 0 && (
          <ul aria-label="Files to start from" className="mt-4 flex flex-wrap gap-2">
            {seeds.map((seed) => (
              <li key={seed.file_id} className="flex items-center gap-1 rounded-full bg-cobalt-soft py-1 pr-1 pl-3 text-sm">
                {seed.name}
                <button type="button" onClick={() => toggleSeed(seed)} aria-label={`Leave out ${seed.name}`}
                  className="rounded-full p-1 hover:bg-surface">
                  <X aria-hidden="true" className="size-3.5" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Follow the map">
        <div className="flex flex-wrap gap-x-8 gap-y-4 text-sm">
          <label className="flex flex-col gap-1.5 font-medium">
            How far
            <select value={steps} onChange={(event) => setSteps(Number(event.target.value))}
              className="rounded-md border border-line bg-surface px-2 py-1.5 font-normal">
              {STEPS.map((choice) => <option key={choice.steps} value={choice.steps}>{choice.label}</option>)}
            </select>
          </label>
          <fieldset className="flex flex-col gap-1.5">
            <legend className="mb-1.5 font-medium">Along</legend>
            <div className="flex flex-wrap gap-x-4 gap-y-1">
              {Object.entries(RELATIONS).map(([kind, { label }]) => (
                <label key={kind} className="flex items-center gap-2">
                  <input type="checkbox" checked={kinds.includes(kind)} disabled={steps === 0}
                    onChange={(event) => setKinds((ticked) => event.target.checked
                      ? [...ticked, kind] : ticked.filter((other) => other !== kind))} />
                  {label}
                </label>
              ))}
            </div>
          </fieldset>
          <label className="flex flex-col gap-1.5 font-medium">
            Least strength
            <select value={least} onChange={(event) => setLeast(Number(event.target.value))} disabled={steps === 0}
              className="rounded-md border border-line bg-surface px-2 py-1.5 font-normal">
              {STRENGTHS.map((strength) => (
                <option key={strength} value={strength}>{strength === 0 ? "Any" : strength.toFixed(1)}</option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-2 self-end pb-1.5">
            <input type="checkbox" checked={newestOnly} onChange={(event) => setNewestOnly(event.target.checked)} />
            Newest versions only
          </label>
        </div>
      </Section>

      <Section title="What goes in" aside={reply && (
        <p className="text-sm text-muted tabular-nums">
          {`${count(reply.documents.length)} documents · ${count(reply.characters)} characters of text, about `
            + `${count(Math.ceil(reply.characters / 4))} tokens · as ${reply.viewer}`}
        </p>)}>
        {plan.state === "idle" && <p className="text-muted">Choose at least one file to start from.</p>}
        {plan.state === "loading" && <p className="text-muted" role="status">Following the map…</p>}
        {plan.state === "failed" && <p role="alert" className="text-bad"><Message text={plan.error} /></p>}
        {reply && (
          <>
            <ol aria-label="Documents in the export" className="grid gap-2">
              {reply.documents.map((document) => (
                <li key={document.id} className="rounded-md border border-line bg-surface px-4 py-3">
                  <p className="font-medium break-all">
                    <span className="mr-2 text-muted tabular-nums">{document.id}</span>
                    {document.name}
                    {document.copies > 0 && (
                      <span className="ml-2 text-sm font-normal text-muted">
                        {`and ${document.copies} ${document.copies === 1 ? "copy" : "copies"}, exported once`}
                      </span>
                    )}
                  </p>
                  <p className="text-sm text-muted break-all">
                    {`${kindLabel(document.kind)} · ${document.place} / ${document.path}`}
                  </p>
                  <p className="mt-1 text-sm">{`${capital(document.how)}. Text: ${textOf(document)}.`}</p>
                </li>
              ))}
            </ol>
            {(reply.left_out.length > 0 || reply.cut > 0) && (
              <div className="mt-4 text-sm text-muted">
                {reply.left_out.map((left) => (
                  <p key={left.id}>{`Left out: ${left.name} (${left.place} / ${left.path}), an older version of `
                    + `${left.newer}.`}</p>
                ))}
                {reply.cut > 0 && (
                  <p>{`Left out: ${count(reply.cut)} more files the map led to, the weakest links first.`}</p>
                )}
              </div>
            )}
            <div className="mt-6 flex flex-wrap items-center gap-3">
              <a href={`/api/export/pack?${asked}`} download={reply.file_name} className={PRIMARY}>
                Download the export
              </a>
              {unread > 0 && (
                <button type="button" className={SECONDARY} onClick={() => void readUnread()}>
                  {`Read the ${unread === 1 ? "document" : `${count(unread)} documents`} not read yet`}
                </button>
              )}
              {reading && "queued" in reading && (
                <button type="button" className={SECONDARY} onClick={() => setAgain((n) => n + 1)}>Look again</button>
              )}
            </div>
            {reading && "queued" in reading && (
              <p role="status" className="mt-3 text-sm">
                {`Reading ${reading.queued.join(", ")}. The Library shows how far it has got; once they are read, `
                  + "look again and their text goes in the export."}
              </p>
            )}
            {reading && "problem" in reading && (
              <p role="alert" className="mt-3 text-sm text-bad"><Message text={reading.problem} /></p>
            )}
          </>
        )}
      </Section>
    </div>
  );
}

function capital(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}
