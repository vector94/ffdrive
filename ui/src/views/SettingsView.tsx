import { Lock, Unlock } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import {
  getJson, messageOf, sendJson, type ImportantFileReply, type PlaceAccessReply, type PlaceAccessUpdatedReply,
  type RulesPreviewReply, type RulesReply, type SettingsReply,
} from "../api/client";
import { Failure } from "../components/Failure";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { announceChange, useChanges } from "../lib/changes";
import { count, day, size } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";
import { AccessLogsSection } from "./settings/AccessLogs";
import { AutoScansSection } from "./settings/AutoScans";
import { VideoSettings } from "./settings/VideoSettings";

type Said = { text: string; problem: boolean } | null;

const FIELD = "rounded-md border border-line bg-surface px-3 py-2 text-[15px]";

/** Governance rules, owner-locked important files, place access permissions (UC6, N2.2), and the video engine. */
export function SettingsView() {
  const settings = usePolling(
    (signal) => getJson<SettingsReply>("/api/settings", { signal }).then((r) => r.data),
    15_000,
  );
  const locked = usePolling(
    (signal) => getJson<ImportantFileReply[]>("/api/cleanup/important", { signal }).then((r) => r.data),
    15_000,
  );
  useChanges(() => {
    settings.reload();
    locked.reload();
  });

  const rulesKey = settings.data
    ? JSON.stringify([settings.data.rules, settings.data.places.map((p) => p.name)])
    : "loading";

  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Settings</h1>
      <Notice title="You decide what counts as active or important before clean-up touches anything.">
        Preview any rule change first to see how many files would be proposed or protected across your scanned places,
        lock individual files that must never be touched, and control who can open each place.
      </Notice>

      {settings.error ? (
        <Failure what="The settings" error={settings.error} className="mb-3" />
      ) : !settings.data ? (
        <p className="text-muted">Loading…</p>
      ) : (
        <>
          <RulesSection key={rulesKey} rules={settings.data.rules} places={settings.data.places} />
          <AccessLogsSection />
          <AutoScansSection />
          <ImportantFilesSection locked={locked.data ?? []} error={locked.error} />
          <PlacesAccessSection places={settings.data.places} />
        </>
      )}
      {/* The video engine and its options: written to ffdrive.toml, used from the next recording on */}
      <VideoSettings />
    </div>
  );
}

