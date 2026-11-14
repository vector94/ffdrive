import type { DuplicateGroupReply, NearDuplicateReply, SubclipReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { count, percent, size, within } from "../../lib/format";
import { SECONDARY } from "../../lib/styles";
import { usePages } from "../../lib/usePages";

/** Identical files across the scanned places, 25 groups at a time, plus detected video sub-clips and near-duplicate
 * revised decks/documents when present. */
export function DuplicateGroups({ roots }: { roots: Map<string, string> }) {
  const { rows: groups, total, busy, error, more } =
    usePages<DuplicateGroupReply>("/api/duplicates", 25, (group) => group.sha256);
  const subclips = usePages<SubclipReply>("/api/subclips", 25, (row) => String(row.child_content_id));
  const nearDups = usePages<NearDuplicateReply>(
    "/api/near-duplicates",
    25,
    (pair) => `${pair.older_content_id}-${pair.newer_content_id}`,
  );
  const groupsOf = (n: number) => (n === 1 ? "group" : "groups");
  return (
    <>
      <Section title="Duplicates">
        {error ? <Failure what="The duplicates" error={error} className="mb-3" /> : null}
        {total === 0 && <p className="text-muted">No identical files across the scanned places.</p>}
        <ul className="grid gap-3">
          {groups.map((group) => (
            <Group key={group.sha256} group={group} roots={roots} />
          ))}
        </ul>
        {!!total && (
          <div className="mt-4 flex flex-wrap items-center gap-4">
            <p className="text-sm text-muted tabular-nums">
              {groups.length < total
                ? `${count(groups.length)} of ${count(total)} ${groupsOf(total)}`
                : `${count(total)} ${groupsOf(total)}`}
            </p>
            {groups.length < total && (
              <button type="button" onClick={more} disabled={busy} className={SECONDARY}>
                Show more
              </button>
            )}
          </div>
        )}
      </Section>

      {subclips.rows.length > 0 && (
        <Section title="Video sub-clips">
          <p className="mb-3 text-sm text-muted">
            Shorter recordings cut from a longer recording, matched across re-encoding by audio and visual fingerprints.
            Clean-up removes a sub-clip only when all 4 completeness gates pass.
          </p>
          <ul className="grid gap-3">
            {subclips.rows.map((clip) => (
              <SubclipCard key={clip.child_content_id} clip={clip} roots={roots} />
            ))}
          </ul>
        </Section>
      )}

      {nearDups.rows.length > 0 && (
        <Section title="Near-duplicate & revised files">
          <p className="mb-3 text-sm text-muted">
            Superseded revisions and overlapping slide decks detected by Ericsson document numbers, slide footers and
            visual/lexical slide containment. Kept for version history rather than blind deletion.
          </p>
          <ul className="grid gap-3">
            {nearDups.rows.map((pair) => (
              <NearDuplicateCard
                key={`${pair.older_content_id}-${pair.newer_content_id}`}
                pair={pair}
                roots={roots}
              />
            ))}
          </ul>
        </Section>
      )}
    </>
  );
}

/** Why the copies in this group count as one file, in everyday words. */
export function matchText(group: DuplicateGroupReply): string {
  if (group.match === "same bytes") return "Identical, byte for byte.";
  if (!group.differs_in.length) return "The same content, stored differently.";
  return `The same content; only saving details differ: ${group.differs_in.join(", ")}.`;
}

function Group({ group, roots }: { group: DuplicateGroupReply; roots: Map<string, string> }) {
  const name = group.keep.path.split(/[\\/]/).pop() || group.keep.path;
  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="font-medium break-all">{name}</h3>
        <p className="text-sm text-muted tabular-nums">
          {`${group.copies.length} copies of ${size(group.size_bytes)}, ${size(group.extra_bytes)} extra`}
        </p>
      </div>
      <p className="mt-1 text-sm text-muted">{matchText(group)}</p>
      <ol className="mt-2 grid gap-1 text-sm">
        {group.copies.map((copy) => (
          <li key={`${copy.place_name}\n${copy.path}`} className="grid grid-cols-[3rem_minmax(0,1fr)] items-baseline gap-x-2">
            <span>
              {copy.keep && (
                <span className="rounded bg-cobalt-soft px-1.5 py-px text-xs font-semibold text-cobalt">Kept</span>
              )}
            </span>
            <span className="min-w-0" title={copy.path}>
              <span className="mr-2 font-medium">{copy.place_name}</span>
              <Path path={within(roots.get(copy.place_name), copy.path)} className="text-muted" />
            </span>
          </li>
        ))}
      </ol>
    </li>
  );
}

