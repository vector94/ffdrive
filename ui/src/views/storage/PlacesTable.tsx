import type { PlaceKind, PlaceTotals } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { count, size } from "../../lib/format";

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

export function PlacesTable({ places, error }: { places: PlaceTotals[] | undefined; error: unknown }) {
  return (
    <Section title="Places">
      {error ? (
        <Failure what="The places" error={error} />
      ) : !places ? (
        <p className="text-muted">Loading…</p>
      ) : !places.length ? (
        <p className="text-muted">No places scanned yet. Scan a folder above to start.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[640px] text-left text-sm">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-2 pr-4 font-medium">Place</th>
                <th scope="col" className="py-2 pr-4 font-medium">Kind</th>
                <th scope="col" className="py-2 pr-4 text-right font-medium">Files</th>
                <th scope="col" className="py-2 pr-6 text-right font-medium">Size</th>
                <th scope="col" className="py-2 font-medium">What it holds</th>
              </tr>
            </thead>
            <tbody>
              {places.map((place) => (
                <tr key={place.name} className="border-b border-line align-top last:border-b-0">
                  <th scope="row" className="py-3 pr-4 font-medium">
                    {place.name}
                    <div className="mt-0.5 text-xs font-normal" title={place.root}>
                      <Path path={place.root} className="text-muted" />
                    </div>
                  </th>
                  <td className="py-3 pr-4 whitespace-nowrap">{PLACE_KINDS[place.kind]}</td>
                  <td className="py-3 pr-4 text-right whitespace-nowrap tabular-nums">{count(place.files)}</td>
                  <td className="py-3 pr-6 text-right whitespace-nowrap tabular-nums">{size(place.bytes)}</td>
                  <td className="py-3"><KindBar place={place} /></td>
                </tr>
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
