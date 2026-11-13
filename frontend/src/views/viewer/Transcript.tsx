import type { Section } from "../../api/client";
import { clock } from "../../lib/format";

/** The sentences in order. Clicking one selects its section, and tells when the sentence starts; the selected
 * section's sentences are marked. */
export function Transcript({ sections, selected, onSelect }: {
  sections: Section[];
  selected: number;
  onSelect: (index: number, start: number) => void;
}) {
  const said = sections.flatMap((section, index) => section.sentences.map((sentence) => ({ sentence, index })));
  if (!said.length) return <p className="text-sm text-muted">Nothing was said, or the recording has no sound.</p>;
  const quiet = (sections[selected]?.sentences.length ?? 0) === 0;
  return (
    <>
    {quiet && (
      <p className="mb-2 rounded border border-line bg-surface px-2 py-1.5 text-sm text-muted">
        Nothing was said while this was on screen.
      </p>
    )}
    <ol className="grid gap-0.5">
      {said.map(({ sentence, index }, i) => {
        const here = index === selected;
        return (
          <li key={i}>
            <button type="button" onClick={() => onSelect(index, sentence.start)} aria-current={here ? "true" : undefined}
              className={`w-full rounded border-l-2 px-2 py-1.5 text-left text-sm leading-6 ${
                here ? "border-cobalt bg-cobalt-soft" : "border-transparent hover:bg-surface"}`}>
              <span className="mr-2 text-xs text-muted tabular-nums">{clock(sentence.start)}</span>
              {sentence.speaker && <b className="font-semibold">{`${sentence.speaker}: `}</b>}
              <span className={sentence.unsure ? "underline decoration-muted decoration-dotted underline-offset-4" : undefined}>
                {sentence.text}
              </span>
              {sentence.unsure && (
                <span className="ml-2 rounded border border-line bg-surface px-1.5 py-px text-xs text-muted">unsure</span>
              )}
            </button>
          </li>
        );
      })}
    </ol>
    </>
  );
}
