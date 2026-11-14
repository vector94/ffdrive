import { Fragment, useRef, useState } from "react";
import { messageOf, sendJson, type ForgetReply, type PlaceKind, type PlaceTotals } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { count, size } from "../../lib/format";
import { DANGER, SECONDARY } from "../../lib/styles";

const PLACE_KINDS: Record<PlaceKind, string> = {
  shared_site: "Shared site",
  personal_drive: "Personal drive",
  recording_platform: "Recording platform",
  folder: "Folder",
};

const CONTENT = [
  { kind: "recording", label: "Recordings", swatch: "bg-recording" },
  { kind: "pdf", label: "PDFs", swatch: "bg-pdf" },
  { kind: "document", label: "Documents", swatch: "bg-document" },
  { kind: "image", label: "Pictures", swatch: "bg-image" },
  { kind: "other", label: "Other files", swatch: "bg-other" },
] as const;

/** The scanned places, each with what it holds; an admin can forget one, after saying so, and scan it again later. */
export function PlacesTable({ places, error, onForgotten }: {
  places: PlaceTotals[] | undefined;
  error: unknown;
  onForgotten: (name: string) => void;
}) {
  const [asking, setAsking] = useState<string | null>(null); // the place whose forgetting is being confirmed
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const forgetButtons = useRef(new Map<string, HTMLButtonElement>());
  const said = useRef<HTMLParagraphElement>(null);

  async function forget(name: string) {
    setBusy(true);
    setRefused(null);
    try {
      const reply = await sendJson<ForgetReply>("DELETE", `/api/places/${encodeURIComponent(name)}`);
      setAsking(null);
      setDone(`Forgot ${name}: ffdrive no longer knows its ${count(reply.files)} ${reply.files === 1 ? "file" : "files"}. `
        + "No file was touched; scan the folder again to bring it back.");
      setTimeout(() => said.current?.focus());
      onForgotten(name);
    } catch (failure) {
      setRefused(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  function ask(name: string) {
    setAsking(name);
    setRefused(null);
    setDone(null);
  }

  function keep(name: string) {
    setAsking(null);
    setRefused(null);
    forgetButtons.current.get(name)?.focus(); // back where the question started
  }

  return (
    <Section title="Places">
      <p ref={said} role="status" tabIndex={-1} className={done ? "mb-3 text-sm" : "sr-only"}>{done ?? ""}</p>
      {error ? (
        <Failure what="The places" error={error} />
      ) : !places ? (
        <p className="text-muted">Loading…</p>
      ) : !places.length ? (
        <p className="text-muted">No places scanned yet. Scan a folder above to start.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[720px] text-left text-sm">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-2 pr-4 font-medium">Place</th>
                <th scope="col" className="py-2 pr-4 font-medium">Kind</th>
                <th scope="col" className="py-2 pr-4 text-right font-medium">Files</th>
                <th scope="col" className="py-2 pr-6 text-right font-medium">Size</th>
                <th scope="col" className="py-2 font-medium">What it holds</th>
                <th scope="col" className="py-2 font-medium"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {places.map((place) => (
                <Fragment key={place.name}>
                  <tr className="border-b border-line align-top last:border-b-0">
                    <th scope="row" className="py-3 pr-4 font-medium">
                      {place.name}
                      <div className="mt-0.5 text-xs font-normal" title={place.root}>
                        <Path path={place.root} className="text-muted" />
                      </div>
                    </th>
                    <td className="py-3 pr-4 whitespace-nowrap">{PLACE_KINDS[place.kind]}</td>
                    <td className="py-3 pr-4 text-right whitespace-nowrap tabular-nums">{count(place.files)}</td>
                    <td className="py-3 pr-6 text-right whitespace-nowrap tabular-nums">{size(place.bytes)}</td>
                    <td className="py-3 pr-4"><KindBar place={place} /></td>
                    <td className="py-2.5 text-right whitespace-nowrap">
                      <button type="button" onClick={() => ask(place.name)} aria-label={`Forget ${place.name}`}
                        ref={(button) => {
                          if (button) forgetButtons.current.set(place.name, button);
                          else forgetButtons.current.delete(place.name);
                        }} className={SECONDARY}>
                        Forget
                      </button>
                    </td>
                  </tr>
                  {asking === place.name && (
                    <tr className="border-b border-line">
                      <td colSpan={6} className="py-3">
                        <div className="rounded-md border border-bad/40 bg-bad-soft px-4 py-3">
                          <p>{`Forget ${place.name}? ffdrive forgets the files it found there and withdraws their open `
                            + "clean-up proposals. No file is touched, and you can scan the folder again any time."}</p>
                          <div className="mt-2 flex gap-2">
                            <button type="button" onClick={() => void forget(place.name)} disabled={busy}
                              className={DANGER}>
                              Forget place
                            </button>
                            <button type="button" onClick={() => keep(place.name)} className={SECONDARY} autoFocus>
                              Keep
                            </button>
                          </div>
                          {refused && <p role="alert" className="mt-2 text-bad"><Message text={refused} /></p>}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

/** What a place holds by kind, as a bar with a text legend beside it, so colour is never the only signal. */
function KindBar({ place }: { place: PlaceTotals }) {
  const parts = CONTENT.filter(({ kind }) => place.by_kind[kind]?.files);
  if (!parts.length) return <span className="text-muted">Nothing</span>;
  const share = (kind: string) =>
    place.bytes ? (place.by_kind[kind].bytes / place.bytes) * 100 : 100 / parts.length;
  return (
    <div className="flex flex-col gap-2">
      <div aria-hidden="true" className="flex h-2 w-full max-w-72 overflow-hidden rounded-full bg-line">
        {parts.map(({ kind, swatch }) => (
          <span key={kind} className={swatch} style={{ width: `${share(kind)}%` }} />
        ))}
      </div>
      <ul className="flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
        {parts.map(({ kind, label, swatch }) => (
          <li key={kind} className="flex items-center gap-1.5 tabular-nums">
            <span aria-hidden="true" className={`size-2.5 rounded-sm ${swatch}`} />
            {label} {size(place.by_kind[kind].bytes)}
          </li>
        ))}
      </ul>
    </div>
  );
}
