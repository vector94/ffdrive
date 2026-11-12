import { useId } from "react";
import type { PdfDocument } from "../../api/client";

/** A PDF's pages, or a deck's slides, in order, each at a readable size with the text read from it beside it. */
export function PdfPages({ doc }: { doc: PdfDocument }) {
  const ids = useId();
  const deck = doc.kind === "pptx";
  const noun = deck ? "Slide" : "Page";
  if (!doc.pages.length) {
    return <p className="text-muted">{deck ? "No slides were read from this deck." : "No pages were read from this PDF."}</p>;
  }
  return (
    <ol className="grid max-w-6xl gap-8">
      {doc.pages.map((page) => (
        <li key={page.page}>
          <article aria-labelledby={`${ids}-${page.page}`}
            className="grid gap-4 border-b border-line pb-8 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <h2 id={`${ids}-${page.page}`} className="text-sm font-semibold lg:col-span-2">{`${noun} ${page.page}`}</h2>
            <img src={page.image} alt={`${noun} ${page.page}`} loading="lazy"
              className="max-h-[60vh] w-full rounded-md border border-line bg-white object-contain" />
            {page.text.trim() ? (
              <pre className="font-sans text-sm leading-6 whitespace-pre-wrap">{page.text.trim()}</pre>
            ) : (
              <p className="text-sm text-muted">{`No text was read from this ${noun.toLowerCase()}.`}</p>
            )}
          </article>
        </li>
      ))}
    </ol>
  );
}
