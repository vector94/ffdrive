import { ChevronDown, ChevronRight } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import {
  getJson, messageOf, sendJson, type BinDays, type BinEntryReply, type BinReply, type ChoiceReply,
  type CleanupStatsReply, type CompressedReply, type DuplicateProposalsReply, type ImportantFileReply,
  type LeaverProposeReply,
  type LeaverReportReply, type LeaverTargetsReply, type MarkReply, type OwnerNoticeReply, type ProposalsReply,
  type RefreshReply,
} from "../api/client";
import { Failure } from "../components/Failure";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { barWidths } from "../lib/bars";
import { announceChange, useChanges } from "../lib/changes";
import { count, day, percent, size } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";

type Said = { text: string; problem: boolean } | null;

/** Clean-up: ffdrive's proposals by kind (duplicates, video sub-clips, downgrades by size, repeated chapters and empty
 * files), each group a tab that opens to its files. A tick means clean up, and every proposal starts ticked; in a
 * group of duplicates every copy is shown, all ticked but the one ffdrive proposes to keep. The admin adjusts the
 * ticks, then approves. ffdrive carries out what is approved when its day comes. */
export function CleanupView() {
  const marks = usePolling((signal) => getJson<MarkReply[]>("/api/cleanup/marks", { signal }).then((r) => r.data), 10_000);
  const groups = usePolling((signal) => getJson<ProposalsReply>("/api/cleanup/proposals", { signal }).then((r) => r.data),
    10_000);
  const stats = usePolling((signal) => getJson<CleanupStatsReply>("/api/cleanup/stats", { signal }).then((r) => r.data), 10_000);
  const bin = usePolling((signal) => getJson<BinReply>("/api/cleanup/bin", { signal }).then((r) => r.data), 10_000);
  const notices = usePolling(
    (signal) => getJson<OwnerNoticeReply[]>("/api/cleanup/notices", { signal }).then((r) => r.data), 15_000,
  );
  const leaverTargets = usePolling(
    (signal) => getJson<LeaverTargetsReply>("/api/cleanup/leaver/targets", { signal }).then((r) => r.data), 15_000,
  );
  const compressed = usePolling((signal) => getJson<CompressedReply[]>("/api/cleanup/compressed", { signal })
    .then((r) => r.data), 30_000);
  const [unticked, setUnticked] = useState<Set<number>>(new Set());
  const [copyFlips, setCopyFlips] = useState<Set<number>>(new Set()); // copies of duplicates ticked or unticked
  const [askAgainDays, setAskAgainDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  useChanges(() => {
    marks.reload();
    groups.reload();
    stats.reload();
    bin.reload();
    notices.reload();
    leaverTargets.reload();
    compressed.reload();
  });
  const keeps = bin.data?.days ?? { copies: 30, replaced: 90 };

  const all = marks.data ?? [];
  const duplicates = groups.data?.duplicates ?? [];
  const subclips = groups.data?.subclips ?? [];
  const downgrades = groups.data?.downgrades ?? [];
  const empty = groups.data?.empty ?? [];
  const repeated = groups.data?.repeated ?? [];
  const proposed = [...duplicates.flatMap((group) => group.copies), ...subclips, ...downgrades, ...empty, ...repeated];
  const others = [...subclips, ...downgrades, ...empty, ...repeated];
  const copyRows = duplicates.map((group) => rowsOf(group, copyFlips));
  const deletedCopies = copyRows.flat().filter((row) => row.clean);
  const waiting = all.filter((mark) => mark.status === "approved");
  const finished = all.filter((mark) => mark.status !== "proposed" && mark.status !== "approved");
  const done = all.filter((mark) => mark.status === "done");
  const selectedOthers = others.filter((mark) => !unticked.has(mark.id));
  const selected: Freeing[] = [...selectedOthers, ...deletedCopies];
  const choices: Freeing[] = [...others, ...copyRows.flat()];
  const decisions = copyRows.flat().map((row) => ({ file_id: row.fileId, keep: !row.clean }));

  async function act(call: () => Promise<string>) {
    setBusy(true);
    setSaid(null);
    try {
      setSaid({ text: await call(), problem: false });
      setUnticked(new Set());
      setCopyFlips(new Set());
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  const propose = () => act(async () => {
    const reply = await sendJson<RefreshReply>("POST", "/api/cleanup/propose");
    return `${count(reply.added)} new, ${count(reply.updated)} still standing, ${count(reply.withdrawn)} withdrawn.`;
  });
  const send = (path: string, ids: number[], word: string, extra: Record<string, unknown> = {}) => act(async () => {
    const reply = await sendJson<MarkReply[]>("POST", path, { ids, ...extra });
    return `${count(reply.length)} ${reply.length === 1 ? "mark" : "marks"} ${word}.`;
  });
  const approveAndRun = (ids: number[]) => act(async () => {
    // with the choices on the groups of duplicates, carried out at once
    const reply = await sendJson<MarkReply[]>("POST", "/api/cleanup/approve-and-run", { ids, copies: decisions });
    const carried = reply.filter((m) => m.status === "done").length;
    const failed = reply.filter((m) => m.status === "failed").length;
    return `${count(carried)} carried out right away${failed ? `, ${count(failed)} could not be` : ""}.`;
  });
  const carryOutNow = (id: number) => act(async () => {
    await sendJson<MarkReply[]>("POST", "/api/cleanup/expedite", { ids: [id] });
    const reply = await sendJson<MarkReply[]>("POST", "/api/cleanup/run");
    const carried = reply.filter((m) => m.status === "done").length;
    const failed = reply.filter((m) => m.status === "failed").length;
    return `${count(carried)} carried out${failed ? `, ${count(failed)} could not be` : ""}.`;
  });
  const markImportant = (mark: MarkReply) => act(async () => {
    await sendJson<ImportantFileReply>("POST", "/api/cleanup/important", { path: mark.path, important: true });
    return `${name(mark)} is locked as important and withdrawn from clean-up.`;
  });
  const keepOriginal = (markId: number) => act(async () => {
    await sendJson<MarkReply[]>("POST", "/api/cleanup/keep", { ids: [markId] });
    return "1 original kept; its clean-up mark was withdrawn.";
  });
  const run = () => act(async () => {
    const reply = await sendJson<MarkReply[]>("POST", "/api/cleanup/run");
    return reply.length ? `${count(reply.filter((m) => m.status === "done").length)} carried out, `
      + `${count(reply.filter((m) => m.status === "failed").length)} could not be.` : "Nothing is due yet.";
  });
  const toggle = (id: number) => setUnticked((now) => {
    const next = new Set(now);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    return next;
  });
  const toggleCopy = (fileId: number) => setCopyFlips((now) => {
    const next = new Set(now);
    if (next.has(fileId)) next.delete(fileId);
    else next.add(fileId);
    return next;
  });

  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Clean-up</h1>
      <Notice title="Nothing is deleted or changed until you approve it and its day comes.">
        A deletion waits 7 days, and a downgrade or a compression 30, so it can still be cancelled. Once carried out, a
        file waits in the bin, where it can be restored: {`copies and empty files for ${keeps.copies} days, originals `
          + `replaced by a smaller version for ${keeps.replaced}.`} ffdrive never proposes deleting the only copy of
        anything; only you can choose to delete every copy of a duplicated file.
      </Notice>
      {marks.error ? (
        <Failure what="The clean-up marks" error={marks.error} className="mb-3" />
      ) : groups.error ? (
        <Failure what="The clean-up proposals" error={groups.error} className="mb-3" />
      ) : stats.error ? (
        <Failure what="The clean-up statistics" error={stats.error} className="mb-3" />
      ) : null}
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mb-3 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}

      <StatsPanel stats={stats.data}
        loaded={Boolean(marks.data || groups.data || stats.data || marks.error || groups.error || stats.error)}
        proposed={choices} selected={selected} waiting={waiting} done={done} />

      <Section title="Proposals" aside={
        <button type="button" onClick={propose} disabled={busy} className={SECONDARY}>Find proposals</button>}>
        {!proposed.length ? (
          <p className="text-muted">No proposals. Scan your places, then find proposals.</p>
        ) : (
          <>
            <Group title="Duplicates" note="Open a group to see every copy; a ticked copy is cleaned up (deleted). ffdrive ticks every copy but the one it proposes to keep; untick more to keep several, or tick them all to delete every copy. Nothing changes until you approve. The largest groups first; for the same size, the most copies first.">
              {!duplicates.length ? <p className="text-muted">No duplicates.</p> : (
                <ul className="grid gap-3">
                  {duplicates.map((group, n) => (
                    <DuplicateGroup key={group.keep_path} group={group} rows={copyRows[n]} toggle={toggleCopy}
                      onMarkImportant={markImportant} />
                  ))}
                </ul>
              )}
            </Group>
            {subclips.length > 0 && (
              <Group title="Video sub-clips" note="Shorter cuts contained in a verified longer recording; a timestamped pointer takes their place.">
                <ul className="grid gap-3">
                  <Fold title="Contained in a longer recording" summary={foldSummary(subclips, unticked)}>
                    <ul className="grid gap-3">
                      {subclips.map((mark) => (
                        <Mark key={mark.id} mark={mark} heading="h5" onMarkImportant={markImportant}>
                          <Tick mark={mark} unticked={unticked} toggle={toggle} />
                        </Mark>
                      ))}
                    </ul>
                  </Fold>
                </ul>
              </Group>
            )}
            <Group title="Downgrades" note="Grouped by size, the largest first; open a group to see its files.">
              {!downgrades.length ? <p className="text-muted">No downgrades.</p> : (
                <ul className="grid gap-3">
                  {bandsOf(downgrades).map(([band, held]) => (
                    <Fold key={band} title={band} summary={foldSummary(held, unticked)}>
                      <ul className="grid gap-3">
                        {held.map((mark) => (
                          <Mark key={mark.id} mark={mark} heading="h5" changeable onMarkImportant={markImportant}>
                            <Tick mark={mark} unticked={unticked} toggle={toggle} />
                          </Mark>
                        ))}
                      </ul>
                    </Fold>
                  ))}
                </ul>
              )}
            </Group>
            {repeated.length > 0 && (
              <Group title="Repeated chapters" note="Old files whose chapters, slides or pages repeat in other files of their place, the largest saving first. What repeats is kept once in the place's store, and each file becomes a small flag file that ffdrive rebuilds the whole file from whenever someone opens it. The space freed depends on which files of a group are approved.">
                <ul className="grid gap-3">
                  <Fold title="Old files with repeated chapters" summary={foldSummary(repeated, unticked)}>
                    <ul className="grid gap-3">
                      {repeated.map((mark) => (
                        <Mark key={mark.id} mark={mark} heading="h5" onMarkImportant={markImportant}>
                          <Tick mark={mark} unticked={unticked} toggle={toggle} />
                        </Mark>
                      ))}
                    </ul>
                  </Fold>
                </ul>
              </Group>
            )}
            {empty.length > 0 && (
              <Group title="Empty files" note="Nothing is in them, so deleting them frees no space.">
                <ul className="grid gap-3">
                  <Fold title="Empty files, 0 B each" summary={foldSummary(empty, unticked)}>
                    <ul className="grid gap-3">
                      {empty.map((mark) => (
                        <Mark key={mark.id} mark={mark} heading="h5" onMarkImportant={markImportant}>
                          <Tick mark={mark} unticked={unticked} toggle={toggle} />
                        </Mark>
                      ))}
                    </ul>
                  </Fold>
                </ul>
              </Group>
            )}
            <div className="mt-6 flex flex-wrap items-center gap-3">
              <button type="button" disabled={busy || (!selectedOthers.length && !duplicates.length)}
                className={PRIMARY} onClick={() => send("/api/cleanup/approve", selectedOthers.map((m) => m.id),
                  "approved", { copies: decisions })}>
                Approve
              </button>
              <button type="button" disabled={busy || (!selectedOthers.length && !deletedCopies.length)}
                className={SECONDARY} onClick={() => approveAndRun(selectedOthers.map((m) => m.id))}>
                Approve &amp; carry out now
              </button>
              <label htmlFor="ask-again" className="text-sm text-muted">When declined, ask again</label>
              <select
                id="ask-again"
                disabled={busy || !selectedOthers.length}
                value={askAgainDays}
                onChange={(e) => setAskAgainDays(e.target.value)}
                className="rounded-md border border-line bg-surface px-3 py-2 text-sm"
              >
                <option value="">Never</option>
                <option value="7">In a week</option>
                <option value="30">In a month</option>
                <option value="90">In 3 months</option>
                <option value="365">In a year</option>
              </select>
              <button type="button" disabled={busy || !selectedOthers.length} className={SECONDARY}
                onClick={() => send(
                  "/api/cleanup/decline",
                  selectedOthers.map((m) => m.id),
                  "declined",
                  askAgainDays ? { ask_again_days: Number(askAgainDays) } : {},
                )}>
                Decline selected
              </button>
              <p className="text-sm text-muted tabular-nums">
                {`${count(selected.length)} of ${count(choices.length)} files to clean up, freeing ${freed(selected)}`}
              </p>
            </div>
          </>
        )}
      </Section>

      {notices.data && notices.data.length > 0 && (
        <OwnerNoticesSection notices={notices.data} busy={busy} onKeepOriginal={keepOriginal} />
      )}

      {leaverTargets.data && (leaverTargets.data.owners.length > 0 || leaverTargets.data.places.length > 0) && (
        <LeaverSection targets={leaverTargets.data} />
      )}

      <Section title="Waiting for their day" aside={
        <button type="button" onClick={run} disabled={busy} className={SECONDARY}>Carry out what is due</button>}>
        {!waiting.length ? <p className="text-muted">Nothing approved is waiting.</p> : (
          <ul className="grid gap-3">
            {waiting.map((mark) => (
              <Mark key={mark.id} mark={mark}>
                <div className="flex flex-wrap gap-2">
                  <button type="button" disabled={busy} className={SECONDARY} aria-label={`Carry out ${name(mark)} now`}
                    onClick={() => carryOutNow(mark.id)}>Carry out now</button>
                  <button type="button" disabled={busy} className={SECONDARY} aria-label={`Cancel ${name(mark)}`}
                    onClick={() => send("/api/cleanup/cancel", [mark.id], "cancelled")}>Cancel</button>
                </div>
              </Mark>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Finished">
        {!finished.length ? <p className="text-muted">Nothing finished yet.</p> : (
          <ul className="grid gap-3">
            {finished.map((mark) => <Mark key={mark.id} mark={mark} />)}
          </ul>
        )}
      </Section>

      <BinSection bin={bin.data} error={bin.error} busy={busy}
        restore={(entry) => send("/api/cleanup/restore", [entry.mark_id], "restored")} />

      {(compressed.data?.length ?? 0) > 0 && (
        <Section title="Compressed files">
          <p className="mb-3 text-sm text-muted">
            Opening one in ffdrive, or downloading it, rebuilds it. Put it back to have the whole file in its place
            again for good.
          </p>
          <ul className="grid gap-3">
            {compressed.data!.map((file) => (
              <li key={file.file_id} className="rounded-md border border-line bg-surface px-4 py-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0">
                    <p className="font-medium break-all">{base(file.path)}</p>
                    <p className="text-sm text-muted break-all">
                      {`${file.place_name} · ${size(file.size_bytes)} → ${file.flag_name}, ${size(file.flag_bytes)}`}
                    </p>
                    {file.rebuild_problem && (
                      <p role="alert" className="mt-1 text-sm text-bad">{`It cannot be rebuilt: ${file.rebuild_problem}.`}</p>
                    )}
                  </div>
                  <button type="button" disabled={busy} className={SECONDARY} aria-label={`Put ${base(file.path)} back`}
                    onClick={() => act(async () => {
                      await sendJson("POST", `/api/cleanup/compressed/${file.file_id}/put-back`);
                      return `${base(file.path)} is back in its place.`;
                    })}>Put it back</button>
                </div>
              </li>
            ))}
          </ul>
        </Section>
      )}
    </div>
  );
}

/** The bin: what clean-up took out of storage, the space it holds until its files are purged, and until when each
 * one can be put back (8.6); and how long it keeps files, which the admin can change. */
function BinSection({ bin, error, busy, restore }: {
  bin: BinReply | undefined;
  error: unknown;
  busy: boolean;
  restore: (entry: BinEntryReply) => void;
}) {
  return (
    <Section title="Bin">
      {error ? <Failure what="The bin" error={error} /> : !bin ? <p className="text-muted">Loading…</p> : (
        <>
          <p className="mb-3">
            {bin.files.length ? `The bin holds ${size(bin.held_bytes)} in ${files(bin.files.length)}.` : "The bin is empty."}
          </p>
          {bin.files.length > 0 && (
            <ul className="grid gap-3">
              {bin.files.map((entry) => (
                <li key={entry.mark_id} className="flex gap-3 rounded-md border border-line bg-surface px-4 py-3">
                  <div className="min-w-0 flex-1">
                    <h3 className="font-medium break-all" title={entry.path}>{base(entry.path)}</h3>
                    <p className="text-sm text-muted">
                      {`${entry.place_name} · ${size(entry.size_bytes)} · can be restored until ${day(entry.keep_until)}`}
                    </p>
                    <p className="text-sm">{entry.kind === "replaced" ? "Replaced by its smaller version."
                      : entry.pointer_path ? "A copy: a pointer to the copy kept is in its place." : "An empty file."}</p>
                  </div>
                  <div className="shrink-0">
                    <button type="button" disabled={busy} className={SECONDARY} aria-label={`Restore ${base(entry.path)}`}
                      onClick={() => restore(entry)}>Restore</button>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <DaysForm days={bin.days} />
        </>
      )}
    </Section>
  );
}

/** How long the bin keeps copies and empty files, and originals replaced by a smaller version. */
function DaysForm({ days }: { days: BinDays }) {
  const ids = useId();
  const [copies, setCopies] = useState(String(days.copies));
  const [replaced, setReplaced] = useState(String(days.replaced));
  const [said, setSaid] = useState<Said>(null);
  const [saving, setSaving] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    setSaving(true);
    setSaid(null);
    try {
      const reply = await sendJson<BinDays>("PUT", "/api/cleanup/bin/days",
        { copies: Number(copies), replaced: Number(replaced) });
      setSaid({ text: `The bin now keeps copies and empty files ${reply.copies} days, and replaced originals `
        + `${reply.replaced}.`, problem: false });
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setSaving(false);
    }
  }

  return (
    <form onSubmit={save} className="mt-5 grid max-w-lg gap-3">
      <h3 className="font-semibold">How long the bin keeps files</h3>
      <div className="flex flex-wrap gap-4">
        <label htmlFor={`${ids}-copies`} className="grid gap-1 text-sm">
          Copies and empty files, days
          <input id={`${ids}-copies`} type="number" min={1} max={3650} required value={copies}
            onChange={(event) => setCopies(event.target.value)} className={DAYS} />
        </label>
        <label htmlFor={`${ids}-replaced`} className="grid gap-1 text-sm">
          Replaced originals, days
          <input id={`${ids}-replaced`} type="number" min={1} max={3650} required value={replaced}
            onChange={(event) => setReplaced(event.target.value)} className={DAYS} />
        </label>
      </div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" disabled={saving} className={SECONDARY}>Save days</button>
        {said && (
          <p role={said.problem ? "alert" : "status"} className={`text-sm ${said.problem ? "text-bad" : ""}`}>
            {said.problem ? <Message text={said.text} /> : said.text}
          </p>
        )}
      </div>
    </form>
  );
}

/** Clean-up statistics: the space the selected proposals and the approved marks waiting for their day would free,
 * across how many files; and the results of what is already carried out. */
function StatsPanel({ stats, loaded, proposed, selected, waiting, done }: {
  stats: CleanupStatsReply | undefined;
  loaded: boolean;
  proposed: Freeing[];
  selected: Freeing[];
  waiting: MarkReply[];
  done: MarkReply[];
}) {
  const pending: Freeing[] = [...selected, ...waiting];
  const pendingBytes = bytesOf(pending);
  const estimated = pending.some((mark) => mark.freed_estimated) && pendingBytes > 0;
  const before = stats?.before_bytes ?? 0;
  const after = Math.max(0, before - pendingBytes);
  const share = before > 0 ? Math.min(1, pendingBytes / before) : 0;
  const [beforeWidth, afterWidth] = barWidths(before, after);

  return (
    <Section title="Estimated storage freed">
      {!loaded ? (
        <p className="text-muted">Loading…</p>
      ) : stats && stats.scanned_files === 0 && !pending.length && !done.length ? (
        <p className="text-muted">Scan a place to see how much space clean-up would free.</p>
      ) : (
        <div className="grid gap-4">
          <div className="grid max-w-2xl gap-2">
            {before > 0 && (
              <>
                <Bar label="Before" text={size(before)} width={beforeWidth} tone="bg-muted/45" />
                <Bar label="After clean-up" text={`${estimated ? "about " : ""}${size(after)}`} width={afterWidth}
                  tone="bg-cobalt" />
              </>
            )}
            <p className={`${before > 0 ? "mt-1 " : ""}text-lg font-semibold tabular-nums`}>
              {pending.length
                ? `${capital(freed(pending))} across ${files(pending.length)}${before > 0
                  ? `, ${percent(share)} of scanned storage` : ""}`
                : "0.0 B across 0 files — nothing selected or waiting for clean-up"}
            </p>
          </div>
          <dl className="grid max-w-lg grid-cols-[minmax(0,1fr)_auto] gap-x-6 gap-y-1 text-sm">
            <dt>Selected proposals</dt>
            <dd className="text-right tabular-nums">
              {`${proposed.length ? `${count(selected.length)} of ${files(proposed.length)}` : "0 files"} · ${freed(selected)}`}
            </dd>
            <dt>Approved, waiting for their day</dt>
            <dd className="text-right tabular-nums">{`${files(waiting.length)} · ${freed(waiting)}`}</dd>
            <dt>Already carried out</dt>
            <dd className="text-right tabular-nums">{`${files(done.length)} · ${freed(done)}`}</dd>
          </dl>
        </div>
      )}
    </Section>
  );
}

function Bar({ label, text, width, tone }: { label: string; text: string; width: number; tone: string }) {
  return (
    <div className="grid grid-cols-[6.5rem_minmax(0,1fr)_auto] items-center gap-3 text-sm">
      <span className="text-muted">{label}</span>
      <span aria-hidden="true" className="h-3 rounded-full bg-line/60">
        <span className={`block h-3 rounded-full ${tone}`} style={{ width: `${width}%` }} />
      </span>
      <span className="min-w-[7.5rem] text-right tabular-nums">{text}</span>
    </div>
  );
}

const STATES: Record<MarkReply["status"], string> = {
  proposed: "Proposed", approved: "Approved", done: "Done", failed: "Could not be done", cancelled: "Cancelled",
  declined: "Declined", withdrawn: "Withdrawn", restored: "Restored",
};
const DAYS = "w-28 rounded-md border border-line bg-surface px-3 py-2 text-[15px] tabular-nums";

/** One group of the proposals, with a line that says how the group is ordered. */
function Group({ title, note, children }: { title: string; note: string; children: React.ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="mt-6 first:mt-0">
      <h3 id={id} className="font-semibold">{title}</h3>
      <p className="mb-3 text-sm text-muted">{note}</p>
      {children}
    </section>
  );
}

/** What a selection frees: a proposal, or a copy in a group of duplicates. */
type Freeing = Pick<MarkReply, "freed_bytes" | "freed_estimated">;

/** One copy in a group of duplicates, with its tick: ticked means cleaned up, that is deleted. */
interface CopyRow extends Freeing {
  fileId: number;
  mark: MarkReply | null; // null for the copy ffdrive keeps by default, which has no proposal
  clean: boolean;
}

/** Every copy of a group, the one ffdrive proposes to keep first. Every copy starts ticked for clean-up but that one;
 * `flips` holds the file ids whose tick the admin changed. */
function rowsOf(group: DuplicateProposalsReply, flips: Set<number>): CopyRow[] {
  const kept: CopyRow[] = group.keep_file_id == null ? [] : [{ fileId: group.keep_file_id, mark: null,
    freed_bytes: group.keep_bytes, freed_estimated: false, clean: flips.has(group.keep_file_id) }];
  return [...kept, ...group.copies.filter((mark) => mark.file_id != null).map((mark) => ({
    fileId: mark.file_id!, mark, freed_bytes: mark.freed_bytes, freed_estimated: mark.freed_estimated,
    clean: !flips.has(mark.file_id!) }))];
}

/** A whole group of identical files, as a cleaner shows it: every copy with a tick, ticked to be cleaned up. ffdrive
 * leaves its copy to keep unticked; the admin may untick more, or tick them all. Nothing is saved until the page is
 * approved. */
function DuplicateGroup({ group, rows, toggle, onMarkImportant }: {
  group: DuplicateProposalsReply;
  rows: CopyRow[];
  toggle: (fileId: number) => void;
  onMarkImportant?: (mark: MarkReply) => void;
}) {
  const kept = group.keep_path.split(/[\\/]/).pop() || group.keep_path;
  const cleaning = rows.filter((row) => row.clean);
  const frees = cleaning.reduce((sum, row) => sum + row.freed_bytes, 0);
  const tick = (row: CopyRow, label: string) => (
    <input type="checkbox" checked={row.clean} onChange={() => toggle(row.fileId)} aria-label={`Select ${label}`}
      className="mt-1 size-4 accent-cobalt" />
  );
  const keptRow = rows.find((row) => row.mark === null);
  return (
    <Fold title={`${kept}: ${count(group.files)} identical files`}
      summary={`${size(group.size_bytes)} each · cleaning up ${count(cleaning.length)} of ${count(rows.length)}, `
        + `freeing ${size(frees)}`}
      warning={rows.length > 0 && cleaning.length === rows.length
        ? "Every copy is ticked: every copy of this file is deleted when you approve, and nothing of it is kept."
        : undefined}>
      <ul className="grid gap-2">
        {keptRow && (
          <li className="flex gap-3 rounded-md border border-line bg-surface px-4 py-3">
            {tick(keptRow, kept)}
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline gap-2">
                <h5 className="font-medium break-all" title={group.keep_path}>{kept}</h5>
                <span className="rounded bg-cobalt-soft px-2 py-0.5 text-xs font-medium text-cobalt">Kept by default</span>
              </div>
              <p className="text-sm text-muted break-all">
                {`${group.keep_place ?? "No longer in a scanned place"} · ${group.keep_path} · ${size(group.keep_bytes)}`}
              </p>
              <p className="mt-1 text-sm">{keptRow.clean ? "Deleted when you approve." : "Kept."}</p>
            </div>
          </li>
        )}
        {rows.filter((row) => row.mark !== null).map((row) => (
          <Mark key={row.mark!.id} mark={row.mark!} heading="h5" changeable onMarkImportant={onMarkImportant}
            headline={row.clean ? `Deleted when you approve, frees ${size(row.freed_bytes)}` : "Kept"}>
            {tick(row, name(row.mark!))}
          </Mark>
        ))}
      </ul>
    </Fold>
  );
}

/** A group of proposals as one tab: its name and a line saying what it holds, closed until the admin opens it to see
 * its files. Ticks inside stay as they are while it is closed. */
function Fold({ title, summary, warning, children }: {
  title: string;
  summary: string;
  warning?: string; // shown even while it is closed
  children: React.ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const Chevron = open ? ChevronDown : ChevronRight;
  return (
    <li className="rounded-md border border-line bg-surface">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 px-4 py-3">
        <h4 className="min-w-0 font-medium break-all">
          <button type="button" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}
            className="flex items-baseline gap-2 text-left hover:text-cobalt">
            <Chevron aria-hidden="true" className="size-4 shrink-0 self-center" />
            {title}
          </button>
        </h4>
        <p className="text-sm text-muted tabular-nums">{summary}</p>
      </div>
      {warning && <p className="-mt-1 px-4 pb-3 text-sm font-medium text-bad">{warning}</p>}
      {open && <div id={id} className="border-t border-line px-4 py-3">{children}</div>}
    </li>
  );
}

const BANDS: [number, string][] = [
  [1e9, "Larger than 1 GB"], [1e8, "100 MB to 1 GB"], [1e7, "10 MB to 100 MB"], [0, "Smaller than 10 MB"]];

/** Proposals by the size of their files, the largest band first; bands with no file are left out. */
function bandsOf(marks: MarkReply[]): [string, MarkReply[]][] {
  return BANDS.map(([least, band], n): [string, MarkReply[]] => [band, marks.filter((mark) => mark.size_bytes >= least
    && (n === 0 || mark.size_bytes < BANDS[n - 1][0]))]).filter(([, held]) => held.length > 0);
}

/** A tab's line: how many files it holds, and how many of them are ticked and what they free. */
function foldSummary(marks: MarkReply[], unticked: Set<number>): string {
  const chosen = marks.filter((mark) => !unticked.has(mark.id));
  return `${files(marks.length)} · ${count(chosen.length)} selected, freeing ${freed(chosen)}`;
}

/** A proposal's checkbox, ticked by default. */
function Tick({ mark, unticked, toggle }: { mark: MarkReply; unticked: Set<number>; toggle: (id: number) => void }) {
  return (
    <input type="checkbox" checked={!unticked.has(mark.id)} onChange={() => toggle(mark.id)}
      aria-label={`Select ${name(mark)}`} className="mt-1 size-4 accent-cobalt" />
  );
}

/** A mark: the file, what is to be done, why, the effects, the space it frees, and its day or its outcome. */
function Mark({ mark, heading: Heading = "h3", changeable = false, onMarkImportant, headline, children }: {
  mark: MarkReply;
  heading?: "h3" | "h4" | "h5";
  changeable?: boolean; // while the mark is still proposed, the admin can change it to something else
  onMarkImportant?: (mark: MarkReply) => void;
  headline?: string; // what happens to it, when its tick decides that, as for a copy in a group of duplicates
  children?: React.ReactNode;
}) {
  const [changing, setChanging] = useState(false);
  return (
    <li className="flex gap-3 rounded-md border border-line bg-surface px-4 py-3">
      {children && mark.status === "proposed" && children}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <Heading className="font-medium break-all" title={mark.path}>{name(mark)}</Heading>
          <p className="text-sm text-muted tabular-nums">
            {headline ?? `${capital(mark.what)}, frees ${mark.freed_estimated ? "about " : ""}${size(mark.freed_bytes)}`}
          </p>
        </div>
        <p className="text-sm text-muted">{`${mark.place_name} · ${size(mark.size_bytes)} · ${
          mark.status === "approved" && mark.due_at
            ? `on ${day(mark.due_at)}`
            : mark.status === "declined" && mark.ask_again_at
              ? `Declined, asks again on ${day(mark.ask_again_at)}`
              : STATES[mark.status]
        }${mark.changed_by ? ` · changed by ${mark.changed_by}` : ""}`}</p>
        <p className="mt-1 text-sm">{`Why: ${mark.reason}.`}</p>
        {mark.why === "subclip" && mark.keep_offset_s != null && mark.keep_end_s != null && (
          <p className="text-sm font-medium text-cobalt tabular-nums">
            {`Parent window: ${clock(mark.keep_offset_s)}–${clock(mark.keep_end_s)}${mark.keep_path ? ` in ${base(mark.keep_path)}` : ""}`}
          </p>
        )}
        <p className="text-sm">{mark.effects}</p>
        {mark.outcome && <p className={`mt-1 text-sm ${mark.status === "failed" ? "text-bad" : ""}`}>{capital(mark.outcome)}.</p>}
        {mark.status === "proposed" && (changeable || onMarkImportant) && (changing
          ? <ChangeForm mark={mark} onClose={() => setChanging(false)} />
          : (
            <div className="mt-2 flex flex-wrap gap-2">
              {changeable && (
                <button type="button" onClick={() => setChanging(true)} aria-label={`Change ${name(mark)}`}
                  className={SECONDARY}>Change</button>
              )}
              {onMarkImportant && (
                <button type="button" onClick={() => onMarkImportant(mark)}
                  aria-label={`Mark ${name(mark)} as important`} className={SECONDARY}>
                  Mark important
                </button>
              )}
            </div>
          ))}
      </div>
      {children && mark.status === "approved" && <div className="shrink-0">{children}</div>}
    </li>
  );
}

/** Pre-replacement owner notices (8.10): grouped by file owner, with one-click opt-out to keep the original. */
function OwnerNoticesSection({ notices, busy, onKeepOriginal }: {
  notices: OwnerNoticeReply[];
  busy: boolean;
  onKeepOriginal: (markId: number) => void;
}) {
  const [copiedOwner, setCopiedOwner] = useState<string | null>(null);

  async function copyNotice(owner: string, message: string) {
    try {
      await navigator.clipboard?.writeText(message);
      setCopiedOwner(owner);
    } catch {
      setCopiedOwner(null);
    }
  }

  return (
    <Section title="Owner notices">
      <p className="mb-3 max-w-2xl text-sm text-muted">
        Before clean-up replaces or removes a file, its owner can see what will happen and keep the original untouched.
      </p>
      <ul className="grid gap-3">
        {notices.map((notice) => (
          <li key={notice.owner} className="rounded-md border border-line bg-surface px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="font-medium">{`Owner: ${notice.owner}`}</h3>
                <p className="text-sm text-muted tabular-nums">
                  {`${files(notice.files)} · frees ${notice.freed_estimated && notice.freed_bytes > 0 ? "about " : ""}${size(notice.freed_bytes)}`
                    + `${notice.earliest_due_at ? ` · earliest on ${day(notice.earliest_due_at)}` : ""}`}
                </p>
              </div>
              <button type="button" onClick={() => void copyNotice(notice.owner, notice.message)}
                aria-label={`Copy notice for ${notice.owner}`} className={SECONDARY}>
                {copiedOwner === notice.owner ? "Copied notice" : "Copy notice"}
              </button>
            </div>
            <ul className="mt-3 grid gap-2">
              {notice.items.map((item) => (
                <li key={item.mark_id} className="flex flex-wrap items-center justify-between gap-2 rounded border border-line bg-paper px-3 py-2 text-sm">
                  <div className="min-w-0 flex-1">
                    <span className="font-medium break-all" title={item.path}>{base(item.path)}</span>
                    <span className="text-muted">{` · ${item.place_name} · ${capital(item.what)}`}</span>
                  </div>
                  <button type="button" disabled={busy} aria-label={`Keep original ${base(item.path)}`}
                    onClick={() => onKeepOriginal(item.mark_id)} className={SECONDARY}>
                    Keep original
                  </button>
                </li>
              ))}
            </ul>
          </li>
        ))}
      </ul>
    </Section>
  );
}

/** Departing person's files (8.4): safe duplicate copies vs unique files preserved untouched for handover. */
function LeaverSection({ targets }: { targets: LeaverTargetsReply }) {
  const [owner, setOwner] = useState(targets.owners[0]?.owner ?? "");
  const [place, setPlace] = useState(!targets.owners.length ? (targets.places[0]?.name ?? "") : "");
  const [report, setReport] = useState<LeaverReportReply | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);

  async function inspect() {
    setBusy(true);
    setSaid(null);
    try {
      const params = new URLSearchParams();
      if (owner) params.set("owner", owner);
      if (place) params.set("place", place);
      const reply = await getJson<LeaverReportReply>(`/api/cleanup/leaver?${params.toString()}`);
      setReport(reply.data);
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  async function proposeSafe() {
    setBusy(true);
    setSaid(null);
    try {
      const reply = await sendJson<LeaverProposeReply>("POST", "/api/cleanup/leaver/propose", {
        owner: owner || null,
        place: place || null,
      });
      setReport(reply.report);
      setSaid({
        text: `${count(reply.added.length)} ${reply.added.length === 1 ? "proposal" : "proposals"} added for safe copies; unique files stay untouched.`,
        problem: false,
      });
      announceChange();
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  const unmarkedSafe = report?.safe_to_remove.filter((s) => !s.already_marked).length ?? 0;

  return (
    <Section title="Departing person's files">
      <p className="mb-3 max-w-2xl text-sm text-muted">
        Check a departing person's files or personal drive: copies that already exist in shared places can be proposed
        for deletion, while unique files are kept untouched for handover.
      </p>
      <div className="flex flex-wrap items-end gap-3">
        {targets.owners.length > 0 && (
          <label className="grid gap-1 text-sm">
            Departing owner
            <select aria-label="Departing owner" value={owner} onChange={(e) => setOwner(e.target.value)}
              className="rounded-md border border-line bg-surface px-3 py-2 text-sm">
              <option value="">Any owner</option>
              {targets.owners.map((o) => (
                <option key={o.owner} value={o.owner}>{`${o.owner} (${files(o.files)})`}</option>
              ))}
            </select>
          </label>
        )}
        {targets.places.length > 0 && (
          <label className="grid gap-1 text-sm">
            Departing place
            <select aria-label="Departing place" value={place} onChange={(e) => setPlace(e.target.value)}
              className="rounded-md border border-line bg-surface px-3 py-2 text-sm">
              <option value="">Any place</option>
              {targets.places.map((p) => (
                <option key={p.name} value={p.name}>{`${p.name} (${files(p.files)})`}</option>
              ))}
            </select>
          </label>
        )}
        <button type="button" disabled={busy || (!owner && !place)} onClick={() => void inspect()} className={SECONDARY}>
          Check files
        </button>
      </div>

      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mt-3 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}

      {report && (
        <div className="mt-4 grid gap-3 rounded-md border border-line bg-surface px-4 py-3 text-sm">
          <p className="font-medium tabular-nums">
            {`${files(report.total_files)} (${size(report.total_bytes)}) checked: `
              + `${files(report.safe_to_remove.length)} safe to remove (freeing ${size(report.safe_freed_bytes)}), `
              + `${files(report.only_copies.length)} unique kept untouched for handover (${size(report.only_copies_bytes)}).`}
          </p>
          {report.safe_to_remove.length > 0 && (
            <div>
              <h3 className="font-semibold">Safe to remove (copies exist elsewhere)</h3>
              <ul className="mt-1 grid gap-1">
                {report.safe_to_remove.map((item) => (
                  <li key={item.file_id} className="text-muted">
                    <span className="font-medium text-ink">{base(item.path)}</span>
                    {` (${size(item.size_bytes)}) — kept at ${item.keep_path ?? item.keep_place ?? "shared place"}`}
                    {item.already_marked && " · already proposed"}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {report.only_copies.length > 0 && (
            <div>
              <h3 className="font-semibold">Only copies — kept untouched for handover</h3>
              <ul className="mt-1 grid gap-1">
                {report.only_copies.map((item) => (
                  <li key={item.file_id} className="text-muted">
                    <span className="font-medium text-ink">{base(item.path)}</span>
                    {` (${size(item.size_bytes)}) — unique file, never proposed for deletion`}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {unmarkedSafe > 0 && (
            <div>
              <button type="button" disabled={busy} onClick={() => void proposeSafe()} className={PRIMARY}>
                Propose deleting safe copies
              </button>
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

/** Changing a proposal: each thing the file can become, the space it frees and its effects. Deleting the only copy
 * is never among them (N1.1). */
function ChangeForm({ mark, onClose }: { mark: MarkReply; onClose: () => void }) {
  const [choices, setChoices] = useState<ChoiceReply[] | null>(null);
  const [picked, setPicked] = useState(-1);
  const [problem, setProblem] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const stop = new AbortController();
    getJson<ChoiceReply[]>(`/api/cleanup/marks/${mark.id}/choices`, { signal: stop.signal })
      .then((reply) => {
        setChoices(reply.data);
        setPicked(reply.data.findIndex((choice) => choice.current));
      })
      .catch((failure) => {
        if (!stop.signal.aborted) setProblem(messageOf(failure));
      });
    return () => stop.abort();
  }, [mark.id]);

  async function save(choice: ChoiceReply) {
    setSaving(true);
    setProblem(null);
    try {
      await sendJson<MarkReply>("POST", `/api/cleanup/marks/${mark.id}/change`,
        { action: choice.action, level: choice.level, target: choice.target });
      announceChange();
      onClose();
    } catch (failure) {
      setProblem(messageOf(failure));
    } finally {
      setSaving(false);
    }
  }

  const chosen = choices && picked >= 0 ? choices[picked] : null;
  return (
    <fieldset className="mt-3 rounded-md border border-line px-3 pt-1 pb-3">
      <legend className="px-1 text-sm font-medium">{`Change what happens to ${name(mark)}`}</legend>
      {!choices && !problem && <p className="text-sm text-muted">Loading…</p>}
      {choices && (
        <div className="grid gap-2">
          {choices.map((choice, index) => (
            <label key={`${choice.action}-${choice.level}-${choice.target}`} className="flex gap-2 text-sm">
              <input type="radio" name={`change-${mark.id}`} checked={picked === index} onChange={() => setPicked(index)}
                className="mt-1 accent-cobalt" />
              <span>
                <span className="font-medium tabular-nums">
                  {`${capital(choice.what)}${choice.current ? " (now)" : ""}, frees `
                    + `${choice.freed_estimated && choice.freed_bytes > 0 ? "about " : ""}${size(choice.freed_bytes)}`}
                </span>
                <span className="block text-muted">{choice.effects}</span>
              </span>
            </label>
          ))}
        </div>
      )}
      {problem && <p role="alert" className="mt-2 text-sm text-bad"><Message text={problem} /></p>}
      <div className="mt-3 flex flex-wrap gap-2">
        <button type="button" className={PRIMARY} disabled={!chosen || chosen.current || saving}
          onClick={() => chosen && save(chosen)}>Save change</button>
        <button type="button" className={SECONDARY} onClick={onClose}>Keep as it is</button>
      </div>
    </fieldset>
  );
}

const base = (path: string) => path.split(/[\\/]/).pop() || path;
const name = (mark: MarkReply) => base(mark.path);
const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const files = (n: number) => `${count(n)} ${n === 1 ? "file" : "files"}`;
const bytesOf = (marks: Freeing[]) => marks.reduce((sum, mark) => sum + mark.freed_bytes, 0);

/** The space the selected items free together; it says "about" when one of them is an estimate. */
function freed(marks: Freeing[]): string {
  const total = bytesOf(marks);
  return `${marks.some((mark) => mark.freed_estimated) && total > 0 ? "about " : ""}${size(total)}`;
}

function clock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}
