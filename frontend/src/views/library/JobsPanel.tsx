import { Check, LoaderCircle, X } from "lucide-react";
import type { JobReply } from "../../api/client";
import { Section } from "../../components/Section";
import { clock, percent, size } from "../../lib/format";

// Every kind ends with the index step, which gives its pieces their search vectors.
const RECORDING_STEPS = ["check", "speech", "slides", "link", "package", "index"];
const PDF_STEPS = ["pages", "package", "index"];
const DECK_STEPS = ["slides", "index"];
const PAGE_STEPS = ["pages", "index"]; // documents and pictures
export const STEP_NAMES: Record<string, string> = {
  check: "Check", speech: "Speech to text", slides: "Slides", link: "Link", package: "Package", pages: "Pages",
  index: "Index",
};
const ORDER: Record<JobReply["status"], number> = { working: 0, waiting: 1, failed: 2, done: 3 };

/** The files being processed: what runs now first, then what waits, what failed, and one line for each that is
 * done. A file at work shows each step, a bar, the share done, what is happening and the time it has taken. */
export function JobsPanel({ jobs }: { jobs: JobReply[] }) {
  if (!jobs.length) return null;
  const ordered = [...jobs].sort((a, b) => ORDER[a.status] - ORDER[b.status] || a.id - b.id);
  return (
    <Section title="Processing">
      <ul className="grid gap-2">
        {ordered.map((job) => (job.status === "done" ? <Done key={job.id} job={job} /> : <Job key={job.id} job={job} />))}
      </ul>
    </Section>
  );
}

function Done({ job }: { job: JobReply }) {
  return (
    <li className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 rounded-md border border-line bg-surface px-4 py-2 text-sm">
      <span className="flex min-w-0 items-center gap-2">
        <Check aria-hidden="true" className="size-4 shrink-0 text-good" />
        <span className="font-medium break-all" title={job.path}>{job.name}</span>
      </span>
      <span className="text-muted tabular-nums">
        {stateText(job)}
        {job.started !== null && job.finished !== null && `, took ${clock(job.finished - job.started)}`}
      </span>
    </li>
  );
}

function Job({ job }: { job: JobReply }) {
  const steps = job.kind === "pdf" ? PDF_STEPS : job.kind === "pptx" ? DECK_STEPS
    : job.kind === "recording" ? RECORDING_STEPS : PAGE_STEPS;
  const current = job.step ? steps.indexOf(job.step) : -1;
  const failed = job.status === "failed";
  const share = job.fraction === null ? null : Math.floor(job.fraction * 100);
  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="font-medium break-all" title={job.path}>{job.name}</p>
        {!failed && <p className="text-sm text-muted">{stateText(job)}</p>}
      </div>
      {failed && <p className="mt-1 text-sm text-bad">{stateText(job)}</p>}
      <ol aria-label="Steps" className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
        {steps.map((step, i) => {
          const state = i < current ? "done" : i === current ? (failed ? "failed" : job.status === "working" ? "now" : "later") : "later";
          return (
            <li key={step} aria-current={state === "now" ? "step" : undefined}
              className={`flex items-center gap-1 ${state === "now" ? "font-semibold text-cobalt" : state === "failed" ? "font-semibold text-bad" : state === "done" ? "text-ink" : "text-muted"}`}>
              {state === "done" && <Check aria-hidden="true" className="size-3.5" />}
              {state === "failed" && <X aria-hidden="true" className="size-3.5" />}
              {state === "now" && <LoaderCircle aria-hidden="true" className="size-3.5 animate-spin motion-reduce:animate-none" />}
              <span>{STEP_NAMES[step]}</span>
              {state === "done" && <span className="sr-only">(done)</span>}
              {state === "failed" && <span className="sr-only">(failed)</span>}
            </li>
          );
        })}
      </ol>
      {job.status === "working" && (
        <div role="progressbar" aria-label={job.name} aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={share ?? undefined} aria-valuetext={share === null ? "working" : `${share}%`}
          className="mt-2 h-1.5 overflow-hidden rounded-full bg-line">
          {share === null ? (
            // how far is not known for this step: a calm full-width pulse, never a part-filled bar
            <div className="h-full w-full rounded-full bg-cobalt/35 animate-pulse motion-reduce:animate-none" />
          ) : (
            <div className="h-full rounded-full bg-cobalt" style={{ width: `${share}%` }} />
          )}
        </div>
      )}
      <p className="mt-1.5 flex flex-wrap gap-x-4 text-sm text-muted tabular-nums">
        {progressParts(job, share).map((part) => (
          <span key={part}>{part}</span>
        ))}
      </p>
      {failed && job.detail && (
        <details className="mt-1 text-sm">
          <summary className="cursor-pointer text-muted">Details</summary>
          <pre className="mt-1 font-mono text-xs whitespace-pre-wrap break-all text-muted">{job.detail}</pre>
        </details>
      )}
    </li>
  );
}

function stateText(job: JobReply): string {
  if (job.status === "waiting") return "Waiting";
  if (job.status === "working") return `${STEP_NAMES[job.step ?? ""] ?? "Starting"}…`;
  if (job.status === "failed") return job.message.charAt(0).toUpperCase() + job.message.slice(1);
  const sizes = job.size_before === null || job.size_after === null ? null
    : `${size(job.size_before)} → ${size(job.size_after)} (${percent(1 - job.size_after / job.size_before)} saved)`;
  // So many pages or slides, a recording's sizes, and what the index step says when the search model is missing.
  const parts = [job.message, sizes].filter(Boolean);
  return parts.length ? `Done: ${parts.join(", ")}` : "Done";
}

function progressParts(job: JobReply, share: number | null): string[] {
  const parts: string[] = [];
  if (job.status === "working" && share !== null) parts.push(`${share}%`);
  if (job.status === "working" && job.detail) parts.push(job.detail);
  if (job.started !== null) {
    parts.push(job.finished !== null
      ? `took ${clock(job.finished - job.started)}`
      : `${clock(Date.now() / 1000 - job.started)} elapsed`);
  }
  return parts;
}
