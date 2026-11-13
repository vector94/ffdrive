import { ArrowUp, LoaderCircle, RotateCcw } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { messageOf, sendJson, type AskReply } from "../api/client";
import { Message } from "../components/Notice";
import { INPUT, PRIMARY, SECONDARY } from "../lib/styles";
import { AnswerCard } from "./search/AnswerCard";
import { HowFound } from "./search/HowFound";

/** One question in the conversation, with its answer once it has come, or what went wrong. */
interface Turn {
  question: string;
  reply?: AskReply;
  error?: string;
}

const KEPT = "ffdrive.ask.conversation"; // this tab's conversation, kept across reloads until the tab is closed
const KEPT_TURNS = 20;
const SENT_TURNS = 3; // the turns before a question that the server reads a follow-up with

/** A conversation with the files: ask anything, without knowing what to search for, and follow up. Each answer is
 * built only from the files the account may open, and links to its sources; nothing found is said plainly. The
 * server reads a follow-up with the turns before it, so "and who decided that?" works. */
export function AskView() {
  const [turns, setTurns] = useState<Turn[]>(loadTurns);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => {
    saveTurns(turns);
    end.current?.scrollIntoView?.({ block: "end", behavior: "smooth" });
  }, [turns]);

  async function ask(event?: FormEvent) {
    event?.preventDefault();
    const question = draft.trim();
    if (!question || busy) return;
    const history = turns.filter((turn) => turn.reply).slice(-SENT_TURNS)
      .map((turn) => ({ question: turn.question, answer: said(turn.reply!) }));
    setDraft("");
    setBusy(true);
    setTurns((all) => [...all, { question }]);
    const settle = (change: Partial<Turn>) =>
      setTurns((all) => all.map((turn, i) => (i === all.length - 1 ? { ...turn, ...change } : turn)));
    try {
      settle({ reply: await sendJson<AskReply>("POST", "/api/ask", { question, history }) });
    } catch (failure) {
      settle({ error: messageOf(failure) });
    } finally {
      setBusy(false);
    }
  }

  function keys(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey) { // Shift+Enter starts a new line
      event.preventDefault();
      void ask();
    }
  }

  return (
    <div className="mx-auto flex max-w-3xl flex-col">
      <div className="mb-4 flex items-center justify-between gap-3">
        <h1 tabIndex={-1} className="text-[22px] font-semibold tracking-tight">Ask</h1>
        {turns.length > 0 && (
          <button type="button" className={`${SECONDARY} inline-flex items-center gap-1.5`} disabled={busy}
            onClick={() => setTurns([])}>
            <RotateCcw aria-hidden="true" className="size-4" />
            New conversation
          </button>
        )}
      </div>
      {turns.length === 0 && (
        <p className="mb-6 max-w-2xl text-muted">
          Ask anything about the recordings and documents you can open: what was said in a meeting, what a slide
          shows, or which version of a deck says what. You don't need to know what to search for. Every answer links
          to its sources, and you can ask follow-up questions.
        </p>
      )}
      <ol aria-label="Conversation" className="grid gap-6">
        {turns.map((turn, i) => (
          <li key={i} className="grid gap-1">
            <p className="ml-auto max-w-[85%] rounded-2xl bg-cobalt px-4 py-2 whitespace-pre-wrap text-white">
              {turn.question}
            </p>
            {turn.reply ? (
              <Reply reply={turn.reply} />
            ) : turn.error ? (
              <p role="alert" className="text-sm text-bad"><Message text={turn.error} /></p>
            ) : (
              <p className="flex items-center gap-2 text-sm text-muted">
                <LoaderCircle aria-hidden="true" className="size-4 animate-spin" />
                Looking through your files…
              </p>
            )}
          </li>
        ))}
      </ol>
      <div ref={end} />
      <form onSubmit={ask} className="sticky bottom-0 mt-6 flex items-end gap-2 bg-paper py-3">
        <label htmlFor="ask-box" className="sr-only">Ask a question</label>
        <textarea id="ask-box" rows={2} value={draft} onChange={(e) => setDraft(e.target.value)} onKeyDown={keys}
          placeholder="Ask a question, such as: What did they decide about the launch?"
          className={`${INPUT} resize-none`} />
        <button type="submit" aria-label="Send" disabled={busy || !draft.trim()} className={PRIMARY}>
          <ArrowUp aria-hidden="true" className="size-4" />
        </button>
      </form>
    </div>
  );
}

/** The assistant's reply: its own words for small talk; otherwise the answer with its sources, and how it was found. */
function Reply({ reply }: { reply: AskReply }) {
  if (reply.status === "chat") {
    return <p className="max-w-[85%] rounded-2xl border border-line bg-surface px-4 py-2">{reply.text}</p>;
  }
  return (
    <div>
      <AnswerCard reply={numbered(reply)} />
      <HowFound traceId={reply.trace_id} />
    </div>
  );
}

/** The answer with its sources numbered 1, 2, 3 in the order it first cites them. The numbers the server gives
 * count the passages it found, which this page does not list, so an answer would otherwise begin at, say, [8]. */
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

/** What a reply said, for the next question to be read with: its words, or that nothing answered. */
function said(reply: AskReply): string {
  if ((reply.status === "answered" || reply.status === "chat") && reply.text) return reply.text;
  return "Nothing in the files answered this.";
}

function loadTurns(): Turn[] {
  try {
    const kept = sessionStorage.getItem(KEPT);
    return kept ? (JSON.parse(kept) as Turn[]).filter((turn) => turn.reply || turn.error) : [];
  } catch {
    return []; // storage switched off, or something unreadable kept: start afresh
  }
}

function saveTurns(turns: Turn[]) {
  try { // the passages each answer came from are not kept: the answer and its sources are enough to show it again
    const settled = turns.filter((turn) => turn.reply || turn.error).slice(-KEPT_TURNS)
      .map((turn) => (turn.reply ? { ...turn, reply: { ...turn.reply, hits: [] } } : turn));
    sessionStorage.setItem(KEPT, JSON.stringify(settled));
  } catch {
    // storage switched off or full: the conversation just isn't kept across a reload
  }
}
