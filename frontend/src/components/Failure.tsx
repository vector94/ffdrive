import { failureText, isOutage } from "../api/client";

/** Why part of a view could not load. In an outage it is a quiet line: the notice at the top already says what to do. */
export function Failure({ what, error, className = "" }: { what: string; error: unknown; className?: string }) {
  return <p className={`${isOutage(error) ? "text-muted" : "text-bad"} ${className}`}>{failureText(what, error)}</p>;
}
