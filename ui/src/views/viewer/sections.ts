import type { Section } from "../../api/client";

/** What a section shows, in plain words: the PDF page or deck slide, a new picture, the speaker, or no slide. */
export function sectionLabel(section: Section): string {
  if (section.kind === "speaker_only") return "Speaker only";
  if (section.kind === "none" || section.slide === null) return "No slide";
  const source = section.slide.source;
  if (!("pdf" in source)) return "New picture";
  return source.kind === "pptx" ? `PowerPoint: ${source.pdf}, slide ${source.page}` : `PDF: ${source.pdf}, page ${source.page}`;
}

/** The section on screen at `t` seconds: the last one that starts by then; the first when there is no `t`. */
export function sectionAt(sections: Section[], t: number | null): number {
  if (t === null) return 0;
  let found = 0;
  sections.forEach((section, i) => {
    if (section.start <= t + 1e-6) found = i;
  });
  return found;
}

/** The first line of a slide's text, to name its picture. */
export function firstLine(text: string): string {
  return text.split("\n").map((line) => line.trim()).find(Boolean) ?? "";
}
