import { useId, useRef, useState, type FormEvent } from "react";
import {
  getJson, messageOf, sendForm, sendJson,
  type AccessReply, type AuditImportReply, type LargeKind, type ScheduleReply, type SettingsBody, type SettingsReply,
} from "../api/client";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { announceChange, useChanges } from "../lib/changes";
import { count } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] tabular-nums";
const MB = 1_000_000;
const KINDS: { kind: LargeKind; label: string }[] = [
  { kind: "recording", label: "Recordings" }, { kind: "pdf", label: "PDFs" }, { kind: "document", label: "Documents" },
  { kind: "image", label: "Pictures" }, { kind: "other", label: "Other files" },
];

type Said = { text: string; problem: boolean } | null;

export function SettingsView() {
  const settings = usePolling((signal) => getJson<SettingsReply>("/api/settings", { signal }).then((r) => r.data), 0,
    false);
  const scans = usePolling((signal) => getJson<ScheduleReply[]>("/api/settings/scans", { signal }).then((r) => r.data),
    30_000);
  const access = usePolling((signal) => getJson<AccessReply[]>("/api/settings/access", { signal }).then((r) => r.data),
    0, false);
  useChanges(() => {
    scans.reload();
    access.reload();
  });
  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Settings</h1>
      <Notice title="These rules decide what ffdrive calls large, what it leaves out and what it treats as important.">
        Sizes, the importance cut-off and important rules apply to the clean-up proposals as soon as you save. Skip
        rules apply from the next scan.
      </Notice>
      {settings.error ? <Failure what="The settings" error={settings.error} className="mt-6" />
        : !settings.data ? <p className="mt-6 text-muted">Loading…</p>
          : <RulesForm saved={settings.data} />}
      <AccessLog />
      <Section title="Who may view each place">
        <p className="mb-4 max-w-3xl text-sm text-muted">
          Search and its map show a file only to the people and groups its place lists, in any letter case. Separate
          names with commas; <code>*</code> means everyone. An empty list hides the place from search.
        </p>
        {access.error ? <Failure what="The places" error={access.error} />
          : !access.data ? <p className="text-muted">Loading…</p>
            : !access.data.length ? <p className="text-muted">No place scanned yet.</p> : (
              <ul className="grid gap-2">
                {access.data.map((place) => (
                  <AccessRow key={`${place.name}\n${place.viewers.join(",")}`} place={place} onSaved={access.reload} />
                ))}
              </ul>
            )}
      </Section>
      <Section title="Scans by themselves">
        <p className="mb-4 max-w-3xl text-sm text-muted">
          While the app is open, it scans a place when its hours have passed since the last scan, or when the drive
          holding it is at least as full as its limit (at most once an hour). Leave a box empty to turn that off.
        </p>
        {scans.error ? <Failure what="The places" error={scans.error} />
          : !scans.data ? <p className="text-muted">Loading…</p>
            : !scans.data.length ? <p className="text-muted">No place scanned yet. Scan one on the Storage page.</p>
              : (
                <ul className="grid gap-3">
                  {scans.data.map((schedule) => (
                    <ScheduleRow
                      key={`${schedule.name}\n${schedule.scan_every_hours}\n${schedule.scan_when_full_percent}`}
                      schedule={schedule} onSaved={scans.reload} />
                  ))}
                </ul>
              )}
      </Section>
    </div>
  );
}

