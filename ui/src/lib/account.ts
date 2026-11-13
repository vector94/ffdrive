import { useCallback, useEffect, useState } from "react";
import { ApiError, getJson, onSignedOut, sendJson, type MeReply } from "../api/client";

export interface Account {
  me: MeReply | null | undefined; // who is signed in: null for no one, undefined until the server says
  error: unknown; // why the server could not say, while it cannot
  signedIn: (me: MeReply) => void;
  signOut: () => Promise<void>; // and back to the start page; fails, keeping both, if the server cannot hear it
}

/** Who is signed in. The server is asked at the start, again after each outage (`recoveries`), and every few seconds
 * while it cannot answer. Any 401 later, such as when the session ends or the account is removed, means no one. */
export function useAccount(recoveries: number): Account {
  const [me, setMe] = useState<MeReply | null | undefined>(undefined);
  const [error, setError] = useState<unknown>(undefined);
  const [tries, setTries] = useState(0);

  useEffect(() => {
    const stop = new AbortController();
    let again: ReturnType<typeof setTimeout> | undefined;
    getJson<MeReply>("/api/me", { signal: stop.signal }).then(
      (reply) => {
        if (stop.signal.aborted) return;
        setMe(reply.data);
        setError(undefined);
      },
      (failure: unknown) => {
        if (stop.signal.aborted) return;
        if (failure instanceof ApiError && failure.status === 401) {
          setMe(null);
          setError(undefined);
          return;
        }
        setError(failure);
        again = setTimeout(() => setTries((n) => n + 1), 5_000);
      },
    );
    return () => {
      stop.abort();
      clearTimeout(again);
    };
  }, [recoveries, tries]);

  useEffect(() => onSignedOut(() => setMe(null)), []);

  const signOut = useCallback(async () => {
    await sendJson<void>("POST", "/api/logout");
    // The next person on this tab starts at the start: not on this page, nor with a search's words in the address.
    // (A session that ends by itself keeps the address, so signing in again goes back to it.)
    history.replaceState(null, "", window.location.pathname + window.location.search);
    setMe(null);
  }, []);
  return { me, error, signedIn: setMe, signOut };
}
