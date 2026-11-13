import { CircleUserRound, LoaderCircle, LogOut, UserCheck } from "lucide-react";
import { useState } from "react";
import {
  getJson, messageOf, sendJson, type DemoPersonaReply, type Health, type JobReply, type MeReply, type SavingsReply,
} from "../api/client";
import { barWidths } from "../lib/bars";
import { announceChange, useChanges } from "../lib/changes";
import { count, percent, size } from "../lib/format";
import { healthState, type HealthState } from "../lib/health";
import { SECONDARY } from "../lib/styles";
import { usePolling, type Polled } from "../lib/usePolling";
import { Message, Notice } from "./Notice";

const PILL =
  "inline-flex items-center gap-2 rounded-full border border-line bg-surface px-3 py-1 text-sm hover:border-cobalt/60";

/** The name; for an admin, the space saved and the files in progress; whether the database runs; and who is signed
 * in, with Sign out. */
export function TopBar({ health, me, onSignOut }: {
  health: Polled<Health>;
  me: MeReply | null; // no one signed in, or not known yet
  onSignOut: () => Promise<void>;
}) {
  const admin = me?.role === "admin";
  return (
    <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-b border-line bg-surface px-4 py-2.5 md:px-6">
      <p className="mr-auto flex items-center gap-2.5 text-[17px] font-semibold tracking-tight">
        <span aria-hidden="true" className="flex w-5 flex-col gap-[3px]">
          <span className="h-[5px] w-5 rounded-[2px] bg-ink/75" />
          <span className="h-[5px] w-2 rounded-[2px] bg-cobalt" />
        </span>
        ffdrive
      </p>
      {admin && <PersonaPill health={health} />}
      {admin && <SavingsPill />}
      {admin && <JobsPill />}
      <HealthLight health={health} />
      {me && <SignedIn me={me} onSignOut={onSignOut} />}
    </header>
  );
}

/** Who is signed in, as what, and Sign out. A sign-out the server cannot hear leaves the session as it was: the bar
 * says so rather than pretend. */
function SignedIn({ me, onSignOut }: { me: MeReply; onSignOut: () => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);

  async function signOut() {
    setBusy(true);
    setRefused(null);
    try {
      await onSignOut();
    } catch (failure) {
      setRefused(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <p className="inline-flex items-center gap-2 border-l border-line pl-3 text-sm">
        <CircleUserRound aria-hidden="true" className="size-[18px] text-muted" />
        <span>
          <span className="sr-only">Signed in as </span>
          <span className="font-medium">{me.name}</span>
          <span className="text-muted">, {me.role}</span>
        </span>
      </p>
      <button type="button" onClick={() => void signOut()} disabled={busy} className={SECONDARY}>
        <LogOut aria-hidden="true" className="size-4" />
        Sign out
      </button>
      {refused && (
        <p role="alert" className="basis-full text-sm text-bad md:text-right">
          Still signed in. <Message text={refused} />
        </p>
      )}
    </>
  );
}

function PersonaPill({ health }: { health: Polled<Health> }) {
  const personas = health.data?.demo_personas;
  const viewingAs = health.data?.viewing_as;
  if (personas && personas.length > 0) {
    async function switchPersona(name: string) {
      await sendJson<DemoPersonaReply>("POST", "/api/demo-persona", { name });
      health.reload();
      announceChange();
    }
    return (
      <label className={`${PILL} gap-1.5`}>
        <UserCheck aria-hidden="true" className="size-4 text-cobalt" />
        <span className="text-muted">Viewing as:</span>
        <select
          aria-label="Viewing as"
          value={viewingAs ?? personas[0].name}
          onChange={(e) => void switchPersona(e.target.value)}
          className="bg-transparent font-medium text-ink outline-none"
        >
          {personas.map((p) => (
            <option key={p.name} value={p.name}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
    );
  }
  if (viewingAs && viewingAs !== "Everyone") {
    return (
      <span className={PILL}>
        <UserCheck aria-hidden="true" className="size-4 text-cobalt" />
        <span className="text-muted">Viewing as:</span>
        <span className="font-medium">{viewingAs}</span>
      </span>
    );
  }
  return null;
}

/** The scanned places as they are now, what clean-up has really freed from them, and what its open proposals could
 * free. Only space clean-up has carried out counts as freed: a proposal is never shown as saved. The two bars are the
 * places now, and what the open proposals would leave. */
function SavingsPill() {
  const { data, reload } = usePolling(
    (signal) => getJson<SavingsReply>("/api/savings", { signal }).then((r) => r.data), 10_000);
  useChanges(reload); // a scan, a delete or a finished file shows here at once
  if (!data) return null;
  if (data.before_bytes === 0) return <a href="#/storage" className={PILL}>Nothing scanned yet</a>;
  const places = data.before_bytes;
  const freed = data.freed_bytes ?? 0;
  const could = data.would_free_bytes ?? 0;
  const open = data.open_proposals ?? 0;
  const estimated = data.would_free_estimated ?? false;
  const [now, later] = barWidths(places, Math.max(0, places - could), 6);
  const freedText = freed > 0 ? `freed ${size(freed)}` : "nothing freed yet";
  const share = percent(could / places);
  const label = `Scanned places: ${size(places)}. `
    + (freed > 0 ? `Clean-up has freed ${size(freed)}.` : "Nothing freed yet.")
    + (open > 0 && could > 0
      ? ` ${count(open)} open ${open === 1 ? "proposal" : "proposals"} could free ${estimated ? "about " : ""}`
        + `${size(could)}, ${share} of the space.`
      : " No open proposals.");
  return (
    <a href="#/storage" aria-label={label} title={label} className={`${PILL} gap-2.5`}>
      <span aria-hidden="true" className="flex w-8 flex-col gap-[3px]">
        <span className="h-1 rounded-full bg-muted/40" style={{ width: `${now}%` }} />
        <span className="h-1 rounded-full bg-cobalt" style={{ width: `${later}%` }} />
      </span>
      <span className="tabular-nums">{size(places)}</span>
      <span className={freed > 0 ? "font-semibold text-cobalt tabular-nums" : "text-muted"}>{freedText}</span>
      {open > 0 && could > 0 && (
        <span className="tabular-nums text-cobalt">{`could free ${estimated ? "~" : ""}${size(could)} (${share})`}</span>
      )}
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
  "server stopped": "ffdrive's server is stopped",
  "server problem": "ffdrive's server has a problem",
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
