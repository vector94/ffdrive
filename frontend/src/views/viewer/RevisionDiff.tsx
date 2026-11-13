import { Fragment, useId, useState } from "react";
import { getJson, type SlideDiffReply, type VersionDiffReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { usePolling } from "../../lib/usePolling";

type Version = VersionDiffReply["older"];

const LABELS: Record<SlideDiffReply["change"], string> = {
  unchanged: "Unchanged", changed: "Changed", added: "Added", removed: "Removed",
};
const BADGES: Record<SlideDiffReply["change"], string> = {
  unchanged: "border-line text-muted", changed: "border-warn/50 text-warn", added: "border-good/50 text-good",
  removed: "border-bad/50 text-bad",
};

/** Two versions of a document side by side, slide by slide, the older on the left: what stayed, what changed, what
 * was added and what was removed, paired by picture and words, not by page number. A changed slide shows its words,
 * removed ones struck through and added ones underlined, and says when a number changed. */
export function RevisionDiff({ id, other }: { id: number; other: number }) {
  const diff = usePolling(
    (signal) => getJson<VersionDiffReply>(`/api/items/${id}/diff/${other}`, { signal }).then((r) => r.data), 0, false);
  const [changedOnly, setChangedOnly] = useState(false);
  const group = useId();
  if (diff.error) return <Failure what="The comparison" error={diff.error} />;
  if (!diff.data) return <p className="text-sm text-muted">Comparing…</p>;
  const { older, newer, counts, slides } = diff.data;
  const shown = changedOnly ? slides.filter((slide) => slide.change !== "unchanged") : slides;
  return (
    <div className="grid gap-4">
      <div>
        <p className="font-semibold">{`${versionName(older)} → ${versionName(newer)}`}</p>
        <p className="text-sm text-muted">
          {`${older.name} and ${newer.name}: ${counts.unchanged} unchanged, ${counts.changed} changed, `
            + `${counts.added} added, ${counts.removed} removed.`}
        </p>
      </div>
      <fieldset className="flex flex-wrap gap-4 text-sm">
        <legend className="sr-only">Which slides to show</legend>
        {([[false, "All slides"], [true, "Changed only"]] as const).map(([only, label]) => (
          <label key={label} className="flex items-center gap-1.5">
            <input type="radio" name={group} checked={changedOnly === only} onChange={() => setChangedOnly(only)}
              className="accent-cobalt" />
            {label}
          </label>
        ))}
      </fieldset>
      {shown.length ? (
        <ol className="grid gap-4">
          {shown.map((slide) => (
            <li key={`${slide.older?.slide_id ?? "-"} ${slide.newer?.slide_id ?? "-"}`}>
              <SlideRow slide={slide} older={older} newer={newer} />
            </li>
          ))}
        </ol>
      ) : (
        <p className="text-sm text-muted">Every slide is unchanged.</p>
      )}
    </div>
  );
}

function versionName(version: Version): string {
  return version.revision ? `Rev ${version.revision}` : version.name;
}

function SlideRow({ slide, older, newer }: { slide: SlideDiffReply; older: Version; newer: Version }) {
  const heading = useId();
  const numberChanged = slide.change === "changed" && slide.words.some((word) => word.number && word.op !== "same");
  return (
    <article aria-labelledby={heading} className="rounded-md border border-line p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h3 id={heading} className={`rounded border px-2 py-0.5 text-xs font-semibold ${BADGES[slide.change]}`}>
          {LABELS[slide.change]}
        </h3>
        {numberChanged && (
          <span className="rounded-full bg-warn/10 px-2 py-0.5 text-xs font-medium text-warn">Number changed</span>
        )}
      </div>
      <div className="mt-2 grid gap-3 sm:grid-cols-2">
        <Side side={slide.older} version={older} />
        <Side side={slide.newer} version={newer} />
      </div>
      {slide.change === "changed" && (
        <p className="mt-2 text-sm leading-6">
          <Words words={slide.words} />
        </p>
      )}
    </article>
  );
}

function Side({ side, version }: { side: SlideDiffReply["older"]; version: Version }) {
  if (!side) {
    return (
      <div className="flex aspect-video items-center justify-center rounded border border-dashed border-line text-sm text-muted">
        {`Not in ${versionName(version)}`}
      </div>
    );
  }
  const where = `${versionName(version)}, ${version.kind === "pptx" ? "slide" : "page"} ${side.page}`;
  return (
    <figure className="min-w-0">
      <img src={side.image} alt={where} loading="lazy"
        className="aspect-video w-full rounded border border-line bg-white object-contain" />
      <figcaption className="mt-1 text-xs">
        <a href={`#/library/${version.id}?page=${side.page}`} className="text-muted hover:text-cobalt hover:underline">{where}</a>
      </figcaption>
    </figure>
  );
}

/** A changed slide's words: removed ones struck through, added ones underlined, each said in words too. */
function Words({ words }: { words: SlideDiffReply["words"] }) {
  return (
    <>
      {words.map((word, i) => (
        <Fragment key={i}>
          {i > 0 && " "}
          {word.op === "removed" ? (
            <del className="text-bad decoration-2"><span className="sr-only">removed </span><span>{word.word}</span></del>
          ) : word.op === "added" ? (
            <ins className="font-semibold text-good decoration-2 underline-offset-2">
              <span className="sr-only">added </span><span>{word.word}</span>
            </ins>
          ) : (
            word.word
          )}
        </Fragment>
      ))}
    </>
  );
}
