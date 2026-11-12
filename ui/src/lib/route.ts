import { useMemo, useSyncExternalStore } from "react";

/** Where the page is, from the address's hash: #/library (the default), #/library/<id>?t=<seconds>, #/storage,
 * #/cleanup. */
export type Route = { view: "library" } | { view: "storage" } | { view: "cleanup" }
  | { view: "item"; id: number; t: number | null };

export function parseRoute(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#/, "").split("?", 2);
  if (path === "/storage") return { view: "storage" };
  if (path === "/cleanup") return { view: "cleanup" };
  const item = /^\/library\/(\d+)$/.exec(path);
  if (item) {
    const raw = new URLSearchParams(query).get("t");
    const t = raw === null || raw.trim() === "" ? NaN : Number(raw);
    return { view: "item", id: Number(item[1]), t: Number.isFinite(t) && t >= 0 ? t : null };
  }
  return { view: "library" };
}

function subscribe(changed: () => void): () => void {
  window.addEventListener("hashchange", changed);
  return () => window.removeEventListener("hashchange", changed);
}

/** The current route, updated when the hash changes. */
export function useRoute(): Route {
  const hash = useSyncExternalStore(subscribe, () => window.location.hash);
  return useMemo(() => parseRoute(hash), [hash]);
}
