import { LoaderCircle } from "lucide-react";
import { ApiError, getJson, type Health, type JobReply, type SavingsReply } from "../api/client";
import { barWidths } from "../lib/bars";
import { percent, size } from "../lib/format";
import { usePolling, type Polled } from "../lib/usePolling";
import { Message, Notice } from "./Notice";

const PILL =
  "inline-flex items-center gap-2 rounded-full border border-line bg-surface px-3 py-1 text-sm hover:border-cobalt/60";

/** The name, the space saved, the files in progress and whether the database runs. */
export function TopBar({ health }: { health: Polled<Health> }) {
  return (
    <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line bg-surface px-4 py-2.5 md:px-6">
      <p className="mr-auto flex items-center gap-2.5 text-[17px] font-semibold tracking-tight">
        <span aria-hidden="true" className="flex w-5 flex-col gap-[3px]">
          <span className="h-[5px] w-5 rounded-[2px] bg-ink/75" />
          <span className="h-[5px] w-2 rounded-[2px] bg-cobalt" />
        </span>
        Slimstore
      </p>
      <SavingsPill />
      <JobsPill />
      <HealthLight health={health} />
    </header>
  );
}

/** Before and after for the scanned storage, as two bars: the whole, and what is left. */
function SavingsPill() {
  const { data } = usePolling((signal) => getJson<SavingsReply>("/api/savings", { signal }).then((r) => r.data), 10_000);
  if (!data) return null;
  if (data.before_bytes === 0) return <a href="#/storage" className={PILL}>Nothing scanned yet</a>;
  const [before, after] = barWidths(data.before_bytes, data.after_bytes, 6);
  const saved = data.saved_share >= 0;
  return (
    <a href="#/storage" className={`${PILL} gap-2.5`}>
      <span aria-hidden="true" className="flex w-8 flex-col gap-[3px]">
        <span className="h-1 rounded-full bg-muted/40" style={{ width: `${before}%` }} />
        <span className="h-1 rounded-full bg-cobalt" style={{ width: `${after}%` }} />
      </span>
      <span className="tabular-nums">
        {size(data.before_bytes)} <span aria-hidden="true">→</span>
        <span className="sr-only">to</span> {size(data.after_bytes)}
      </span>
      <span className="sr-only">, </span>
      <span className={saved ? "font-semibold text-cobalt tabular-nums" : "text-muted"}>
        {saved ? `${percent(data.saved_share)} saved` : "nothing saved yet"}
      </span>
    </a>
  );
}

function JobsPill() {
  const { data } = usePolling((signal) => getJson<JobReply[]>("/api/jobs", { signal }).then((r) => r.data), 2_000);
  const busy = data?.filter((job) => job.status === "waiting" || job.status === "working").length ?? 0;
  if (!busy) return null;
  return (
    <a href="#/library" className={PILL}>
      <LoaderCircle aria-hidden="true" className="size-4 animate-spin text-cobalt motion-reduce:animate-none" />
      {busy} {busy === 1 ? "file" : "files"} in progress
    </a>
  );
}

type HealthState =
  | { kind: "checking" }
  | { kind: "running" }
  | { kind: "database stopped"; message: string }
  | { kind: "server stopped" | "server problem"; message: string };

function healthState({ data, error }: Polled<Health>): HealthState {
  if (error) {
    const message = error instanceof Error ? error.message : String(error);
    return { kind: error instanceof ApiError && error.status === 0 ? "server stopped" : "server problem", message };
  }
  if (!data) return { kind: "checking" };
  return data.postgres === "ok" ? { kind: "running" } : { kind: "database stopped", message: data.message };
}

const LIGHT: Record<HealthState["kind"], { label: string; dot: string; text: string }> = {
  checking: { label: "Checking…", dot: "bg-line", text: "text-muted" },
  running: { label: "Database running", dot: "bg-good", text: "text-muted" },
  "database stopped": { label: "Database stopped", dot: "bg-bad", text: "text-bad font-semibold" },
  "server stopped": { label: "Server stopped", dot: "bg-bad", text: "text-bad font-semibold" },
  "server problem": { label: "Server problem", dot: "bg-bad", text: "text-bad font-semibold" },
};

function HealthLight({ health }: { health: Polled<Health> }) {
  const light = LIGHT[healthState(health).kind];
  return (
    <p role="status" className={`inline-flex items-center gap-2 text-sm ${light.text}`}>
      <span aria-hidden="true" className={`size-2.5 rounded-full ${light.dot}`} />
      {light.label}
    </p>
  );
}

const TITLES = {
  "database stopped": "The database is stopped",
  "server stopped": "Slimstore's server is stopped",
  "server problem": "Slimstore's server has a problem",
};

/** When the database or the server is down: what happened and the command that starts it. */
export function HealthNotice({ health }: { health: Polled<Health> }) {
  const state = healthState(health);
  if (state.kind === "checking" || state.kind === "running") return null;
  return (
    <Notice tone="problem" title={TITLES[state.kind]}>
      <p>
        <Message text={state.message} />. This page reconnects by itself.
      </p>
    </Notice>
  );
}
