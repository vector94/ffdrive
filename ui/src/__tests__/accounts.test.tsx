import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import App from "../App";
import { announceChange } from "../lib/changes";
import { serve, type Reply } from "./serve";

type Account = { name: string; role: "admin" | "user" };
const ADMIN: Account = { name: "Asif", role: "admin" };
const USER: Account = { name: "Bo", role: "user" };
const PASSWORD = "correct horse"; // everyone's, in these tests

const HEALTHY = {
  postgres: "ok", message: "The database is running.", search: "ok", search_message: "Search is running.",
  answers: "ok", answers_message: "Answers are available.", index_waiting: 0, meaning: "ok",
  meaning_message: "Search by meaning is on.",
};
const SAVINGS = {
  before_bytes: 1_044_000_000, after_bytes: 34_000_000, saved_bytes: 1_010_000_000, saved_share: 0.967,
  by_cause: { duplicate: 1_010_000_000 }, own_data_bytes: 0,
};
const recording = (id: number) => ({
  kind: "recording", id, name: `Talk ${id}.mp4`, path: `/talks/Talk ${id}.mp4`, size_before: 114_800_000,
  places: ["Team site"], duration_s: 1215, size_after: 346_000, partly_read_slides: 0,
});

/** What a user may ask for, as the plan's guard allows; any other route answers a user 403. */
const OPEN_TO_USERS = [
  /^GET \/api\/health$/, /^POST \/api\/login$/, /^POST \/api\/logout$/, /^GET \/api\/me$/,
  /^GET \/api\/items$/, /^GET \/api\/items\/\d+$/, /^GET \/api\/items\/\d+\/(audio|related)$/,
  /^GET \/api\/items\/\d+\/diff\/\d+$/, /^POST \/api\/(search|ask)$/, /^GET \/api\/questions\/[^/]+$/,
  /^GET \/api\/slides\/\d+\/image$/, /^GET \/api\/thumbnails\/[^/]+$/,
  /^GET \/api\/places$/, // opened to users by the controller's ruling, for Search's Place choice
];
const forAdmins = (calls: string[]) => calls.filter((call) => !OPEN_TO_USERS.some((open) => open.test(call)));

const STORED: Record<string, Reply> = {
  "GET /api/items": { body: [], total: 0 },
  "GET /api/jobs": { body: [] },
  "GET /api/savings": { body: SAVINGS },
  "GET /api/places": { body: [] },
  "GET /api/tree": { body: [] },
  "GET /api/duplicates": { body: [], total: 0 },
};

/** ffdrive's server, with nothing stored and `signedIn` signed in, or no one. Like the real one it answers 401 when no
 * one is signed in, and 403 when a user asks for an admin's route. `replies` answer first, by "METHOD /path". */
function server(signedIn: Account | null, replies: Record<string, Reply> = {}) {
  let me = signedIn;
  const fetch = serve((url, init) => {
    const call = `${init?.method ?? "GET"} ${url.pathname}`;
    if (call in replies) return replies[call];
    if (call === "GET /api/health") return { body: HEALTHY };
    if (call === "POST /api/login") {
      const { name, password } = JSON.parse(String(init?.body));
      const account = [ADMIN, USER].find((one) => one.name === name.trim());
      if (!account || password !== PASSWORD) return { status: 401, body: { detail: "wrong name or password" } };
      me = account;
      return { body: account };
    }
    if (call === "POST /api/logout") {
      me = null;
      return { status: 204, body: null };
    }
    if (!me) return { status: 401, body: { detail: "sign in first" } };
    if (call === "GET /api/me") return { body: me };
    if (me.role === "user" && forAdmins([call]).length) return { status: 403, body: { detail: "only an admin can do this" } };
    return STORED[call];
  });
  return {
    fetch,
    asked: () => fetch.mock.calls.map(([input, init]) =>
      `${init?.method ?? "GET"} ${new URL(String(input), "http://127.0.0.1").pathname}`),
    endSession: () => {
      me = null;
    },
  };
}