function SubclipCard({ clip, roots }: { clip: SubclipReply; roots: Map<string, string> }) {
  const childName = baseName(clip.child.path);
  const parentName = baseName(clip.parent.path);
  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="font-medium break-all">{childName}</h3>
        <div className="flex flex-wrap items-center gap-2 text-sm tabular-nums">
          <span className="text-muted">{`${size(clip.child_size_bytes)} · ${percent(clip.matched_share)} matched`}</span>
          {clip.ready_to_clean ? (
            <span className="rounded bg-cobalt-soft px-2 py-px text-xs font-semibold text-cobalt">
              4/4 gates verified
            </span>
          ) : (
            <span className="rounded bg-line/70 px-2 py-px text-xs font-semibold text-ink">
              Held safely
            </span>
          )}
        </div>
      </div>
      <p className="mt-1 text-sm text-muted tabular-nums">
        {`Taken from ${parentName} (${clock(clip.offset_s)}–${clock(clip.end_s)} of ${clock(clip.parent_duration_s)}).`}
      </p>
      {clip.block_reason && (
        <p className="mt-1 text-sm">{`Safety hold: ${clip.block_reason}.`}</p>
      )}
      <div className="mt-2 grid gap-1 text-sm">
        <div className="grid grid-cols-[4rem_minmax(0,1fr)] items-baseline gap-x-2">
          <span>
            <span className="rounded bg-cobalt-soft px-1.5 py-px text-xs font-semibold text-cobalt">Parent</span>
          </span>
          <span className="min-w-0" title={clip.parent.path}>
            <span className="mr-2 font-medium">{clip.parent.place_name}</span>
            <Path path={within(roots.get(clip.parent.place_name), clip.parent.path)} className="text-muted" />
          </span>
        </div>
        <div className="grid grid-cols-[4rem_minmax(0,1fr)] items-baseline gap-x-2">
          <span className="text-xs text-muted">Sub-clip</span>
          <span className="min-w-0" title={clip.child.path}>
            <span className="mr-2 font-medium">{clip.child.place_name}</span>
            <Path path={within(roots.get(clip.child.place_name), clip.child.path)} className="text-muted" />
          </span>
        </div>
      </div>
    </li>
  );
}

function NearDuplicateCard({ pair, roots }: { pair: NearDuplicateReply; roots: Map<string, string> }) {
  const olderName = baseName(pair.older.path);
  const newerName = baseName(pair.newer.path);
  const revBadge = pair.older_revision || pair.newer_revision
    ? `Rev ${pair.older_revision ?? "?"} → Rev ${pair.newer_revision ?? "?"}`
    : `${percent(pair.similarity)} slide overlap`;
  // the heading shows the document number and the revisions already: the line under it says only what changed
  const changes = pair.summary.split("; ").filter((part) => !/^(Rev |Document )/.test(part)).join("; ");
  return (
    <li className="rounded-md border border-line bg-surface px-4 py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 className="font-medium break-all">{`${olderName} → ${newerName}`}</h3>
        <div className="flex flex-wrap items-center gap-2 text-sm tabular-nums">
          {pair.doc_number && <span className="text-muted">{pair.doc_number}</span>}
          <span className="rounded bg-cobalt-soft px-2 py-px text-xs font-semibold text-cobalt">{revBadge}</span>
        </div>
      </div>
      <p className="mt-1 text-sm text-muted">{changes ? `Slides: ${changes}` : pair.summary}</p>
      <div className="mt-2 grid gap-1 text-sm">
        <div className="grid grid-cols-[4.5rem_minmax(0,1fr)] items-baseline gap-x-2">
          <span>
            <span className="rounded bg-cobalt-soft px-1.5 py-px text-xs font-semibold text-cobalt">Current</span>
          </span>
          <span className="min-w-0" title={pair.newer.path}>
            <span className="mr-2 font-medium">{pair.newer.place_name}</span>
            <Path path={within(roots.get(pair.newer.place_name), pair.newer.path)} className="text-muted" />
            <span className="ml-2 text-xs text-muted tabular-nums">{`(${size(pair.newer_size_bytes)})`}</span>
          </span>
        </div>
        <div className="grid grid-cols-[4.5rem_minmax(0,1fr)] items-baseline gap-x-2">
          <span className="text-xs text-muted">Earlier</span>
          <span className="min-w-0" title={pair.older.path}>
            <span className="mr-2 font-medium">{pair.older.place_name}</span>
            <Path path={within(roots.get(pair.older.place_name), pair.older.path)} className="text-muted" />
            <span className="ml-2 text-xs text-muted tabular-nums">{`(${size(pair.older_size_bytes)})`}</span>
          </span>
        </div>
      </div>
      {pair.in_library && (
        <div className="mt-2">
          <a href={`#/library/${pair.newer_content_id}`} className="text-sm font-medium text-cobalt hover:underline">
            Open &amp; compare revisions in Library
          </a>
        </div>
      )}
    </li>
  );
}

const baseName = (p: string) => p.split(/[\\/]/).pop() || p;

function clock(seconds: number): string {
  const total = Math.max(0, Math.round(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`
    : `${m}:${String(s).padStart(2, "0")}`;
}
