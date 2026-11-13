import { expect, test, vi } from "vitest";
import { getJson, sendForm, sendJson } from "../api/client";

const json = (body: unknown, init: ResponseInit = {}) =>
  new Response(JSON.stringify(body), { ...init, headers: { "Content-Type": "application/json", ...init.headers } });

test("a page of a long list carries the whole list's length", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json([1], { headers: { "X-Total-Count": "60" } })));
  expect(await getJson<number[]>("/api/items?limit=1")).toEqual({ data: [1], total: 60 });
});

test("a reply that is not a page has no total", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ postgres: "ok" })));
  expect(await getJson("/api/health")).toEqual({ data: { postgres: "ok" }, total: null });
});

test("a failure carries the server's own message", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "the folder lies inside Team site" }, { status: 409 })));
  await expect(getJson("/api/places")).rejects.toMatchObject({ status: 409, message: "the folder lies inside Team site" });
});

test("a server that cannot be reached fails with status 0", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
  await expect(getJson("/api/health")).rejects.toMatchObject({ status: 0 });
});

test("sending JSON posts the body and returns the reply", async () => {
  const fetch = vi.fn(async () => json({ queued: ["Talk.mp4"], skipped: [] }));
  vi.stubGlobal("fetch", fetch);
  expect(await sendJson("POST", "/api/add", { path: "/talks" })).toEqual({ queued: ["Talk.mp4"], skipped: [] });
  expect(fetch).toHaveBeenCalledWith("/api/add", expect.objectContaining({
    method: "POST", body: JSON.stringify({ path: "/talks" }), headers: { "Content-Type": "application/json" },
  }));
});

test("sending a form posts the files as they are", async () => {
  const fetch = vi.fn(async () => json({ queued: ["Talk.mp4"] }));
  vi.stubGlobal("fetch", fetch);
  const form = new FormData();
  form.append("files", new Blob(["x"]), "Talk.mp4");
  expect(await sendForm("/api/upload", form)).toEqual({ queued: ["Talk.mp4"] });
  expect(fetch).toHaveBeenCalledWith("/api/upload", expect.objectContaining({ method: "POST", body: form }));
});
