import { Check, LoaderCircle, X } from "lucide-react";
import type { JobReply } from "../../api/client";
import { Section } from "../../components/Section";
import { clock, percent, size } from "../../lib/format";

const RECORDING_STEPS = ["check", "speech", "slides", "link", "package"];
export const STEP_NAMES: Record<string, string> = {
  check: "Check", speech: "Speech to text", slides: "Slides", link: "Link", package: "Package", pages: "Pages",
};

/** The files being processed: each step, a bar, the share done, what is happening now and the time it took. */
export function JobsPanel({ jobs }: { jobs: JobReply[] }) {
  if (!jobs.length) return null;
  return (
    <Section title="Processing">
      <ul className="grid gap-3">
        {jobs.map((job) => (
          <Job key={job.id} job={job} />
        ))}
      </ul>
    </Section>
  );
}

function Job({ job }: { job: JobReply }) {
  const steps = job.kind === "pdf" ? ["pages"] : RECORDING_STEPS;
  const current = job.step ? steps.indexOf(job.step) : -1;
  const share = job.status === "done" ? 100 : job.fraction === null ? null : Math.floor(job.fraction * 100);
  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="font-medium break-all" title={job.path}>{job.name}</p>
        <p className={`text-sm ${job.status === "failed" ? "text-bad" : "text-muted"}`}>{stateText(job)}</p>
      </div>
      <ol aria-label="Steps" className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
        {steps.map((step, i) => {
          const state = job.status === "done" || i < current
            ? "done" : i === current ? (job.status === "failed" ? "failed" : "now") : "later";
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
      {job.status !== "waiting" && (
        <div role="progressbar" aria-label={job.name} aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={share ?? undefined} className="mt-2 h-1.5 overflow-hidden rounded-full bg-line">
          <div
            className={`h-full rounded-full ${job.status === "failed" ? "bg-bad" : "bg-cobalt"} ${
              share === null ? "w-1/3 animate-pulse motion-reduce:animate-none" : ""}`}
            style={share === null ? undefined : { width: `${share}%` }}
          />
        </div>
      )}
      <p className="mt-1.5 flex flex-wrap gap-x-4 text-sm text-muted tabular-nums">
        {progressParts(job, share).map((part) => (
          <span key={part}>{part}</span>
        ))}
      </p>
    </li>
  );
}

function stateText(job: JobReply): string {
  if (job.status === "waiting") return "Waiting";
  if (job.status === "working") return `${STEP_NAMES[job.step ?? ""] ?? "Starting"}…`;
  if (job.status === "failed") return job.message.charAt(0).toUpperCase() + job.message.slice(1);
  if (job.kind === "pdf") return `Done: ${job.message}`;
  if (job.size_before === null || job.size_after === null) return "Done";
  return `Done: ${size(job.size_before)} → ${size(job.size_after)} (${percent(1 - job.size_after / job.size_before)} saved)`;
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
