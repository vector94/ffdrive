import { useMemo, useSyncExternalStore } from "react";

/** Where the page is, from the address's hash: #/ask (a conversation with the files), #/library (the default),
 * #/search (?q=<what to search for>),
 * #/storage, #/cleanup, #/export, #/users, #/settings, and a file in the library: #/library/<id>, at a time (?t=<seconds>), at a page
 * (?page=<n>) or compared with another version (?compare=<id>). */
export type Route =
  | { view: "ask" }
  | { view: "library" }
  | { view: "search"; q: string | null }
  | { view: "storage" }
  | { view: "cleanup" }
  | { view: "export" }
  | { view: "users" }
  | { view: "settings" }
  | { view: "item"; id: number; t: number | null; page: number | null; compare: number | null };

/** The views only an admin can open. The server refuses a user there anyway; the page says so first. */
export const ADMIN_VIEWS: ReadonlySet<Route["view"]> = new Set(["storage", "cleanup", "export", "users", "settings"]);

export function parseRoute(hash: string): Route {
  const [path, query = ""] = hash.replace(/^#/, "").split("?", 2);
  if (path === "/ask") return { view: "ask" };
  if (path === "/storage") return { view: "storage" };
  if (path === "/search") {
    const q = new URLSearchParams(query).get("q");
    return { view: "search", q: q?.trim() ? q : null };
  }
  if (path === "/cleanup") return { view: "cleanup" };
  if (path === "/export") return { view: "export" };
  if (path === "/users") return { view: "users" };
  if (path === "/settings") return { view: "settings" };
  const item = /^\/library\/(\d+)$/.exec(path);
  if (item) {
    const params = new URLSearchParams(query);
    const raw = params.get("t");
    const t = raw === null || raw.trim() === "" ? NaN : Number(raw);
    return {
      view: "item", id: Number(item[1]), t: Number.isFinite(t) && t >= 0 ? t : null,
      page: whole(params.get("page")), compare: whole(params.get("compare")),
    };
  }
  return { view: "library" };
}

/** A time for the address: rounded up to a tenth of a second, so it still falls inside the section starting then. */
export function timeParam(seconds: number): string {
  return String(Math.ceil(seconds * 10 - 1e-6) / 10);
}

/** A whole number from 1 up, or null. */
function whole(raw: string | null): number | null {
  return raw !== null && /^\d+$/.test(raw) && Number(raw) > 0 ? Number(raw) : null;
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
