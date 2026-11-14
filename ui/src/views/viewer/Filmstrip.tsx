import { MessageSquareText, ScanText, UserRound } from "lucide-react";
import { useEffect, useRef } from "react";
import type { Section } from "../../api/client";
import { clock } from "../../lib/format";
import { scrollIntoContainer } from "../../lib/scroll";
import { sectionLabel } from "./sections";

/** Every section in time order, with its picture. A slide shown twice appears twice. */
export function Filmstrip({ sections, selected, onSelect }: {
  sections: Section[];
  selected: number;
  onSelect: (index: number) => void;
}) {
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => scrollIntoContainer(list.current), [selected]);
  return (
    <ol ref={list} aria-label="Sections"
      className="flex gap-2 overflow-x-auto pb-1 lg:sticky lg:top-4 lg:grid lg:max-h-[calc(100vh-14rem)] lg:grid-cols-[minmax(0,1fr)] lg:content-start lg:self-start lg:overflow-x-hidden lg:overflow-y-auto lg:pr-1 lg:pb-0">
      {sections.map((section, i) => {
        const here = i === selected;
        const picture = section.slide?.image ?? section.thumbnail;
        return (
          <li key={i} className="w-36 shrink-0 lg:w-auto lg:min-w-0">
            <button type="button" aria-current={here ? "true" : undefined} onClick={() => onSelect(i)}
              className={`w-full rounded-md border p-1.5 text-left ${
                here ? "border-cobalt bg-cobalt-soft ring-1 ring-cobalt" : "border-line bg-surface hover:border-cobalt/60"}`}>
              {picture ? (
                <img src={picture} alt="" loading="lazy"
                  className="aspect-[4/3] w-full rounded border border-line bg-white object-contain" />
              ) : (
                <span className="flex aspect-[4/3] w-full items-center justify-center rounded border border-dashed border-line text-muted">
                  {section.kind === "speaker_only"
                    ? <UserRound aria-hidden="true" className="size-5" />
                    : <MessageSquareText aria-hidden="true" className="size-5" />}
                </span>
              )}
              <span className={`mt-1 block text-xs tabular-nums ${here ? "font-semibold" : ""}`}>
                {`${clock(section.start)}–${clock(section.end)}`}
              </span>
              <span className="line-clamp-2 text-xs leading-4 text-muted [overflow-wrap:anywhere]">{sectionLabel(section)}</span>
              {section.slide?.partly_read && (
                <span className="mt-0.5 flex items-center gap-1 text-xs text-warn">
                  <ScanText aria-hidden="true" className="size-3" />
                  Partly read
                </span>
              )}
            </button>
          </li>
        );
      })}
    </ol>
  );
}
