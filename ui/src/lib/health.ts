import { useEffect, useRef, useState } from "react";
import { ApiError, type Health } from "../api/client";
import type { Polled } from "./usePolling";

export type HealthState =
  | { kind: "checking" }
  | { kind: "running" }
  | { kind: "database stopped"; message: string }
  | { kind: "server stopped" | "server problem"; message: string };

/** Whether Slimstore's server and its database answer, from the health light's last look. */
export function healthState({ data, error }: Polled<Health>): HealthState {
  if (error) {
    const message = error instanceof Error ? error.message : String(error);
    return { kind: error instanceof ApiError && error.status === 0 ? "server stopped" : "server problem", message };
  }
  if (!data) return { kind: "checking" };
  return data.postgres === "ok" ? { kind: "running" } : { kind: "database stopped", message: data.message };
}

/** How many times the server and its database came back after being down: a view keyed on it loads again. */
export function useRecoveries(health: Polled<Health>): number {
  const kind = healthState(health).kind;
  const [recoveries, setRecoveries] = useState(0);
  const wasDown = useRef(false);
  useEffect(() => {
    if (kind === "checking") return;
    if (kind === "running" && wasDown.current) setRecoveries((n) => n + 1);
    wasDown.current = kind !== "running";
  }, [kind]);
  return recoveries;
}
