import { ChevronLeft, ChevronRight, ScanText } from "lucide-react";
import type { Section } from "../../api/client";
import { clock } from "../../lib/format";
import { SECONDARY } from "../../lib/styles";
import { firstLine, sectionLabel } from "./sections";

/** The selected section, large: its slide or the speaker, with the text read from the slide in a fold-out. */
export function SlideStage({ section, index, count, onSelect }: {
  section: Section;
  index: number;
  count: number;
  onSelect: (index: number) => void;
}) {
  const picture = section.slide?.image ?? section.thumbnail;
  const alt = section.slide ? `Slide: ${firstLine(section.slide.text) || "no words"}` : "The speaker";
  const text = section.slide?.text.trim();
  return (
    <div className="min-w-0">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm tabular-nums">
          <span className="font-semibold">{`${clock(section.start)}–${clock(section.end)}`}</span>
          <span className="ml-2 text-muted">{sectionLabel(section)}</span>
        </p>
        <div className="flex items-center gap-2">
          <button type="button" onClick={() => onSelect(index - 1)} disabled={index === 0} className={`${SECONDARY} px-2`}>
            <ChevronLeft aria-hidden="true" className="size-4" />
            <span className="sr-only">Previous section</span>
          </button>
          <span className="text-xs text-muted tabular-nums">{`${index + 1} of ${count}`}</span>
          <button type="button" onClick={() => onSelect(index + 1)} disabled={index === count - 1}
            className={`${SECONDARY} px-2`}>
            <ChevronRight aria-hidden="true" className="size-4" />
            <span className="sr-only">Next section</span>
          </button>
        </div>
      </div>
      {picture ? (
        <img src={picture} alt={alt} className="max-h-[68vh] w-full rounded-md border border-line bg-white object-contain" />
      ) : (
        <div className="flex aspect-[4/3] w-full items-center justify-center rounded-md border border-dashed border-line text-muted">
          No slide on screen
        </div>
      )}
      {section.slide?.partly_read && (
        <p className="mt-3 flex items-start gap-2 rounded-md border border-warn/40 bg-surface px-3 py-2 text-sm">
          <ScanText aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warn" />
          Parts of this slide are not in its text: a diagram, a picture, or text too small or unclear to read.
        </p>
      )}
      {text && (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">Text read from the slide</summary>
          <pre className="mt-2 rounded-md border border-line bg-surface p-3 font-sans text-sm whitespace-pre-wrap">{text}</pre>
        </details>
      )}
      {section.slide?.notes.trim() && (
        <details className="mt-3">
          <summary className="cursor-pointer text-sm font-medium">Speaker notes</summary>
          <p className="mt-2 rounded-md border border-line bg-surface p-3 text-sm whitespace-pre-wrap">
            {section.slide.notes.trim()}
          </p>
        </details>
      )}
      <p className="mt-3 text-xs text-muted">The ← and → keys move between sections.</p>
    </div>
  );
}
