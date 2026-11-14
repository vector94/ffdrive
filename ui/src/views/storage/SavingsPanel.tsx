import type { SavingsReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Section } from "../../components/Section";
import { barWidths } from "../../lib/bars";
import { count, percent, size } from "../../lib/format";

/** The scanned places now, what clean-up has really freed from them, what its open proposals could free, ffdrive's
 * own data, and three what-if scenarios. Only space clean-up has carried out is ever called freed. */
export function SavingsPanel({ savings, error }: { savings: SavingsReply | undefined; error: unknown }) {
  return (
    <Section title="Savings">
      {error ? (
        <Failure what="The savings" error={error} />
      ) : !savings ? (
        <p className="text-muted">Loading…</p>
      ) : !savings.before_bytes ? (
        <p className="text-muted">Scan a place to see how much space clean-up would save.</p>
      ) : (
        <Report savings={savings} />
      )}
    </Section>
  );
}

function Report({ savings }: { savings: SavingsReply }) {
  const places = savings.before_bytes;
  const freed = savings.freed_bytes ?? 0;
  const inBin = savings.cleaned_in_bin_freed_bytes ?? 0;
  const purged = savings.purged_bytes ?? 0;
  const could = savings.would_free_bytes ?? 0;
  const open = savings.open_proposals ?? 0;
  const estimated = savings.would_free_estimated ?? false;
  const left = Math.max(0, places - could);
  const [nowWidth, leftWidth] = barWidths(places, left);
  const compressed = savings.by_cause["precise compression"] ?? 0; // carried out, so a part of what is freed
  const repeated = savings.by_cause["repeated slides"] ?? 0; // kept once in ffdrive's own data; never counted as freed
  const scenarios = savings.scenarios ?? [];
  const compute = savings.compute;
  return (
    <div className="grid gap-6">
      <div className="grid max-w-2xl gap-2">
        <Bar label="Now" bytes={places} width={nowWidth} tone="bg-muted/45" />
        <Bar label="After the proposals" bytes={left} width={leftWidth} tone="bg-cobalt" />
        <p className="mt-2 text-lg font-semibold tabular-nums">{freedSentence(freed, inBin, purged)}</p>
        {compressed > 0 && (
          <p className="text-sm tabular-nums">
            {`${size(compressed)} of it is precise compression: repeated chapters of old files kept once, the files `
              + "rebuilt when opened."}
          </p>
        )}
        <p className="text-sm tabular-nums">{proposalsSentence(open, could, places, estimated)}</p>
        {open > 0 && (
          <p className="text-sm">
            <a href="#/cleanup" className="font-medium text-cobalt hover:underline">Review them on the Clean-up page</a>
          </p>
        )}
      </div>
      <p className="max-w-2xl text-sm">
        ffdrive's own data: <strong className="tabular-nums">{size(savings.own_data_bytes)}</strong>{" "}
        for its slide pictures, thumbnails, page pictures and tables, kept apart from the scanned places.
      </p>
      {repeated > 0 && (
        <p className="-mt-4 max-w-2xl text-sm text-muted">
          {`A slide shown in more than one file is kept once in ffdrive's own data, which keeps ${size(repeated)} `
            + "from being stored again. That is not counted as freed."}
        </p>
      )}
      {scenarios.length > 0 && (
        <div className="max-w-3xl">
          <h3 className="font-medium">What if: three clean-up scenarios</h3>
          <p className="mt-0.5 text-sm text-muted">
            Projections across the scanned places, counting what clean-up has already freed. Nothing in this table is
            freed until clean-up carries it out.
          </p>
          <div className="mt-2 overflow-x-auto rounded-md border border-line bg-surface">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-line bg-paper text-xs text-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">Scenario</th>
                  <th className="px-3 py-2 font-medium">What changes</th>
                  <th className="px-3 py-2 text-right font-medium">Space it would free</th>
                  <th className="px-3 py-2 text-right font-medium">Share</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-line tabular-nums">
                {scenarios.map((s) => (
                  <tr key={s.key}>
                    <td className="px-3 py-2 font-medium">{s.name}</td>
                    <td className="px-3 py-2 text-muted">{s.what}</td>
                    <td className="px-3 py-2 text-right">
                      {s.estimated && s.saved_bytes > 0 ? `about ${size(s.saved_bytes)}` : size(s.saved_bytes)}
                    </td>
                    <td className="px-3 py-2 text-right font-semibold text-cobalt">{percent(s.saved_share)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {compute && (
        <div className="max-w-2xl rounded-md border border-line bg-surface px-4 py-3 text-sm tabular-nums">
          <h3 className="font-medium">Processing cost vs the storage it could save</h3>
          <p className="mt-1 text-muted">
            {`${compute.processed_files} ${compute.processed_files === 1 ? "file" : "files"} processed in `
              + `${duration(compute.processing_seconds)} (about ${duration(compute.estimated_total_seconds)} for all the recordings) · `
              + `one-time compute about ${euros(compute.compute_cost_eur)}, against about `
              + `${euros(compute.annual_storage_saved_eur)} a year of enterprise cloud storage it could save.`}
          </p>
        </div>
      )}
      <p className="text-sm text-muted">Only the scanned places count. Files added in the app are left out.</p>
    </div>
  );
}

/** What clean-up has really freed: only marks it carried out count, with what the bin still holds. */
function freedSentence(freed: number, inBin: number, purged: number): string {
  if (freed <= 0) return "Nothing freed yet: clean-up has not carried anything out.";
  if (inBin > 0 && purged > 0) {
    return `Clean-up has freed ${size(freed)} from the scanned places: ${size(inBin)} of it waits in the bin, `
      + `where it can still be restored, and ${size(purged)} is gone for good.`;
  }
  if (inBin > 0 && inBin < freed) {
    return `Clean-up has freed ${size(freed)} from the scanned places: ${size(inBin)} of it waits in the bin, `
      + "where it can still be restored.";
  }
  if (inBin > 0) {
    return `Clean-up has freed ${size(freed)} from the scanned places. It waits in the bin, where it can still be restored.`;
  }
  return `Clean-up has freed ${size(freed)} from the scanned places, for good.`;
}

/** What the open proposals (proposed or approved, not yet carried out) would free, and its share of the places. */
function proposalsSentence(open: number, could: number, places: number, estimated: boolean): string {
  if (open <= 0) return "No proposals are open.";
  return `${count(open)} open ${open === 1 ? "proposal" : "proposals"} could free ${estimated ? "about " : ""}`
    + `${size(could)}, ${percent(places > 0 ? could / places : 0)} of the space.`;
}

function Bar({ label, bytes, width, tone }: { label: string; bytes: number; width: number; tone: string }) {
  return (
    <div className="grid grid-cols-[9.5rem_minmax(0,1fr)_6rem] items-center gap-3 text-sm">
      <span className="text-muted">{label}</span>
      <span aria-hidden="true" className="h-3 rounded-full bg-line/60">
        <span className={`block h-3 rounded-full ${tone}`} style={{ width: `${width}%` }} />
      </span>
      <span className="text-right tabular-nums">{size(bytes)}</span>
    </div>
  );
}

/** A time in plain words: seconds under two minutes, else minutes, else hours and minutes. */
function duration(seconds: number): string {
  if (seconds < 120) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 120 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** Euros to the cent, or "under €0.01". */
function euros(amount: number): string {
  return amount < 0.005 ? "under €0.01" : `€${amount.toFixed(2)}`;
}
