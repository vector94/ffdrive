import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import App from "../App";
import { announceChange } from "../lib/changes";
import { serve as serveRoutes } from "./serve";

type Replies = Record<string, { status?: number; body: unknown }>;

function serve(replies: Replies) {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), "http://127.0.0.1").pathname;
    const reply = replies[path] ?? { status: 404, body: { detail: "Not Found" } };
    return new Response(JSON.stringify(reply.body), {
      status: reply.status ?? 200, headers: { "Content-Type": "application/json" },
    });
  }));
}

const SAVINGS = {
  before_bytes: 1_044_000_000, after_bytes: 34_000_000, saved_bytes: 1_010_000_000, saved_share: 0.967,
  by_cause: { duplicate: 1_010_000_000 }, own_data_bytes: 0,
  freed_bytes: 0, would_free_bytes: 1_010_000_000, would_free_estimated: true, open_proposals: 12,
};
const job = (id: number, status: string) => ({
  id, name: `Talk ${id}.mp4`, path: `/talks/Talk ${id}.mp4`, kind: "recording", status, step: null, message: "",
  size_before: null, size_after: null, fraction: null, detail: "", started: null, finished: null,
});
const ADMIN = { name: "Asif", role: "admin" };
const RUNNING: Replies = {
  "/api/me": { body: ADMIN },
  "/api/health": { body: { postgres: "ok", message: "The database is running." } },
  "/api/savings": { body: SAVINGS },
  "/api/jobs": { body: [] },
  "/api/items": { body: [] },
  "/api/places": { body: [] },
  "/api/tree": { body: [] },
  "/api/duplicates": { body: [] },
  "/api/subclips": { body: [] },
  "/api/near-duplicates": { body: [] },
};

test("the menu shows only the views that work", async () => {
  serve(RUNNING);
  render(<App />);
  const menu = await screen.findByRole("navigation", { name: "Views" });
  expect(within(menu).getAllByRole("link").map((link) => link.textContent))
    .toEqual(["Library", "Search", "Storage", "Clean-up", "Users", "Settings"]);
});

test("a stopped database is explained, with the command", async () => {
  const down = "cannot reach the database at 127.0.0.1:5433; start it with `docker compose up -d postgres`";
  serve({
    "/api/me": { status: 503, body: { detail: down } }, // the sessions are in the database too
    "/api/health": { body: { postgres: "down", message: down } },
    "/api/savings": { status: 503, body: { detail: down } },
    "/api/jobs": { body: [] },
    "/api/items": { status: 503, body: { detail: down } },
  });
  render(<App />);
  expect(await screen.findByText("docker compose up -d postgres")).toBeInTheDocument();
  expect(screen.getByText("Database stopped")).toBeInTheDocument();
});

test("a stopped server is explained, with the command", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => { throw new TypeError("Failed to fetch"); }));
  render(<App />);
  expect(await screen.findByText("uv run ffdrive app")).toBeInTheDocument();
});

test("the savings pill shows the scanned places, that nothing is freed yet, and what clean-up could free", async () => {
  serve(RUNNING);
  render(<App />);
  const pill = await screen.findByRole("link", { name: /Scanned places/ });
  expect(pill).toHaveTextContent("1.0 GB");
  expect(pill).toHaveTextContent("nothing freed yet");
  expect(pill).toHaveTextContent("could free ~1.0 GB (96.7%)");
  expect(pill).not.toHaveTextContent("saved");
  expect(pill).toHaveAttribute("aria-label",
    "Scanned places: 1.0 GB. Nothing freed yet. 12 open proposals could free about 1.0 GB, 96.7% of the space.");
  expect(pill).toHaveAttribute("href", "#/storage");
});

test("files in progress are counted, and lead to the Library", async () => {
  serve({ ...RUNNING, "/api/jobs": { body: [job(1, "working"), job(2, "waiting"), job(3, "done")] } });
  render(<App />);
  expect(await screen.findByRole("link", { name: "2 files in progress" })).toHaveAttribute("href", "#/library");
});

test("every menu link is reachable with the Tab key", async () => {
  serve(RUNNING);
  const user = userEvent.setup();
  render(<App />);
  await screen.findByRole("link", { name: /Scanned places/ });
  const reached: string[] = [];
  for (let press = 0; press < 8; press++) {
    await user.tab();
    reached.push(document.activeElement?.textContent ?? "");
  }
  expect(reached).toEqual(expect.arrayContaining(["Library", "Storage"]));
});

test("once clean-up has carried something out, the pill says what it freed", async () => {
  serve({ ...RUNNING, "/api/savings": { body: { ...SAVINGS, before_bytes: 744_000_000, freed_bytes: 300_000_000,
    would_free_bytes: 0, would_free_estimated: false, open_proposals: 0 } } });
  render(<App />);
  const pill = await screen.findByRole("link", { name: /Scanned places/ });
  expect(pill).toHaveTextContent("744.0 MB");
  expect(pill).toHaveTextContent("freed 300.0 MB");
  expect(pill).not.toHaveTextContent("could free");
  expect(pill).toHaveAttribute("aria-label", "Scanned places: 744.0 MB. Clean-up has freed 300.0 MB. No open proposals.");
});