function RulesSection({ rules, places }: { rules: RulesReply; places: PlaceAccessReply[] }) {
  const ids = useId();
  const scannable = places.filter((p) => p.kind !== "app");
  const [unchangedDays, setUnchangedDays] = useState(String(rules.unchanged_days));
  const [cutoff, setCutoff] = useState(String(rules.leave_alone_from));
  const [globs, setGlobs] = useState(rules.important_globs.join(", "));
  const [protectedPlaces, setProtectedPlaces] = useState<Set<string>>(new Set(rules.protected_places));
  const [autoApproveSubclips, setAutoApproveSubclips] = useState(rules.auto_approve_subclips ?? true);
  const [afterDays, setAfterDays] = useState(String(rules.precise_after_days));
  const [minShare, setMinShare] = useState(String(Math.round(rules.precise_min_share * 100)));
  const [rebuiltGb, setRebuiltGb] = useState(String(rules.rebuilt_max_bytes / 1e9));
  const [preview, setPreview] = useState<RulesPreviewReply | null>(null);
  const [said, setSaid] = useState<Said>(null);
  const [busy, setBusy] = useState(false);

  function payload() {
    return {
      unchanged_days: Number(unchangedDays),
      leave_alone_from: Number(cutoff),
      protected_places: Array.from(protectedPlaces),
      important_globs: globs.split(",").map((g) => g.trim()).filter(Boolean),
      auto_approve_subclips: autoApproveSubclips,
      precise_after_days: Number(afterDays),
      precise_min_share: Number(minShare) / 100,
      rebuilt_max_bytes: Math.round(Number(rebuiltGb) * 1e9),
    };
  }

  function togglePlace(name: string) {
    setProtectedPlaces((prev) => {
      const next = new Set(prev);
      if (next.has(name)) next.delete(name);
      else next.add(name);
      return next;
    });
  }

  async function runPreview() {
    setBusy(true);
    setSaid(null);
    try {
      const reply = await sendJson<RulesPreviewReply>("POST", "/api/settings/rules/preview", payload());
      setPreview(reply);
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    try {
      await sendJson<RulesReply>("PUT", "/api/settings/rules", payload());
      setPreview(null);
      setSaid({ text: "Clean-up rules saved and proposals refreshed.", problem: false });
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Clean-up & importance rules">
      <p className="mb-4 text-sm text-muted">
        {rules.changed_by && rules.changed_at
          ? `Last changed by ${rules.changed_by} on ${day(rules.changed_at)}`
          : "Not changed yet: these are ffdrive's defaults."}
      </p>
      <form onSubmit={save} className="grid max-w-2xl gap-4">
        <div className="flex flex-wrap gap-4">
          <label htmlFor={`${ids}-unchanged`} className="grid gap-1 text-sm">
            Unchanged days before a file counts as stale
            <input
              id={`${ids}-unchanged`}
              type="number"
              min={1}
              max={3650}
              required
              value={unchangedDays}
              onChange={(e) => setUnchangedDays(e.target.value)}
              className={`${FIELD} w-36 tabular-nums`}
            />
          </label>
          <label htmlFor={`${ids}-cutoff`} className="grid gap-1 text-sm">
            Importance score cutoff to leave large files alone (0 to 1)
            <input
              id={`${ids}-cutoff`}
              type="number"
              min={0}
              max={1}
              step="0.05"
              required
              value={cutoff}
              onChange={(e) => setCutoff(e.target.value)}
              className={`${FIELD} w-36 tabular-nums`}
            />
          </label>
        </div>

        <label htmlFor={`${ids}-globs`} className="grid gap-1 text-sm">
          Important file or folder patterns (comma-separated)
          <input
            id={`${ids}-globs`}
            type="text"
            placeholder="*contract*, */legal/*, *board*"
            value={globs}
            onChange={(e) => setGlobs(e.target.value)}
            className={`${FIELD} w-full`}
          />
          <span className="text-xs text-muted">
            Matching files are protected from automatic downgrade proposals unless they are exact duplicates.
          </span>
        </label>

        <label className="inline-flex items-start gap-2.5 text-sm">
          <input
            type="checkbox"
            checked={autoApproveSubclips}
            onChange={(e) => setAutoApproveSubclips(e.target.checked)}
            aria-label="Auto-approve verified video sub-clips"
            className="mt-0.5 size-4 accent-cobalt"
          />
          <span>
            Automatically approve verified video sub-clips once all 4 completeness gates pass (full containment,
            resolution/audio parity, verified parent slide &amp; speech extraction, and reversible bin pointer).
          </span>
        </label>

        <fieldset className="grid gap-2 text-sm" aria-describedby={`${ids}-precise`}>
          <legend className="mb-1 font-medium">Precise compression</legend>
          <p id={`${ids}-precise`} className="text-muted">
            The last resort for old text and slide files whose importance is below the cutoff. What repeats in other
            files of the same place is kept once, and the file is rebuilt whenever someone opens it.
          </p>
          <div className="flex flex-wrap gap-4">
            <label htmlFor={`${ids}-after`} className="grid gap-1">
              Not saved for at least (days)
              <input id={`${ids}-after`} type="number" min={1} step={1} required value={afterDays}
                onChange={(e) => setAfterDays(e.target.value)} className={`${FIELD} w-36 tabular-nums`} />
            </label>
            <label htmlFor={`${ids}-share`} className="grid gap-1">
              At least this much of it repeats (%)
              <input id={`${ids}-share`} type="number" min={1} max={100} step={1} required value={minShare}
                onChange={(e) => setMinShare(e.target.value)} className={`${FIELD} w-36 tabular-nums`} />
            </label>
            <label htmlFor={`${ids}-rebuilt`} className="grid gap-1">
              Copies rebuilt for opening may take (GB)
              <input id={`${ids}-rebuilt`} type="number" min={0.1} step={0.1} required value={rebuiltGb}
                onChange={(e) => setRebuiltGb(e.target.value)} className={`${FIELD} w-36 tabular-nums`} />
            </label>
          </div>
        </fieldset>

        {scannable.length > 0 && (
          <fieldset className="grid gap-2 text-sm">
            <legend className="mb-1 font-medium">Protected places (never proposed for downgrading)</legend>
            <div className="flex flex-wrap gap-4">
              {scannable.map((place) => (
                <label key={place.name} className="inline-flex items-center gap-2">
                  <input
                    type="checkbox"
                    checked={protectedPlaces.has(place.name)}
                    onChange={() => togglePlace(place.name)}
                    aria-label={`Protect ${place.name}`}
                    className="size-4 accent-cobalt"
                  />
                  <span>{place.name}</span>
                </label>
              ))}
            </div>
          </fieldset>
        )}

        {preview && (
          <p role="status" className="rounded-md border border-cobalt/35 bg-paper px-3.5 py-2.5 text-sm tabular-nums">
            {`Preview: would propose ${files(preview.would_propose_files)} (freeing ${size(preview.would_propose_bytes)}) `
              + `and protect ${files(preview.protected_files)} (${size(preview.protected_bytes)}).`}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-3">
          <button type="button" disabled={busy} onClick={() => void runPreview()} className={SECONDARY}>
            Preview impact
          </button>
          <button type="submit" disabled={busy} className={PRIMARY}>
            Save rules
          </button>
          {said && (
            <p role={said.problem ? "alert" : "status"} className={`text-sm ${said.problem ? "text-bad" : ""}`}>
              {said.problem ? <Message text={said.text} /> : said.text}
            </p>
          )}
        </div>
      </form>
    </Section>
  );
}

function ImportantFilesSection({ locked, error }: { locked: ImportantFileReply[]; error: unknown }) {
  const ids = useId();
  const [path, setPath] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);

  async function setImportant(targetPath: string, important: boolean, reasonNote?: string) {
    setBusy(true);
    setSaid(null);
    try {
      const reply = await sendJson<ImportantFileReply>("POST", "/api/cleanup/important", {
        path: targetPath,
        important,
        note: reasonNote || null,
      });
      setSaid({
        text: important
          ? `${base(reply.path)} is locked as important and protected from clean-up.`
          : `${base(reply.path)} is unlocked.`,
        problem: false,
      });
      if (important) {
        setPath("");
        setNote("");
      }
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!path.trim()) return;
    void setImportant(path.trim(), true, note.trim() || undefined);
  }

  return (
    <Section title="Files locked as important">
      {error ? (
        <Failure what="Important files" error={error} />
      ) : (
        <div className="grid gap-4">
          <p className="max-w-2xl text-sm text-muted">
            Any file locked as important is never proposed for deletion or downgrading, and any open proposal on it is
            withdrawn at once.
          </p>
          {!locked.length ? (
            <p className="text-sm text-muted">No files are locked as important right now.</p>
          ) : (
            <ul className="grid max-w-3xl gap-2.5">
              {locked.map((item) => (
                <li key={item.file_id} className="flex items-center justify-between gap-3 rounded-md border border-line bg-surface px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <h3 className="flex items-center gap-1.5 font-medium break-all" title={item.path}>
                      <Lock aria-hidden="true" className="size-4 shrink-0 text-cobalt" />
                      {base(item.path)}
                    </h3>
                    <p className="text-sm text-muted">
                      {`${item.place_name} · ${size(item.size_bytes)}${item.important_note ? ` · ${item.important_note}` : ""}`}
                    </p>
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    aria-label={`Unlock ${base(item.path)}`}
                    onClick={() => void setImportant(item.path, false)}
                    className={SECONDARY}
                  >
                    <Unlock aria-hidden="true" className="size-4" />
                    Unlock
                  </button>
                </li>
              ))}
            </ul>
          )}

          <form onSubmit={submit} className="mt-1 grid max-w-2xl gap-3 rounded-md border border-line bg-paper px-4 py-3">
            <h3 className="text-sm font-semibold">Lock a scanned file</h3>
            <div className="grid gap-3 sm:grid-cols-2">
              <label htmlFor={`${ids}-path`} className="grid gap-1 text-sm">
                File path in a scanned place
                <input
                  id={`${ids}-path`}
                  type="text"
                  required
                  placeholder="/shares/team/Board Deck.pptx"
                  value={path}
                  onChange={(e) => setPath(e.target.value)}
                  className={FIELD}
                />
              </label>
              <label htmlFor={`${ids}-note`} className="grid gap-1 text-sm">
                Reason (optional)
                <input
                  id={`${ids}-note`}
                  type="text"
                  placeholder="Signed customer deliverable"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  className={FIELD}
                />
              </label>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <button type="submit" disabled={busy || !path.trim()} className={SECONDARY}>
                <Lock aria-hidden="true" className="size-4" />
                Lock file
              </button>
              {said && (
                <p role={said.problem ? "alert" : "status"} className={`text-sm ${said.problem ? "text-bad" : ""}`}>
                  {said.problem ? <Message text={said.text} /> : said.text}
                </p>
              )}
            </div>
          </form>
        </div>
      )}
    </Section>
  );
}

function PlacesAccessSection({ places }: { places: PlaceAccessReply[] }) {
  return (
    <Section title="Who can open each place">
      <p className="mb-4 max-w-2xl text-sm text-muted">
        Search, answers, clean exports and the Library only show files from places the viewer is allowed to open. Use{" "}
        <code>*</code> for everyone, or a comma-separated list of people and groups (for example:{" "}
        <code>anna, team:ran</code>).
      </p>
      {!places.length ? (
        <p className="text-sm text-muted">No places have been added yet.</p>
      ) : (
        <ul className="grid max-w-3xl gap-3">
          {places.map((place) => (
            <PlaceAccessRow key={`${place.name}:${place.principals.join(",")}`} place={place} />
          ))}
        </ul>
      )}
    </Section>
  );
}

function PlaceAccessRow({ place }: { place: PlaceAccessReply }) {
  const [value, setValue] = useState(place.principals.join(", "));
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setSaid(null);
    try {
      const principals = value.split(",").map((p) => p.trim()).filter(Boolean);
      const reply = await sendJson<PlaceAccessUpdatedReply>("PUT", "/api/settings/places-access", {
        name: place.name,
        principals,
      });
      setSaid({
        text: `Access saved for ${reply.name} (${count(reply.affected_contents)} indexed ${reply.affected_contents === 1 ? "item" : "items"} updated).`,
        problem: false,
      });
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <form onSubmit={save} className="grid gap-2 sm:flex sm:flex-wrap sm:items-center sm:justify-between">
        <div className="min-w-44">
          <h3 className="font-medium">{place.name}</h3>
          <p className="text-xs text-muted">{place.kind.replace("_", " ")}</p>
        </div>
        <div className="flex flex-1 flex-wrap items-center gap-2 sm:max-w-lg">
          <input
            type="text"
            aria-label={`Access for ${place.name}`}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="* or anna, team:ran"
            className={`${FIELD} min-w-48 flex-1 text-sm`}
          />
          <button type="submit" disabled={busy} aria-label={`Save access for ${place.name}`} className={SECONDARY}>
            Save access
          </button>
        </div>
        {said && (
          <p role={said.problem ? "alert" : "status"} className={`w-full text-sm ${said.problem ? "text-bad" : ""}`}>
            {said.problem ? <Message text={said.text} /> : said.text}
          </p>
        )}
      </form>
    </li>
  );
}

const base = (path: string) => path.split(/[\\/]/).pop() || path;
const files = (n: number) => `${count(n)} ${n === 1 ? "file" : "files"}`;