async function signIn(user: ReturnType<typeof userEvent.setup>, name: string, password: string) {
  await user.type(await screen.findByLabelText("Name"), name);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

test("with no one signed in, the app asks for a name and a password, and for nothing else", async () => {
  const { asked } = server(null);
  render(<App />);
  expect(await screen.findByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
  expect(screen.getByLabelText("Name")).toBeInTheDocument();
  expect(screen.getByLabelText("Password")).toHaveAttribute("type", "password");
  expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  expect(screen.getByText("uv run ffdrive add-user NAME --admin")).toBeInTheDocument(); // how the first admin is made
  expect(screen.queryByRole("navigation", { name: "Views" })).toBeNull();
  expect(new Set(asked())).toEqual(new Set(["GET /api/health", "GET /api/me"]));
});

test("signing in opens the app as that account, with the keyboard on the page's heading", async () => {
  const { fetch } = server(null);
  const user = userEvent.setup();
  render(<App />);
  await signIn(user, "Asif", PASSWORD);
  const heading = await screen.findByRole("heading", { level: 1, name: "Library" });
  expect(screen.getByRole("navigation", { name: "Views" })).toBeInTheDocument();
  await waitFor(() => expect(heading).toHaveFocus());
  const [, init] = fetch.mock.calls.find(([url]) => String(url) === "/api/login")!;
  expect(JSON.parse(String(init?.body))).toEqual({ name: "Asif", password: PASSWORD });
});

test("a wrong name or password says so, and stays on the sign-in page", async () => {
  server(null);
  const user = userEvent.setup();
  render(<App />);
  await signIn(user, "Asif", "wrong horse");
  expect(await screen.findByRole("alert")).toHaveTextContent("Wrong name or password.");
  expect(screen.getByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
  expect(screen.queryByRole("navigation", { name: "Views" })).toBeNull();
});

test("a sign-in the server cannot check gives the server's reason", async () => {
  const stopped = "cannot reach the database at 127.0.0.1:5433; start it with `docker compose up -d postgres`";
  server(null, { "POST /api/login": { status: 503, body: { detail: stopped } } });
  const user = userEvent.setup();
  render(<App />);
  await signIn(user, "Asif", PASSWORD);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("Cannot reach the database at 127.0.0.1:5433");
  expect(alert).not.toHaveTextContent("Wrong name or password.");
});

test("when the session ends, the next call returns to the sign-in page, and signing in goes back", async () => {
  const fake = server(ADMIN);
  const user = userEvent.setup();
  window.location.hash = "#/search";
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Search" });
  fake.endSession();
  act(() => announceChange()); // the savings in the top bar ask again, and hear 401
  const heading = await screen.findByRole("heading", { level: 1, name: "Sign in" });
  expect(screen.queryByRole("navigation", { name: "Views" })).toBeNull();
  await waitFor(() => expect(heading).toHaveFocus()); // a new page: the keyboard is on its heading, then one types
  await signIn(user, "Asif", PASSWORD);
  expect(await screen.findByRole("heading", { level: 1, name: "Search" })).toBeInTheDocument();
});

test("the top bar names who is signed in, with their role", async () => {
  server(USER);
  render(<App />);
  const bar = screen.getByRole("banner");
  await waitFor(() => expect(bar).toHaveTextContent("Signed in as Bo, user"));
  expect(within(bar).getByRole("button", { name: "Sign out" })).toBeInTheDocument();
});

test("Sign out ends the session and returns to the sign-in page", async () => {
  const { asked } = server(ADMIN);
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Sign out" }));
  expect(await screen.findByRole("heading", { level: 1, name: "Sign in" })).toBeInTheDocument();
  expect(asked()).toContain("POST /api/logout");
  expect(screen.getByRole("banner")).not.toHaveTextContent("Signed in as");
  expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
});

test("a sign-out the server cannot hear keeps you signed in, and says so", async () => {
  const { fetch } = server(ADMIN);
  const answer = fetch.getMockImplementation()!;
  fetch.mockImplementation(async (input, init) => {
    if (String(input) === "/api/logout") throw new TypeError("Failed to fetch");
    return answer(input, init);
  });
  const user = userEvent.setup();
  window.location.hash = "#/storage";
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Sign out" }));
  const bar = screen.getByRole("banner");
  expect(await within(bar).findByRole("alert")).toHaveTextContent("Still signed in. Cannot reach ffdrive's server");
  expect(bar).toHaveTextContent("Signed in as Asif, admin");
  expect(screen.getByRole("navigation", { name: "Views" })).toBeInTheDocument();
  expect(window.location.hash).toBe("#/storage"); // and still on the same page
});

test("an admin's menu has every view, Ask first, Users and then Settings last", async () => {
  server(ADMIN);
  render(<App />);
  const menu = await screen.findByRole("navigation", { name: "Views" });
  expect(within(menu).getAllByRole("link").map((link) => link.textContent))
    .toEqual(["Ask", "Library", "Search", "Storage", "Clean-up", "Users", "Settings"]);
  expect(within(menu).getByRole("link", { name: "Ask" })).toHaveAttribute("href", "#/ask");
  expect(within(menu).getByRole("link", { name: "Users" })).toHaveAttribute("href", "#/users");
  expect(within(menu).getByRole("link", { name: "Settings" })).toHaveAttribute("href", "#/settings");
});

test("a user's menu has Ask, Library and Search only", async () => {
  server(USER);
  render(<App />);
  const menu = await screen.findByRole("navigation", { name: "Views" });
  expect(within(menu).getAllByRole("link").map((link) => link.textContent)).toEqual(["Ask", "Library", "Search"]);
});

test.each([["#/storage", "Storage"], ["#/cleanup", "Clean-up"], ["#/users", "Users"], ["#/settings", "Settings"]])(
  "a user who opens %s is told only an admin can, and nothing an admin's is asked for", async (hash, title) => {
    const { asked } = server(USER);
    window.location.hash = hash;
    render(<App />);
    expect(await screen.findByText("Only an admin can open this page.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: title })).toBeInTheDocument();
    expect(forAdmins(asked())).toEqual([]);
  });

test("a user's Search has no clean export, which is an admin's, and asks for nothing an admin's", async () => {
  const { asked } = server(USER);
  window.location.hash = "#/search";
  render(<App />);
  expect(await screen.findByRole("heading", { level: 1, name: "Search" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Clean data for AI and analytics" })).not.toBeInTheDocument();
  expect(forAdmins(asked())).toEqual([]);
});

test("a user's app asks only for what a user may read, and its top bar has no savings or files in progress", async () => {
  const { asked } = server(USER, { "GET /api/items": { body: [recording(1)], total: 1 } });
  window.location.hash = "#/library"; // a user lands on Ask; the library is one click away
  render(<App />);
  expect(await screen.findByRole("link", { name: "Open Talk 1.mp4" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Scanned places/ })).toBeNull();
  act(() => announceChange());
  await waitFor(() => expect(asked().filter((call) => call === "GET /api/items")).toHaveLength(2));
  expect(forAdmins(asked())).toEqual([]);
});

test("while the server cannot say who is signed in, the page says why, and carries on once it can", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const stopped = "cannot reach the database at 127.0.0.1:5433; start it with `docker compose up -d postgres`";
  let up = false;
  serve((url) => {
    if (url.pathname === "/api/health") return { body: up ? HEALTHY : { ...HEALTHY, postgres: "down", message: stopped } };
    if (!up) return { status: 503, body: { detail: stopped } }; // the sessions are in the database too
    if (url.pathname === "/api/me") return { body: ADMIN };
    return STORED[`GET ${url.pathname}`];
  });
  render(<App />);
  expect(await screen.findByText("This page cannot be shown until ffdrive's server and database run.")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { level: 1, name: "Sign in" })).toBeNull(); // not known: not signed out
  up = true;
  await act(async () => {
    await vi.advanceTimersByTimeAsync(5_000); // the health light's next look
  });
  expect(await screen.findByRole("heading", { level: 1, name: "Library" })).toBeInTheDocument();
  expect(screen.getByRole("banner")).toHaveTextContent("Signed in as Asif, admin");
});

test("a user can narrow a search to a place, as an admin can", async () => {
  const place = { name: "Team site", root: "/team", kind: "shared_site", files: 2, bytes: 5_000, by_kind: {},
    empty: 0, unreadable: 0, flagged: [] };
  const { asked } = server(USER, { "GET /api/places": { body: [place] } });
  window.location.hash = "#/search";
  render(<App />);
  const choice = await screen.findByRole("combobox", { name: "Place" });
  expect(within(choice).getByRole("option", { name: "Team site" })).toBeInTheDocument();
  expect(asked()).toContain("GET /api/places");
  expect(forAdmins(asked())).toEqual([]);
});

test("signing out starts the next person at the start, not on the last page or with its search's words", async () => {
  server(ADMIN, { "POST /api/search": { body: { hits: [], steps: [], trace_id: "s1" } } });
  const user = userEvent.setup();
  window.location.hash = "#/search?q=salary%20review";
  render(<App />);
  expect(await screen.findByDisplayValue("salary review")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Sign out" }));
  const heading = await screen.findByRole("heading", { level: 1, name: "Sign in" });
  expect(window.location.hash).toBe("");
  await waitFor(() => expect(heading).toHaveFocus()); // a new page: the keyboard is on its heading, then one types
  await signIn(user, "Bo", PASSWORD);
  expect(await screen.findByRole("heading", { level: 1, name: "Ask" })).toBeInTheDocument(); // a user's start
  expect(screen.queryByDisplayValue("salary review")).toBeNull();
});
