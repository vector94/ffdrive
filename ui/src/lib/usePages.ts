import { useCallback, useEffect, useRef, useState } from "react";
import { getJson } from "../api/client";

/** A long list from the server, a page at a time: the first page now, the next ones with `more()`. `total` is the
 * whole list's length (X-Total-Count). `refresh()` loads again everything shown so far, in place, so new numbers
 * arrive without losing the pages already open. A row the server shifted onto the next page is not shown twice. */
export function usePages<T>(path: string, size: number, keyOf: (row: T) => string | number) {
  const [rows, setRows] = useState<T[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const inFlight = useRef<AbortController | null>(null);
  const keys = useRef(keyOf);
  keys.current = keyOf;
  const shown = useRef(0);
  shown.current = rows.length;

  const load = useCallback(async (offset: number, limit: number) => {
    inFlight.current?.abort();
    const call = new AbortController();
    inFlight.current = call;
    setBusy(true);
    try {
      const page = await getJson<T[]>(`${path}${path.includes("?") ? "&" : "?"}limit=${limit}&offset=${offset}`,
        { signal: call.signal }); // a path may carry its own choices, such as a filter
      setRows((before) => {
        if (offset === 0) return page.data;
        const seen = new Set(before.map(keys.current));
        return [...before, ...page.data.filter((row) => !seen.has(keys.current(row)))];
      });
      setTotal(page.total ?? offset + page.data.length);
      setError(null);
    } catch (failure) {
      if (!call.signal.aborted) setError(failure);
    } finally {
      if (!call.signal.aborted) setBusy(false);
    }
  }, [path]);

  useEffect(() => {
    void load(0, size);
    return () => inFlight.current?.abort();
  }, [load, size]);

  const more = useCallback(() => void load(shown.current, size), [load, size]);
  const refresh = useCallback(() => void load(0, Math.max(shown.current, size)), [load, size]);
  return { rows, total, busy, error, more, refresh, setRows, setTotal };
}
