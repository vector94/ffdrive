import { Fragment } from "react";

/** A file path in monospace, which wraps after a slash rather than inside a name where it can. */
export function Path({ path, className = "" }: { path: string | undefined; className?: string }) {
  const parts = (path ?? "").split(/(?<=[\\/])/);
  return (
    <span className={`font-mono text-[13px] [overflow-wrap:anywhere] ${className}`}>
      {parts.map((part, i) => (
        <Fragment key={i}>
          {part}
          {i < parts.length - 1 && <wbr />}
        </Fragment>
      ))}
    </span>
  );
}
