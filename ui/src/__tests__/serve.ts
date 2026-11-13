import { vi } from "vitest";

export type Reply = { status?: number; body: unknown; total?: number };
export type Route = (url: URL, init?: RequestInit) => Reply | undefined;

/** Answers the page's calls to the server from `route`; an unknown address gets 404. Returns the mocked fetch. */
export function serve(route: Route) {
  const fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const reply = route(new URL(String(input), "http://127.0.0.1"), init) ?? { status: 404, body: { detail: "Not Found" } };
    const headers: Record<string, string> = { "Content-Type": "application/json" };
    if (reply.total !== undefined) headers["X-Total-Count"] = String(reply.total);
    const status = reply.status ?? 200;
    return new Response(status === 204 ? null : JSON.stringify(reply.body), { status, headers }); // 204 has no body
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

/** The innermost element whose whole text is `text`, wherever the markup splits it. */
export const exactly = (text: string) => (_: string, element: Element | null) =>
  element?.textContent === text && Array.from(element.children).every((child) => child.textContent !== text);
