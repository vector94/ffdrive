import { useState } from "react";
import { failureText, getJson, type QuestionTrace } from "../../api/client";

/** How the passages and the answer were found, step by step: the one place that names the engine and the models. */
export function HowFound({ traceId, viewAs }: { traceId: string; viewAs?: string }) {
  const [trace, setTrace] = useState<QuestionTrace | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function open(event: React.SyntheticEvent<HTMLDetailsElement>) {
    if (!event.currentTarget.open || trace) return;
    try {
      const path = viewAs?.trim()
        ? `/api/questions/${traceId}?view_as=${encodeURIComponent(viewAs.trim())}`
        : `/api/questions/${traceId}`;
      setTrace((await getJson<QuestionTrace>(path)).data);
    } catch (failure) {
      setError(failureText("How it was found", failure));
    }
  }

  return (
    <details onToggle={open} className="mt-8 rounded-md border border-line bg-surface px-4 py-3 text-sm">
      <summary className="cursor-pointer font-medium">How this was found</summary>
      {error && <p className="mt-2 text-bad">{error}</p>}
      {trace && (
        <ol className="mt-3 grid gap-1.5 text-muted">
          {trace.steps.map((step, i) => <li key={i}>{describe(step)}</li>)}
          <li>Took {(trace.duration_ms / 1000).toFixed(1)} s in all.</li>
        </ol>
      )}
    </details>
  );
}

function describe(step: Record<string, unknown>): string {
  const ms = typeof step.ms === "number" ? ` in ${step.ms} ms` : "";
  switch (step.step) {
    case "search": {
      const lists = (step.lists as string[] | undefined) ?? [];
      const how = lists.length > 1
        ? "BM25 words and exact codes, EmbeddingGemma 2 text and picture vectors, merged by RRF"
        : "BM25 words and exact codes only";
      const codes = (step.codes as string[] | undefined)?.length ? `; codes ${(step.codes as string[]).join(", ")}` : "";
      return `OpenSearch: ${how}${codes}; ${step.found} found${ms}${step.note ? ` (${step.note})` : ""}.`;
    }
    case "extra search":
      return `Another search, for "${step.query}": ${step.found} found.`;
    case "decide":
      return step.question === "supports_answer"
        ? `nimble: the passages support an answer with ${step.score} (needed: ${step.cutoff})${ms}.`
        : `nimble: more searches needed: ${step.choice}${ms}.`;
    case "write":
      return `${step.model} wrote the answer${ms}.`;
    default:
      return `${String(step.detail ?? step.step)}${typeof step.dropped === "number" ? ` (${step.dropped} dropped)` : ""}.`;
  }
}
