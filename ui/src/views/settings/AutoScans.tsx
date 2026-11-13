import { useId, useState, type FormEvent } from "react";
import { getJson, messageOf, sendJson, type ScheduleReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { useChanges } from "../../lib/changes";
import { PRIMARY } from "../../lib/styles";
import { usePolling } from "../../lib/usePolling";

type Said = { text: string; problem: boolean } | null;

const GB = 1_000_000_000;
const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] tabular-nums";

export function AutoScansSection() {
  const scans = usePolling(
    (signal) => getJson<ScheduleReply[]>("/api/settings/scans", { signal }).then((r) => r.data),
    30_000,
  );
  useChanges(scans.reload);

  return (
    <Section title="Automatic scans">
      <p className="mb-4 max-w-3xl text-sm text-muted">
        ffdrive can scan a place by itself, every few hours or when it fills up, and propose what to clean. It never
        approves anything by itself: you still decide.
      </p>
      {scans.error ? (
        <Failure what="Automatic scans" error={scans.error} />
      ) : !scans.data ? (
        <p className="text-muted">Loading…</p>
      ) : scans.data.length === 0 ? (
        <p className="text-sm text-muted">No place scanned yet. Scan one on the Storage page.</p>
      ) : (
        <div className="grid gap-3">
          {scans.data.map((schedule) => (
            <PlaceScheduleForm
              key={`${schedule.name}\n${schedule.scan_every_hours}\n${schedule.size_limit_bytes}\n${schedule.scan_when_full_percent}`}
              schedule={schedule}
              onSaved={scans.reload}
            />
          ))}
        </div>
      )}
    </Section>
  );
}

function PlaceScheduleForm({ schedule, onSaved }: { schedule: ScheduleReply; onSaved: () => void }) {
  const [hours, setHours] = useState(schedule.scan_every_hours === null ? "" : String(schedule.scan_every_hours));
  const [limitGb, setLimitGb] = useState(
    schedule.size_limit_bytes === null ? "" : String(schedule.size_limit_bytes / GB),
  );
  const [fullPercent, setFullPercent] = useState(
    schedule.scan_when_full_percent === null ? "" : String(schedule.scan_when_full_percent),
  );
  const [current, setCurrent] = useState(schedule);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  const ids = { hours: useId(), limit: useId(), full: useId() };

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    try {
      const updated = await sendJson<ScheduleReply>(
        "PUT",
        `/api/settings/scans/${encodeURIComponent(schedule.name)}`,
        {
          scan_every_hours: hours.trim() ? Number(hours) : null,
          size_limit_bytes: limitGb.trim() ? Math.round(Number(limitGb) * GB) : null,
          scan_when_full_percent: fullPercent.trim() ? Number(fullPercent) : null,
        },
      );
      setCurrent(updated);
      setSaid({ text: `Saved automatic scan for ${schedule.name}.`, problem: false });
      onSaved();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={save}>
      <fieldset className="rounded-md border border-line bg-surface px-4 py-3">
        <legend className="px-1 font-medium">{schedule.name}</legend>
        <div className="mb-3 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 text-sm text-muted">
          <Path path={current.root} />
          <span className="tabular-nums">
            {current.fullness ? `Now at ${current.fullness}.` : "Not measured yet."}
          </span>
        </div>
        <div className="grid max-w-3xl gap-3 sm:grid-cols-3">
          <Field id={ids.hours} label="Scan every (hours)">
            <input
              id={ids.hours}
              type="number"
              min={1}
              step={1}
              value={hours}
              onChange={(e) => setHours(e.target.value)}
              className={INPUT}
            />
          </Field>
          <Field id={ids.limit} label="Storage limit (GB)">
            <input
              id={ids.limit}
              type="number"
              min={0.001}
              step="any"
              value={limitGb}
              onChange={(e) => setLimitGb(e.target.value)}
              className={INPUT}
            />
          </Field>
          <Field id={ids.full} label="Scan when this full (%)">
            <input
              id={ids.full}
              type="number"
              min={1}
              max={99}
              step={1}
              value={fullPercent}
              onChange={(e) => setFullPercent(e.target.value)}
              className={INPUT}
            />
          </Field>
        </div>
        <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-muted">{current.last_auto_scan ?? "No automatic scan yet."}</p>
          <button type="submit" disabled={busy} className={PRIMARY}>Save</button>
        </div>
        {said && (
          <p role={said.problem ? "alert" : "status"} className={`mt-2 text-sm ${said.problem ? "text-bad" : ""}`}>
            {said.problem ? <Message text={said.text} /> : said.text}
          </p>
        )}
      </fieldset>
    </form>
  );
}
