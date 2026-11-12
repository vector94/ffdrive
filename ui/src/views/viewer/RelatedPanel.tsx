import type { ReactNode } from "react";
import { getJson, type RelatedReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Path } from "../../components/Path";
import { clock, count } from "../../lib/format";
import { timeParam } from "../../lib/route";
import { usePolling } from "../../lib/usePolling";

type Version = RelatedReply["newer_versions"][number];

/** What else a file is related to: where it is stored, its other versions, the recordings that show it or the
 * documents it shows, and other files with the same slides. Each one in the library opens from here; another version
 * can be compared with this one. With `versionsOnly`, only the other versions. */
export function RelatedPanel({ id, document, versionsOnly = false }: {
  id: number;
  document: boolean; // a PDF or a deck: it has versions and recordings showing it
  versionsOnly?: boolean;
}) {
  const related = usePolling(
    (signal) => getJson<RelatedReply>(`/api/items/${id}/related`, { signal }).then((r) => r.data), 0, false);
  if (related.error) return <Failure what="What is related" error={related.error} />;
  if (!related.data) return <p className="text-sm text-muted">Loading…</p>;
  const found = related.data;
  const versions = (
    <Group title="Other versions" empty="No other version of this document was found.">
      {found.newer_versions.map((v) => <VersionItem key={v.content_id} version={v} current={id} newer />)}
      {found.older_versions.map((v) => <VersionItem key={v.content_id} version={v} current={id} newer={false} />)}
    </Group>
  );
  if (versionsOnly) return <div className="text-sm">{versions}</div>;
  return (
    <div className="grid gap-5 text-sm">
      <Group title="Stored in" empty="It is not in a scanned place: it was only added to Slimstore.">
        {found.copies.map((copy) => (
          <li key={`${copy.place_name} ${copy.path}`}>
            <span className="font-medium">{copy.place_name}</span>
            <Path path={copy.path} className="block text-xs text-muted" />
          </li>
        ))}
      </Group>
      {document && versions}
      {document ? (
        <Group title="Recordings that show it" empty="No recording in the library shows its slides.">
          {found.recordings_showing.map((shown) => (
            <li key={shown.content_id}>
              <a href={`#/library/${shown.content_id}?t=${timeParam(shown.first_start_s)}`} className="text-cobalt hover:underline">
                {`${shown.name}: shows ${count(shown.slides)} ${shown.slides === 1 ? "slide" : "slides"}, first at ${clock(shown.first_start_s)}`}
              </a>
            </li>
          ))}
        </Group>
      ) : (
        <Group title="Slides it shows from" empty="It shows no slides from a PDF or deck in the library.">
          {found.decks_shown.map((shown) => (
            <li key={shown.content_id}>
              <a href={`#/library/${shown.content_id}`} className="text-cobalt hover:underline">
                {`${shown.name}: ${count(shown.slides)} ${shown.slides === 1 ? "slide" : "slides"}, first at ${clock(shown.first_start_s)}`}
              </a>
            </li>
          ))}
        </Group>
      )}
      <Group title="Files with the same slides" empty="No other file holds the same slides.">
        {found.shared_slides.map((shared) => (
          <li key={shared.content_id}>
            <a href={`#/library/${shared.content_id}`} className="text-cobalt hover:underline">
              {`${shared.name}: ${count(shared.slides)} ${shared.slides === 1 ? "slide" : "slides"} in common`}
            </a>
          </li>
        ))}
      </Group>
    </div>
  );
}

function VersionItem({ version, current, newer }: { version: Version; current: number; newer: boolean }) {
  return (
    <li>
      <span className="font-medium">{version.name}</span>
      <span className="ml-2 text-muted">
        {[version.revision && `Rev ${version.revision}`, newer ? "newer" : "older"].filter(Boolean).join(", ")}
      </span>
      {version.in_library ? (
        <span className="mt-0.5 flex flex-wrap gap-x-4">
          <a href={`#/library/${version.content_id}`} aria-label={`Open ${version.name}`}
            className="text-cobalt hover:underline">Open</a>
          <a href={`#/library/${current}?compare=${version.content_id}`} aria-label={`Compare with ${version.name}`}
            className="text-cobalt hover:underline">Compare with this version</a>
        </span>
      ) : (
        <span className="mt-0.5 block text-muted">Not added to Slimstore, so its slides cannot be compared yet.</span>
      )}
    </li>
  );
}

function Group({ title, empty, children }: { title: string; empty: string; children: ReactNode[] }) {
  const items = children.flat().filter(Boolean);
  return (
    <section>
      <h3 className="font-medium">{title}</h3>
      {items.length ? <ul className="mt-1.5 grid gap-2">{items}</ul> : <p className="mt-1 text-muted">{empty}</p>}
    </section>
  );
}