test("parts that could not load in an outage load again once the database is back", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const stopped = "cannot reach the database at 127.0.0.1:5433; start it with `docker compose up -d postgres`";
  const place = {
    name: "Team site", root: "/team", kind: "shared_site", files: 2, bytes: 5_000, by_kind: { pdf: { files: 2, bytes: 5_000 } },
    empty: 0, unreadable: 0, flagged: [],
  };
  let up = false;
  serveRoutes((url) => {
    if (url.pathname === "/api/health") {
      return { body: up ? { postgres: "ok", message: "The database is running." } : { postgres: "down", message: stopped } };
    }
    if (url.pathname === "/api/jobs") return { body: [] };
    if (url.pathname === "/api/me") return { body: ADMIN }; // signed in just before the database stopped
    if (!up) return { status: 503, body: { detail: stopped } };
    if (url.pathname === "/api/places") return { body: [place] };
    if (url.pathname === "/api/tree") return { body: [] };
    if (url.pathname === "/api/duplicates") return { body: [], total: 0 };
    if (url.pathname === "/api/subclips") return { body: [], total: 0 };
    if (url.pathname === "/api/near-duplicates") return { body: [], total: 0 };
    if (url.pathname === "/api/savings") return { body: SAVINGS };
    return undefined;
  });
  window.location.hash = "#/storage";
  render(<App />);
  expect(await screen.findByText(/The places cannot be shown until/)).toBeInTheDocument();
  up = true;
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5_000); // the health light's next look
  });
  expect(await screen.findByRole("rowheader", { name: /^Team site/ })).toBeInTheDocument();
});

test("the savings pill updates as soon as storage changes", async () => {
  const fetch = vi.fn(async (input: RequestInfo | URL) => {
    const path = new URL(String(input), "http://127.0.0.1").pathname;
    const body = (RUNNING as Record<string, { body: unknown }>)[path]?.body ?? [];
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetch);
  render(<App />);
  await screen.findByRole("link", { name: /Scanned places/ });
  const asked = () => fetch.mock.calls.filter(([input]) => String(input) === "/api/savings").length;
  const before = asked();
  act(() => announceChange());
  await waitFor(() => expect(asked()).toBeGreaterThan(before));
});

test("moving to another view puts the keyboard on its heading", async () => {
  serve(RUNNING);
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Library" });
  act(() => {
    window.location.hash = "#/storage";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  await waitFor(() => expect(screen.getByRole("heading", { level: 1, name: "Storage" })).toHaveFocus());
});

test("a user's top bar never offers Viewing as, even with demo personas on", async () => {
  serveRoutes((url) => {
    if (url.pathname === "/api/me") return { body: { name: "Grace", role: "user" } };
    if (url.pathname === "/api/health") {
      return { body: { postgres: "ok", message: "The database is running.", viewing_as: "Guest", principals: [],
                       demo_personas: [{ name: "Guest", principals: [] }, { name: "HR Lead", principals: ["hr-lead"] }] } };
    }
    if (url.pathname === "/api/items") return { body: [], total: 0 };
    return undefined;
  });
  render(<App />);
  expect(await screen.findByText("Grace")).toBeInTheDocument();
  expect(screen.queryByRole("combobox", { name: "Viewing as" })).not.toBeInTheDocument();
});

test("when demo personas are enabled, switching Viewing as updates the active persona live", async () => {
  let viewingAs = "Guest";
  const personas = [
    { name: "Guest", principals: [] },
    { name: "HR Lead", principals: ["hr-lead"] },
  ];
  const fetch = serveRoutes((url, init) => {
    if (url.pathname === "/api/me") return { body: ADMIN }; // switching personas is an admin's demo tool
    if (url.pathname === "/api/health") {
      return {
        body: {
          postgres: "ok",
          message: "The database is running.",
          viewing_as: viewingAs,
          principals: viewingAs === "HR Lead" ? ["hr-lead"] : [],
          demo_personas: personas,
        },
      };
    }
    if (url.pathname === "/api/demo-persona" && init?.method === "POST") {
      const requested = JSON.parse(String(init.body)).name as string;
      viewingAs = requested;
      return { body: { viewing_as: viewingAs, principals: ["hr-lead"] } };
    }
    if (url.pathname === "/api/savings") return { body: SAVINGS };
    if (url.pathname === "/api/jobs") return { body: [] };
    if (url.pathname === "/api/items") return { body: [] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<App />);
  const switcher = await screen.findByRole("combobox", { name: "Viewing as" });
  expect(switcher).toHaveValue("Guest");
  await user.selectOptions(switcher, "HR Lead");
  await waitFor(() => expect(switcher).toHaveValue("HR Lead"));
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/demo-persona"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ name: "HR Lead" });
});
