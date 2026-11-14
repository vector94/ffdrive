import type { ReactNode } from "react";
import type { AskReply } from "../../api/client";
import { Message } from "../../components/Notice";

/** The answer, each [n] a link to its source, and the sources under it; or nothing found, said plainly. */
export function AnswerCard({ reply }: { reply: AskReply }) {
  if (reply.status === "passages") {
    return (
      <section aria-label="Answer" className="mt-6 rounded-md border border-line bg-surface px-5 py-4">
        <p className="text-muted">{reply.message ? <Message text={reply.message} /> : "No answer was written."}</p>
      </section>
    );
  }
  if (reply.status === "nothing_found" || !reply.text) {
    return (
      <section aria-label="Answer" className="mt-6 rounded-md border border-line bg-surface px-5 py-4">
        <p className="font-medium">Nothing in the files you can open answers this.</p>
      </section>
    );
  }
  const shown = numbered(reply);
  const links = new Map(shown.citations.map((citation) => [citation.n, citation]));
  return (
    <section aria-label="Answer" className="mt-6 rounded-md border border-line bg-surface px-5 py-4">
      <p className="text-[15px] leading-7">{cited(shown.text ?? "", links)}</p>
      <ol className="mt-4 grid gap-1 border-t border-line pt-3 text-sm">
        {shown.citations.map((citation) => (
          <li key={citation.n}>
            <a href={citation.link} className="text-cobalt hover:underline">
              [{citation.n}] {citation.name}, {citation.where}
            </a>
            <span className="text-muted"> ({citation.date_label})</span>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** The answer with its sources numbered 1, 2, 3 in the order it first cites them. The numbers the server gives count
 * every passage it found, so an answer would otherwise begin at, say, [8], or skip from [1] to [3]. */
function numbered(reply: AskReply): AskReply {
  if (!reply.text || reply.citations.length === 0) return reply;
  const cited = new Set(reply.citations.map((citation) => citation.n));
  const order: number[] = [];
  for (const marker of reply.text.match(/\[\d+\]/g) ?? []) {
    const n = Number(marker.slice(1, -1));
    if (cited.has(n) && !order.includes(n)) order.push(n);
  }
  for (const citation of reply.citations) if (!order.includes(citation.n)) order.push(citation.n);
  const now = new Map(order.map((n, i) => [n, i + 1]));
  return {
    ...reply,
    text: reply.text.replace(/\[(\d+)\]/g, (marker, n: string) => (now.has(Number(n)) ? `[${now.get(Number(n))}]` : marker)),
    citations: order.map((n) => ({ ...reply.citations.find((citation) => citation.n === n)!, n: now.get(n)! })),
  };
}

function cited(text: string, links: Map<number, AskReply["citations"][number]>): ReactNode[] {
  return text.split(/(\[\d+\])/).map((part, i) => {
    const n = /^\[(\d+)\]$/.exec(part);
    const citation = n ? links.get(Number(n[1])) : undefined;
    return citation ? (
      <a key={i} href={citation.link} className="font-medium text-cobalt hover:underline"
        title={`${citation.name}, ${citation.where}`}>
        {part}
      </a>
    ) : (
      part
    );
  });
}
