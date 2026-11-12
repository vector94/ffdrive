import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

export interface Polled<T> {
  data: T | undefined; // the last answer, kept while a later call fails
  error: unknown; // the last call's failure; undefined once a call succeeds
  reload: () => void; // ask again now
}

/** Calls `load` now, then every `everyMs` while `active` is true. A call starts only after the last one ended, and
 * the call in flight is cancelled when the component goes away. While the page is hidden, such as in a background
 * tab, it waits, and asks again as soon as the page shows. */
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
    let running = false;
    const run = async () => {
      running = true;
      try {
        const data = await latest.current(stop.signal);
        if (!stop.signal.aborted) setState({ data, error: undefined });
      } catch (error) {
        if (!stop.signal.aborted) setState((last) => ({ data: last.data, error }));
      }
      running = false;
      if (active && !stop.signal.aborted && !document.hidden) timer = setTimeout(run, everyMs);
    };
    const shown = () => {
      if (active && !document.hidden && !running && !stop.signal.aborted) {
        clearTimeout(timer);
        void run();
      }
    };
    document.addEventListener("visibilitychange", shown);
    void run();
    return () => {
      stop.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", shown);
    };
  }, [everyMs, active, asked]);

  const reload = useCallback(() => setAsked((n) => n + 1), []);
  return { data: state.data, error: state.error, reload };
}
