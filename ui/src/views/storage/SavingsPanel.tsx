import type { SavingsReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Section } from "../../components/Section";
import { barWidths } from "../../lib/bars";
import { percent, size } from "../../lib/format";

/** What clean-up would save across the scanned places: before and after, by cause, and two ways to clean up. */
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
  const { before_bytes: before, after_bytes: after, saved_bytes: saved } = savings;
  const [beforeWidth, afterWidth] = barWidths(before, after);
  const duplicates = savings.by_cause.duplicates ?? 0;
  const smaller = savings.by_cause["smaller versions"] ?? 0;
  const repeated = savings.by_cause["repeated slides"] ?? 0; // kept once in ffdrive's own data; not part of saved
  const binBytes = savings.bin_bytes ?? 0;
  const inBinFreed = savings.cleaned_in_bin_freed_bytes ?? 0;
  const purgedBytes = savings.purged_bytes ?? 0;
  const scenarios = savings.scenarios ?? [];
  const compute = savings.compute;
  return (
    <div className="grid gap-6">
      <div className="grid max-w-2xl gap-2">
        <Bar label="Before" bytes={before} width={beforeWidth} tone="bg-muted/45" />
        <Bar label="After" bytes={after} width={afterWidth} tone="bg-cobalt" />
        <p className="mt-2 text-lg font-semibold tabular-nums">
          {saved >= 0
            ? `${size(saved)} saved, ${percent(savings.saved_share)} of the space`
            : `No space saved yet: ${size(-saved)} more than before`}
        </p>
      </div>
      {(binBytes > 0 || purgedBytes > 0) && (
        <div className="max-w-2xl rounded-md border border-line bg-paper px-4 py-3 text-sm tabular-nums">
          <p className="font-medium">Clean-up &amp; bin status</p>
          <p className="mt-1 text-muted">
            {binBytes > 0
              ? `${size(binBytes)} is waiting in the bin (restorable; frees ${size(inBinFreed)} once the bin's retention period ends). `
              : "Nothing is waiting in the bin. "}
            {purgedBytes > 0 && `${size(purgedBytes)} has been permanently freed from disk.`}
          </p>
        </div>
      )}
      <dl className="grid max-w-md grid-cols-[minmax(0,1fr)_auto] gap-x-6 gap-y-1 text-sm">
        <dt>Duplicates removed</dt>
        <dd className="text-right tabular-nums">{size(duplicates)}</dd>
        <dt>Recordings and PDFs replaced by smaller versions</dt>
        <dd className="text-right tabular-nums">{size(smaller)}</dd>
        <dt>Repeated slides stored once</dt>
        <dd className="text-right tabular-nums">{size(repeated)}</dd>
      </dl>
      <p className="-mt-4 max-w-2xl text-sm text-muted">
        A slide shown in more than one file is kept once in ffdrive's own data. That is not part of the space saved.
      </p>
      <p className="max-w-2xl text-sm">
        “After” includes ffdrive's own data: <strong className="tabular-nums">{size(savings.own_data_bytes)}</strong>{" "}
        for its slide pictures, thumbnails, page pictures and tables.
      </p>
      <div>
        <h3 className="font-medium">Two ways to clean up</h3>
        <p className="mt-0.5 text-sm text-muted">The space each frees in the scanned places, before ffdrive's own data.</p>
        <ul className="mt-2 grid gap-1.5 text-sm tabular-nums">
          <li>
            <span className="font-medium">Only remove duplicates:</span> {frees(duplicates, before)}
          </li>
          <li className={smaller ? undefined : "text-muted"}>
            <span className="font-medium">Also replace recordings and PDFs with their smaller versions:</span>{" "}
            {frees(duplicates + smaller, before)}
            {!smaller && ". No recording or PDF in these places has a smaller version yet."}
          </li>
        </ul>
      </div>
      {scenarios.length > 0 && (
        <div className="max-w-3xl">
          <h3 className="font-medium">Three clean-up scenarios</h3>
          <p className="mt-0.5 text-sm text-muted">
            Compare projected reduction across all scanned places (including files waiting in the bin).
          </p>
          <div className="mt-2 overflow-x-auto rounded-md border border-line bg-surface">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-line bg-paper text-xs text-muted">
                <tr>
                  <th className="px-3 py-2 font-medium">Scenario</th>
                  <th className="px-3 py-2 font-medium">What changes</th>
                  <th className="px-3 py-2 text-right font-medium">Space freed</th>
                  <th className="px-3 py-2 text-right font-medium">Share saved</th>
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
          <h3 className="font-medium">Processing cost vs storage saved</h3>
          <p className="mt-1 text-muted">
            {`${compute.processed_files} ${compute.processed_files === 1 ? "file" : "files"} processed in `
              + `${compute.processing_seconds.toFixed(1)}s (${compute.estimated_total_seconds.toFixed(1)}s estimated across all recordings) · `
              + `one-time compute ~EUR ${compute.compute_cost_eur.toFixed(4)} vs ~EUR ${compute.annual_storage_saved_eur.toFixed(4)}/year in enterprise cloud storage saved.`}
          </p>
        </div>
      )}
      <p className="text-sm text-muted">Only the scanned places count. Files added in the app are left out.</p>
    </div>
  );
}

/** What a way to clean up frees, with its share of before. More clean-up never frees less. */
function frees(bytes: number, before: number): string {
  return `frees ${size(bytes)} (${percent(bytes / before)})`;
}

function Bar({ label, bytes, width, tone }: { label: string; bytes: number; width: number; tone: string }) {
  return (
    <div className="grid grid-cols-[4rem_minmax(0,1fr)_6rem] items-center gap-3 text-sm">
      <span className="text-muted">{label}</span>
      <span aria-hidden="true" className="h-3 rounded-full bg-line/60">
        <span className={`block h-3 rounded-full ${tone}`} style={{ width: `${width}%` }} />
      </span>
      <span className="text-right tabular-nums">{size(bytes)}</span>
    </div>
  );
}