function RulesForm({ saved }: { saved: SettingsReply }) {
  const [sizes, setSizes] = useState(() => Object.fromEntries(KINDS.map(({ kind }) =>
    [kind, String(saved.large_bytes[kind] / MB)])) as Record<LargeKind, string>);
  const [cutoff, setCutoff] = useState(String(saved.leave_alone_from));
  const [skip, setSkip] = useState(saved.skip_rules.join("\n"));
  const [important, setImportant] = useState(saved.important_rules.join("\n"));
  const [last, setLast] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const ids = { cutoff: useId(), skip: useId(), important: useId(), sizes: useId(), formula: useId() };

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    const body: SettingsBody = {
      large_bytes: Object.fromEntries(KINDS.map(({ kind }) => [kind, Math.round(Number(sizes[kind]) * MB)])) as Record<LargeKind, number>,
      leave_alone_from: Number(cutoff), skip_rules: lines(skip), important_rules: lines(important),
    };
    try {
      setLast(await sendJson<SettingsReply>("PUT", "/api/settings", body));
      setSaid({ text: "Settings saved. The clean-up proposals follow them now.", problem: false });
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save}>
      <Section title="Large files">
        <p id={ids.sizes} className="mb-4 max-w-3xl text-sm text-muted">
          A file this size or larger counts as large. Pictures and PDFs are shrunk only when they are large and their
          importance is below the cut-off under Clean-up.
        </p>
        <div className="grid max-w-3xl grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5">
          {KINDS.map(({ kind, label }) => (
            <SizeField key={kind} label={`${label} (MB)`} value={sizes[kind]}
              onChange={(value) => setSizes((now) => ({ ...now, [kind]: value }))} describedBy={ids.sizes} />
          ))}
        </div>
      </Section>
      <Section title="Clean-up">
        <div id={ids.formula} className="mb-4 max-w-3xl text-sm text-muted">
          <p>
            ffdrive works out each file&apos;s importance, from 0 to 1, every time it proposes. Either a recent change
            or recent use keeps a file important:
          </p>
          <p className="my-2 font-mono text-[13px] text-ink">
            importance = 1 − (1 − changed) × (1 − opened)
          </p>
          <p>
            changed = 0.5 to the power of (days since the last change ÷ 180); opened = 1 − 0.5 to the power of (times
            opened in the last 3 weeks ÷ 3). Changed yesterday: 1.00. Untouched for two years but opened 6 times: 0.76.
            Untouched for two years and opened once: 0.25. Openings come from imported access logs, from scans that see
            a newer access time, and from opening the file in ffdrive.
          </p>
        </div>
        <div className="grid max-w-md gap-4">
          <Field id={ids.cutoff} label="Importance below which a file is proposed for a downgrade (0 to 1)">
            <input id={ids.cutoff} className={INPUT} type="number" min={0.01} max={1} step={0.01} required
              value={cutoff} onChange={(e) => setCutoff(e.target.value)} aria-describedby={ids.formula} />
          </Field>
        </div>
      </Section>
      <Section title="Rules">
        <p className="mb-4 max-w-3xl text-sm text-muted">
          One rule a line. A rule is a name, where * stands for any letters: <code>*.tmp</code>,{" "}
          <code>node_modules</code>, <code>*contract*</code>. It matches the file&apos;s name or the name of any folder
          above it, in any letter case. A rule ending in / matches folders only, such as <code>Resumes/</code>.
        </p>
        <div className="grid gap-4 lg:grid-cols-2">
          <Field id={ids.skip} label="Skip: never scanned">
            <textarea id={ids.skip} className={`${INPUT} min-h-32 font-mono text-sm`} value={skip}
              onChange={(e) => setSkip(e.target.value)} spellCheck={false} placeholder={"node_modules\n*.tmp\n~$*"} />
          </Field>
          <Field id={ids.important} label="Important: proposals for them start unticked">
            <textarea id={ids.important} className={`${INPUT} min-h-32 font-mono text-sm`} value={important}
              onChange={(e) => setImportant(e.target.value)} spellCheck={false}
              placeholder={"*contract*\nResumes/"} />
          </Field>
        </div>
      </Section>
      <div className="mt-6 flex flex-wrap items-center gap-3">
        <button type="submit" disabled={busy} className={PRIMARY}>Save settings</button>
        {last.changed_by && last.changed_at && (
          <p className="text-sm text-muted">{`Last saved by ${last.changed_by} on ${when(last.changed_at)}`}</p>
        )}
      </div>
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mt-2 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}
    </form>
  );
}

function AccessLog() {
  const chooser = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const id = useId();

  async function send(event: FormEvent) {
    event.preventDefault();
    const log = chooser.current?.files?.[0];
    if (!log) {
      setSaid({ text: "Choose the access log to import first.", problem: true });
      return;
    }
    const form = new FormData();
    form.append("log", log);
    setBusy(true);
    setSaid(null);
    try {
      const reply = await sendForm<AuditImportReply>("/api/settings/access-log", form);
      const parts = [`${count(reply.lines)} lines: ${count(reply.recorded)} openings recorded, `
        + `${count(reply.repeated)} imported before, ${count(reply.unknown)} not a scanned file.`];
      if (reply.unknown_examples.length) parts.push(`Not scanned: ${reply.unknown_examples.join(", ")}.`);
      setSaid({ text: parts.join(" "), problem: false });
      if (chooser.current) chooser.current.value = "";
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Access logs">
      <p className="mb-4 max-w-3xl text-sm text-muted">
        Import an access log exported from the storage system, as a CSV file whose first line names the columns: path
        and time, and user if you have it. Each line counts as one opening of that file. Times need a time zone, such
        as <code>2026-11-03T09:15:00Z</code>. A log imported twice counts once.
      </p>
      <form onSubmit={send} className="flex max-w-3xl items-end gap-3">
        <Field id={id} label="Access log (CSV)" className="min-w-0 flex-1">
          <input id={id} ref={chooser} type="file" accept=".csv,text/csv" onChange={() => setSaid(null)}
            className={`${INPUT} py-1.5 file:mr-3 file:rounded file:border-0 file:bg-cobalt-soft file:px-3 file:py-1 file:text-sm file:font-medium file:text-cobalt`} />
        </Field>
        <button type="submit" disabled={busy} className={PRIMARY}>Import</button>
      </form>
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mt-2 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}
    </Section>
  );
}

