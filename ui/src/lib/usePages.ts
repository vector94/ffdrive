import { useCallback, useEffect, useRef, useState } from "react";
import { getJson } from "../api/client";

/** A long list from the server, a page at a time: the first page now, the next ones with `more()`. `total` is the
 * whole list's length (X-Total-Count). `setRows` and `setTotal` let a view drop a row it removed. */
export function usePages<T>(path: string, size: number) {
  const [rows, setRows] = useState<T[]>([]);
  const [total, setTotal] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const inFlight = useRef<AbortController | null>(null);

  const load = useCallback(async (offset: number) => {
    inFlight.current?.abort();
    const call = new AbortController();
    inFlight.current = call;
    setBusy(true);
    try {
      const page = await getJson<T[]>(`${path}?limit=${size}&offset=${offset}`, { signal: call.signal });
      setRows((shown) => (offset === 0 ? page.data : [...shown, ...page.data]));
      setTotal(page.total ?? offset + page.data.length);
      setError(null);
    } catch (failure) {
      if (!call.signal.aborted) setError(failure);
    } finally {
      if (!call.signal.aborted) setBusy(false);
    }
  }, [path, size]);

  useEffect(() => {
    void load(0);
    return () => inFlight.current?.abort();
  }, [load]);

  return { rows, total, busy, error, more: () => void load(rows.length), setRows, setTotal };
}
