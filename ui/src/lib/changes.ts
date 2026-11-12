import { useEffect, useRef } from "react";

const CHANGED = "slimstore:changed";

/** Tells every part of the page that the stored data changed: a scan, a delete, a file finished. */
export function announceChange(): void {
  window.dispatchEvent(new Event(CHANGED));
}

/** Calls `react` each time the stored data changes, so what the page shows agrees at once. */
export function useChanges(react: () => void): void {
  const latest = useRef(react);
  useEffect(() => {
    latest.current = react;
  });
  useEffect(() => {
    const changed = () => latest.current();
    window.addEventListener(CHANGED, changed);
    return () => window.removeEventListener(CHANGED, changed);
  }, []);
}
