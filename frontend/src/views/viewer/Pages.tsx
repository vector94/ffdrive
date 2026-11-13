import { useEffect, useId } from "react";
import type { PdfDocument } from "../../api/client";

/** The pages of a file read page by page (a PDF, a document, a picture), or a deck's slides, in order, each at a
 * readable size with the text read from it beside it, and a deck slide's speaker notes in a fold-out. The page given,
 * such as from an address with ?page=, is marked and shown. */
export function PdfPages({ doc, page: marked = null }: { doc: PdfDocument; page?: number | null }) {
  const ids = useId();
  useEffect(() => {
    if (marked !== null) document.getElementById(`${ids}-${marked}`)?.closest("article")?.scrollIntoView?.({ block: "start" });
  }, [ids, marked]);
  const deck = doc.kind === "pptx";
  const noun = deck ? "Slide" : "Page";
  if (!doc.pages.length) {
    const none = deck ? "No slides were read from this deck." : `No pages were read from this ${doc.kind === "pdf" ? "PDF" : "file"}.`;
    return <p className="text-muted">{none}</p>;
  }
  return (
    <ol className="grid max-w-6xl gap-8">
      {doc.pages.map((page) => (
        <li key={page.page}>
          <article aria-labelledby={`${ids}-${page.page}`} aria-current={page.page === marked ? "true" : undefined}
            className={`grid gap-4 border-b border-line pb-8 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] ${
              page.page === marked ? "rounded-md bg-cobalt-soft/60 p-3 ring-1 ring-cobalt" : ""}`}>
            <h2 id={`${ids}-${page.page}`} className="text-sm font-semibold lg:col-span-2">{`${noun} ${page.page}`}</h2>
            <img src={page.image} alt={`${noun} ${page.page}`} loading="lazy"
              className="max-h-[60vh] w-full rounded-md border border-line bg-white object-contain" />
            {page.text.trim() ? (
              <pre className="font-sans text-sm leading-6 whitespace-pre-wrap">{page.text.trim()}</pre>
            ) : (
              <p className="text-sm text-muted">{`No text was read from this ${noun.toLowerCase()}.`}</p>
            )}
            {page.notes.trim() && (
              <details className="text-sm lg:col-span-2">
                <summary className="cursor-pointer font-medium">Speaker notes</summary>
                <p className="mt-2 rounded-md border border-line bg-surface p-3 whitespace-pre-wrap">{page.notes.trim()}</p>
              </details>
            )}
          </article>
        </li>
      ))}
    </ol>
  );
}