function AccessRow({ place, onSaved }: { place: AccessReply; onSaved: () => void }) {
  const [viewers, setViewers] = useState(place.viewers.join(", "));
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<string | null>(null);
  const id = useId();

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    try {
      await sendJson<AccessReply>("PUT", `/api/settings/access/${encodeURIComponent(place.name)}`,
        { viewers: viewers.split(",").map((name) => name.trim()).filter(Boolean) });
      onSaved();
      announceChange();
    } catch (failure) {
      setSaid(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li>
      <form onSubmit={save} className="flex flex-wrap items-end gap-3">
        <Field id={id} label={`Who may view ${place.name}`} className="min-w-64 flex-1">
          <input id={id} className={INPUT} value={viewers} onChange={(e) => setViewers(e.target.value)}
            placeholder="nobody" autoComplete="off" spellCheck={false} />
        </Field>
        <button type="submit" disabled={busy} className={SECONDARY} aria-label={`Save who may view ${place.name}`}>
          Save
        </button>
      </form>
      {said && <p role="alert" className="mt-1 text-sm text-bad"><Message text={said} /></p>}
    </li>
  );
}

function SizeField({ label, value, onChange, describedBy }: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  describedBy: string;
}) {
  const id = useId();
  return (
    <Field id={id} label={label}>
      <input id={id} className={INPUT} type="number" min={0.001} step="any" required value={value}
        aria-describedby={describedBy} onChange={(e) => onChange(e.target.value)} />
    </Field>
  );
}

function ScheduleRow({ schedule, onSaved }: { schedule: ScheduleReply; onSaved: () => void }) {
  const [hours, setHours] = useState(schedule.scan_every_hours === null ? "" : String(schedule.scan_every_hours));
  const [full, setFull] = useState(schedule.scan_when_full_percent === null ? ""
    : String(schedule.scan_when_full_percent));
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const ids = { hours: useId(), full: useId() };

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    try {
      await sendJson<ScheduleReply>("PUT", `/api/settings/scans/${encodeURIComponent(schedule.name)}`, {
        scan_every_hours: hours.trim() ? Number(hours) : null,
        scan_when_full_percent: full.trim() ? Number(full) : null,
      });
      onSaved();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <form onSubmit={save}>
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h3 className="font-medium">{schedule.name}</h3>
          <p className="text-sm text-muted tabular-nums">
            {schedule.drive_full_percent === null ? "Its folder cannot be found"
              : `Its drive is ${schedule.drive_full_percent.toFixed(0)}% full`}
            {` · last scanned ${schedule.scanned_at ? when(schedule.scanned_at) : "never"}`}
          </p>
        </div>
        <p className="text-sm text-muted break-all">{schedule.root}</p>
        <div className="mt-3 flex flex-wrap items-end gap-3">
          <Field id={ids.hours} label="Scan every … hours" className="w-40">
            <input id={ids.hours} className={INPUT} type="number" min={1} step={1} value={hours} placeholder="off"
              onChange={(e) => setHours(e.target.value)} />
          </Field>
          <Field id={ids.full} label="Scan when the drive is … % full" className="w-56">
            <input id={ids.full} className={INPUT} type="number" min={1} max={99} step={1} value={full}
              placeholder="off" onChange={(e) => setFull(e.target.value)} />
          </Field>
          <button type="submit" disabled={busy} className={SECONDARY} aria-label={`Save the scans of ${schedule.name}`}>
            Save
          </button>
        </div>
        {schedule.last_auto_scan && <p className="mt-2 text-sm">{`Last scan by itself: ${schedule.last_auto_scan}`}</p>}
        {said && <p role="alert" className="mt-2 text-sm text-bad"><Message text={said.text} /></p>}
      </form>
    </li>
  );
}

const lines = (text: string) => text.split("\n").map((line) => line.trim()).filter(Boolean);
const when = (iso: string) => new Date(iso).toLocaleString("en-GB", {
  day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit",
});
