import { useId } from "react";
import type { PdfDocument } from "../../api/client";

/** A PDF's pages in order, each with the text read from it. */
export function PdfPages({ doc }: { doc: PdfDocument }) {
  const ids = useId();
  if (!doc.pages.length) return <p className="text-muted">No pages were read from this PDF.</p>;
  return (
    <ol className="grid max-w-3xl gap-8">
      {doc.pages.map((page) => (
        <li key={page.page}>
          <article aria-labelledby={`${ids}-${page.page}`}>
            <h2 id={`${ids}-${page.page}`} className="text-sm font-semibold">Page {page.page}</h2>
            <img src={page.image} alt={`Page ${page.page}`} loading="lazy"
              className="mt-2 w-full rounded-md border border-line bg-white" />
            {page.text.trim() && (
              <pre className="mt-3 font-sans text-sm whitespace-pre-wrap">{page.text.trim()}</pre>
            )}
          </article>
        </li>
      ))}
    </ol>
  );
}
