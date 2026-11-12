import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

export interface Polled<T> {
  data: T | undefined; // the last answer, kept while a later call fails
  error: unknown; // the last call's failure; undefined once a call succeeds
  reload: () => void; // ask again now
}

/** Calls `load` now, then every `everyMs` while `active` is true. A call starts only after the last one ended, and
 * the call in flight is cancelled when the component goes away. */
export function usePolling<T>(load: (signal: AbortSignal) => Promise<T>, everyMs: number, active = true): Polled<T> {
  const [state, setState] = useState<{ data?: T; error?: unknown }>({});
  const [asked, setAsked] = useState(0);
  const latest = useRef(load);
  useLayoutEffect(() => {
    latest.current = load;
  });

  useEffect(() => {
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const run = async () => {
      try {
        const data = await latest.current(stop.signal);
        if (!stop.signal.aborted) setState({ data, error: undefined });
      } catch (error) {
        if (!stop.signal.aborted) setState((last) => ({ data: last.data, error }));
      }
      if (active && !stop.signal.aborted) timer = setTimeout(run, everyMs);
    };
    void run();
    return () => {
      stop.abort();
      clearTimeout(timer);
    };
  }, [everyMs, active, asked]);

  const reload = useCallback(() => setAsked((n) => n + 1), []);
  return { data: state.data, error: state.error, reload };
}
