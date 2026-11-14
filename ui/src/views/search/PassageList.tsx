import type { ReactNode } from "react";
import type { SearchHit } from "../../api/client";
import { whereText } from "../../lib/format";

/** The passages found, best first: the file, where it is, and the passage with the words typed marked. */
export function PassageList({ title, hits, query, onShowOnMap }: {
  title: string;
  hits: SearchHit[];
  query: string;
  onShowOnMap?: (fileId: number) => void;
}) {
  return (
    <section aria-label={title} className="mt-8">
      <h2 className="border-b border-line pb-2 text-[17px] font-semibold tracking-tight">{title}</h2>
      {hits.length === 0 ? (
        <p className="mt-4 text-muted">Nothing found in the files you can open.</p>
      ) : (
        <ol className="mt-4 grid gap-3">
          {hits.map((hit) => (
            <li key={hit.piece_id} className="rounded-md border border-line bg-surface px-4 py-3">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                <p className="flex flex-wrap items-baseline gap-x-2">
                  <a href={hit.link} className="font-medium text-cobalt hover:underline">{hit.name}</a>
                  <span className="text-sm text-muted">{hit.where}</span>
                  {hit.older_version && <span className="text-sm font-medium text-warn">{hit.older_version}</span>}
                  {hit.places.length > 0 && <span className="text-sm text-muted">{whereText(hit.places)}</span>}
                </p>
                {typeof hit.file_id === "number" && onShowOnMap && (
                  <button type="button" onClick={() => onShowOnMap(hit.file_id!)}
                    className="text-sm font-medium text-cobalt hover:underline">
                    Show on map
                  </button>
                )}
              </div>
              <p className="mt-1 text-sm leading-6">{marked(passage(hit), query)}</p>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

function passage(hit: SearchHit): string {
  const text = [hit.slide_text, hit.spoken_text].filter(Boolean).join(" ").replace(/\s+/g, " ").trim();
  return text.length > 400 ? `${text.slice(0, 400)}…` : text;
}

/** The text with each word of the query marked, as elements: never as HTML. */
function marked(text: string, query: string): ReactNode[] {
  const words: string[] = query.toLowerCase().match(/[\p{L}\p{N}]{2,}/gu) ?? [];
  if (!words.length) return [text];
  const pattern = new RegExp(`(${words.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "giu");
  return text.split(pattern).map((part, i) =>
    words.includes(part.toLowerCase()) ? <mark key={i} className="rounded bg-cobalt-soft px-0.5 text-ink">{part}</mark> : part,
  );
}
