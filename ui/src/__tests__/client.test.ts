import { expect, test, vi } from "vitest";
import { getJson, onSignedOut, sendForm, sendJson } from "../api/client";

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
    method: "POST", body: JSON.stringify({ path: "/talks" }),
    headers: { "Content-Type": "application/json", "X-Ffdrive": "1" },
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

test("every request says it comes from ffdrive's own page, which a page elsewhere cannot", async () => {
  const fetch = vi.fn(async (_path: string, _init?: RequestInit) => json({}));
  vi.stubGlobal("fetch", fetch);
  await getJson("/api/health");
  await sendJson("POST", "/api/cleanup/propose");
  await sendJson("PUT", "/api/users/Bo/password", { password: "battery staple" });
  await sendForm("/api/upload", new FormData());
  expect(fetch.mock.calls.map(([, init]) => new Headers(init?.headers).get("X-Ffdrive"))).toEqual(["1", "1", "1", "1"]);
});

test("a reply with no content, such as signing out, is undefined", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(null, { status: 204 })));
  expect(await sendJson("POST", "/api/logout")).toBeUndefined();
});

test("a 401 tells the page that no one is signed in", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "sign in first" }, { status: 401 })));
  const signedOut = vi.fn();
  const stop = onSignedOut(signedOut);
  await expect(getJson("/api/items")).rejects.toMatchObject({ status: 401, message: "sign in first" });
  expect(signedOut).toHaveBeenCalledTimes(1);
  stop();
  await expect(sendJson("DELETE", "/api/items/1")).rejects.toMatchObject({ status: 401 });
  expect(signedOut).toHaveBeenCalledTimes(1); // no longer listening
});

test("a refusal for a role signs no one out", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "only an admin can do this" }, { status: 403 })));
  const signedOut = vi.fn();
  const stop = onSignedOut(signedOut);
  await expect(getJson("/api/places")).rejects.toMatchObject({ status: 403, message: "only an admin can do this" });
  expect(signedOut).not.toHaveBeenCalled();
  stop();
});
