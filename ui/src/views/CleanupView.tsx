import { useState } from "react";
import { getJson, messageOf, sendJson, type CleanupStatsReply, type MarkReply, type RefreshReply } from "../api/client";
import { Failure } from "../components/Failure";
import { Message, Notice } from "../components/Notice";
import { Section } from "../components/Section";
import { barWidths } from "../lib/bars";
import { announceChange, useChanges } from "../lib/changes";
import { count, percent, size } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";

type Said = { text: string; problem: boolean } | null;

/** 清理：Slimstore 的提议默认全部选上，管理员取消不想做的几项再批准；批准的事到了日期由 Slimstore 执行。 */
export function CleanupView() {
  const marks = usePolling((signal) => getJson<MarkReply[]>("/api/cleanup/marks", { signal }).then((r) => r.data), 10_000);
  const stats = usePolling((signal) => getJson<CleanupStatsReply>("/api/cleanup/stats", { signal }).then((r) => r.data), 10_000);
  const [unticked, setUnticked] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<Said>(null);
  useChanges(() => {
    marks.reload();
    stats.reload();
  });

  const all = marks.data ?? [];
  const proposed = all.filter((mark) => mark.status === "proposed");
  const waiting = all.filter((mark) => mark.status === "approved");
  const finished = all.filter((mark) => mark.status !== "proposed" && mark.status !== "approved");
  const done = all.filter((mark) => mark.status === "done");
  const selected = proposed.filter((mark) => !unticked.has(mark.id));

  async function act(call: () => Promise<string>) {
    setBusy(true);
    setSaid(null);
    try {
      setSaid({ text: await call(), problem: false });
      setUnticked(new Set());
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
  const send = (path: string, ids: number[], word: string) => act(async () => {
    const reply = await sendJson<MarkReply[]>("POST", path, { ids });
    return `${count(reply.length)} ${reply.length === 1 ? "mark" : "marks"} ${word}.`;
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

  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Clean-up</h1>
      <Notice title="Nothing is deleted or changed until you approve it and its day comes.">
        A deletion waits 7 days and a downgrade 30, so it can still be cancelled. There is no bin: once carried out,
        it cannot be undone.
      </Notice>
      {marks.error ? (
        <Failure what="The clean-up marks" error={marks.error} className="mb-3" />
      ) : stats.error ? (
        <Failure what="The clean-up statistics" error={stats.error} className="mb-3" />
      ) : null}
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mb-3 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}

      <StatsPanel stats={stats.data} loaded={Boolean(marks.data || stats.data || marks.error || stats.error)}
        proposed={proposed} selected={selected} waiting={waiting} done={done} />

      <Section title="Proposals" aside={
        <button type="button" onClick={propose} disabled={busy} className={SECONDARY}>Find proposals</button>}>
        {!proposed.length ? (
          <p className="text-muted">No proposals. Scan your places, then find proposals.</p>
        ) : (
          <>
            <ul className="grid gap-3">
              {proposed.map((mark) => (
                <Mark key={mark.id} mark={mark}>
                  <input type="checkbox" checked={!unticked.has(mark.id)} onChange={() => toggle(mark.id)}
                    aria-label={`Select ${name(mark)}`} className="mt-1 size-4 accent-cobalt" />
                </Mark>
              ))}
            </ul>
            <div className="mt-4 flex flex-wrap items-center gap-3">
              <button type="button" disabled={busy || !selected.length} className={PRIMARY}
                onClick={() => send("/api/cleanup/approve", selected.map((m) => m.id), "approved")}>
                Approve selected
              </button>
              <button type="button" disabled={busy || !selected.length} className={SECONDARY}
                onClick={() => send("/api/cleanup/decline", selected.map((m) => m.id), "declined")}>
                Decline selected
              </button>
              <p className="text-sm text-muted tabular-nums">
                {`${count(selected.length)} of ${count(proposed.length)} selected, freeing ${freed(selected)}`}
              </p>
            </div>
          </>
        )}
      </Section>

      <Section title="Waiting for their day" aside={
        <button type="button" onClick={run} disabled={busy} className={SECONDARY}>Carry out what is due</button>}>
        {!waiting.length ? <p className="text-muted">Nothing approved is waiting.</p> : (
          <ul className="grid gap-3">
            {waiting.map((mark) => (
              <Mark key={mark.id} mark={mark}>
                <button type="button" disabled={busy} className={SECONDARY} aria-label={`Cancel ${name(mark)}`}
                  onClick={() => send("/api/cleanup/cancel", [mark.id], "cancelled")}>Cancel</button>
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
    </div>
  );
}

/** 清理统计：选中的提议和已批准等待执行的标记处理多少个文件后预计释放多少空间，以及已经执行完的结果。 */
function StatsPanel({ stats, loaded, proposed, selected, waiting, done }: {
  stats: CleanupStatsReply | undefined;
  loaded: boolean;
  proposed: MarkReply[];
  selected: MarkReply[];
  waiting: MarkReply[];
  done: MarkReply[];
}) {
  const pending = [...selected, ...waiting];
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
  declined: "Declined", withdrawn: "Withdrawn",
};

/** 一个标记：文件、要做的事、为什么、影响、省下的空间，以及日期或结果。 */
function Mark({ mark, children }: { mark: MarkReply; children?: React.ReactNode }) {
  return (
    <li className="flex gap-3 rounded-md border border-line bg-surface px-4 py-3">
      {children && mark.status === "proposed" && children}
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
          <h3 className="font-medium break-all" title={mark.path}>{name(mark)}</h3>
          <p className="text-sm text-muted tabular-nums">
            {`${capital(mark.what)}, frees ${mark.freed_estimated ? "about " : ""}${size(mark.freed_bytes)}`}
          </p>
        </div>
        <p className="text-sm text-muted">{`${mark.place_name} · ${mark.status === "approved" && mark.due_at
          ? `on ${day(mark.due_at)}` : STATES[mark.status]}`}</p>
        <p className="mt-1 text-sm">{`Why: ${mark.reason}.`}</p>
        <p className="text-sm">{mark.effects}</p>
        {mark.outcome && <p className={`mt-1 text-sm ${mark.status === "failed" ? "text-bad" : ""}`}>{capital(mark.outcome)}.</p>}
      </div>
      {children && mark.status === "approved" && <div className="shrink-0">{children}</div>}
    </li>
  );
}

const name = (mark: MarkReply) => mark.path.split(/[\\/]/).pop() || mark.path;
const capital = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const day = (iso: string) => new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
const files = (n: number) => `${count(n)} ${n === 1 ? "file" : "files"}`;
const bytesOf = (marks: MarkReply[]) => marks.reduce((sum, mark) => sum + mark.freed_bytes, 0);

/** 选上的几项一共省下的空间；有一项是估计时，说"大约"。 */
function freed(marks: MarkReply[]): string {
  const total = bytesOf(marks);
  return `${marks.some((mark) => mark.freed_estimated) && total > 0 ? "about " : ""}${size(total)}`;
}
