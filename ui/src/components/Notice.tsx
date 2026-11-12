import { Info, TriangleAlert } from "lucide-react";
import { Fragment, type ReactNode } from "react";

/** A note across the top of a view: information, or a problem with what to do about it. */
export function Notice({ tone = "info", title, children }: {
  tone?: "info" | "problem";
  title: string;
  children?: ReactNode;
}) {
  const problem = tone === "problem";
  const Icon = problem ? TriangleAlert : Info;
  return (
    <div
      role={problem ? "alert" : "status"}
      className={`mb-6 flex max-w-3xl gap-3 rounded-md border-l-4 px-4 py-3 ${
        problem ? "border-bad bg-bad-soft" : "border-cobalt bg-cobalt-soft"
      }`}
    >
      <Icon aria-hidden="true" className={`mt-0.5 size-5 shrink-0 ${problem ? "text-bad" : "text-cobalt"}`} />
      <div>
        <p className="font-semibold">{title}</p>
        {children && <div className="mt-1 text-sm leading-6">{children}</div>}
      </div>
    </div>
  );
}

/** A message from the server, as text, with each `command` in it shown as code, ready to copy. */
export function Message({ text }: { text: string }) {
  const parts = text.split("`");
  return parts.map((part, i) =>
    i % 2 ? (
      <code key={i} className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[13px] select-all">
        {part}
      </code>
    ) : (
      <Fragment key={i}>{i === 0 ? part.charAt(0).toUpperCase() + part.slice(1) : part}</Fragment>
    ),
  );
}
