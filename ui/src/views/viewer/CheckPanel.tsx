import type { LogEntry, Section } from "../../api/client";
import { Failure } from "../../components/Failure";
import { STEP_NAMES } from "../library/JobsPanel";

const STEPS = ["check", "speech", "slides", "link", "package"];

/** The processing log, by step: why each step decided what it did. The selected section's own entries are marked. */
export function CheckPanel({ log, error, section }: {
  log: LogEntry[] | undefined;
  error: unknown;
  section: Section | null; // none when nothing was found
}) {
  if (error) return <Failure what="The log" error={error} className="text-sm" />;
  if (!log) return <p className="text-sm text-muted">Loading…</p>;
  if (!log.length) {
    return (
      <p className="text-sm">
        This file was processed before Slimstore kept a log. Delete it and add it again to see the log.
      </p>
    );
  }
  const steps = [...STEPS, ...new Set(log.map((entry) => entry.step).filter((step) => !STEPS.includes(step)))];
  return (
    <div className="grid gap-5">
      {steps.map((step) => {
        const entries = inTimeOrder(log.filter((entry) => entry.step === step));
        if (!entries.length) return null;
        return (
          <section key={step} aria-label={STEP_NAMES[step] ?? step}>
            <h3 className="text-sm font-semibold">{STEP_NAMES[step] ?? step}</h3>
            <ol className="mt-1.5 grid gap-1">
              {entries.map((entry, i) => {
                const mine = section !== null && shows(entry, section);
                return (
                  <li key={i} aria-current={mine ? "true" : undefined}
                    className={`rounded border-l-2 px-2 py-1 text-[13px] leading-5 ${
                      mine ? "border-cobalt bg-cobalt-soft" : "border-transparent"}`}>
                    {entry.message}
                    {mine && (
                      <span className="ml-2 rounded bg-surface px-1.5 py-px text-xs font-semibold whitespace-nowrap text-cobalt">
                        This section
                      </span>
                    )}
                  </li>
                );
              })}
            </ol>
          </section>
        );
      })}
    </div>
  );
}

function times(entry: LogEntry): [number, number] | null {
  const { start_s: start, end_s: end } = entry.data;
  return typeof start === "number" && typeof end === "number" ? [start, end] : null;
}

/** Whether an entry is about a stretch of time that overlaps the section. */
function shows(entry: LogEntry, section: Section): boolean {
  const span = times(entry);
  return span !== null && Math.min(span[1], section.end) - Math.max(span[0], section.start) > 0;
}

/** Entries about a stretch of time in time order, after the ones about the whole file, as written. */
function inTimeOrder(entries: LogEntry[]): LogEntry[] {
  return [...entries].sort((a, b) => (times(a)?.[0] ?? -1) - (times(b)?.[0] ?? -1));
}
