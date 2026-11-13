import type { DuplicateGroupReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { count, size, within } from "../../lib/format";
import { SECONDARY } from "../../lib/styles";
import { usePages } from "../../lib/usePages";

/** Identical files across the scanned places, 25 groups at a time. In each group the kept copy comes first, and
 * each copy shows its path within its place (`roots`: each place's folder, by name). Each group says whether its
 * copies are identical byte for byte, or have the same content with only saving details different, and which ones. */
export function DuplicateGroups({ roots }: { roots: Map<string, string> }) {
  const { rows: groups, total, busy, error, more } =
    usePages<DuplicateGroupReply>("/api/duplicates", 25, (group) => group.sha256);
  const groupsOf = (n: number) => (n === 1 ? "group" : "groups");
  return (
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
