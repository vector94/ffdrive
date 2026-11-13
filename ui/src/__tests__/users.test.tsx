import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import App from "../App";
import { UsersView } from "../views/UsersView";
import { serve, type Reply } from "./serve";

const ME = { name: "Asif", role: "admin" } as const;
const ASIF = { name: "Asif", role: "admin", created_at: "2026-11-12T08:00:00Z" };
const ANN = { name: "Ann Lee", role: "user", created_at: "2026-11-13T09:30:00Z" };
const BO = { name: "Bo", role: "user", created_at: "2026-11-13T10:00:00Z" };

/** The server's accounts, which change as they are added and removed. `replies` answer first, by "METHOD /path". */
function accounts(replies: Record<string, Reply> = {}) {
  let users = [ANN, ASIF, BO];
  return serve((url, init) => {
    const call = `${init?.method ?? "GET"} ${url.pathname}`;
    if (call in replies) return replies[call];
    if (call === "GET /api/users") return { body: users };
    if (call === "POST /api/users") {
      const { name, role } = JSON.parse(String(init?.body));
      const added = { name, role, created_at: "2026-11-13T12:00:00Z" };
      users = [...users, added].sort((a, b) => a.name.localeCompare(b.name));
      return { status: 201, body: added };
    }
    const one = /^\/api\/users\/([^/]+)(\/password)?$/.exec(url.pathname);
    if (one && call.startsWith("DELETE ")) users = users.filter((user) => user.name !== decodeURIComponent(one[1]));
    if (one) return { status: 204, body: null };
    return undefined;
  });
}

const sent = (fetch: ReturnType<typeof serve>, method: string) =>
  fetch.mock.calls.filter(([, init]) => init?.method === method)
    .map(([url, init]) => [String(url), init?.body === undefined ? undefined : JSON.parse(String(init.body))]);

test("the accounts are listed with their role and the day each was added; yours says so", async () => {
  accounts();
  render(<UsersView me={ME} />);
  const [, ...rows] = await screen.findAllByRole("row");
  expect(rows.map((row) => within(row).getAllByRole("rowheader").concat(within(row).getAllByRole("cell"))
    .slice(0, 3).map((cell) => cell.textContent)))
    .toEqual([["Ann Lee", "User", "13 Nov 2026"], ["Asif (you)", "Admin", "12 Nov 2026"], ["Bo", "User", "13 Nov 2026"]]);
});

test("adding a user sends the name, password and role, says so, and lists them", async () => {
  const fetch = accounts();
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await screen.findByRole("rowheader", { name: "Bo" });
  const form = screen.getByRole("region", { name: "Add a user" });
  expect(within(form).getByRole("combobox", { name: "Role" })).toHaveValue("user"); // the least, unless chosen
  await user.type(within(form).getByLabelText("Name"), "Cy");
  await user.type(within(form).getByLabelText("Password"), "long enough");
  await user.selectOptions(within(form).getByRole("combobox", { name: "Role" }), "admin");
  await user.click(within(form).getByRole("button", { name: "Add user" }));
  expect(await within(form).findByRole("status")).toHaveTextContent("Added Cy as an admin.");
  expect(sent(fetch, "POST")).toEqual([["/api/users", { name: "Cy", password: "long enough", role: "admin" }]]);
  expect(await screen.findByRole("rowheader", { name: "Cy" })).toBeInTheDocument();
  expect(within(form).getByLabelText("Name")).toHaveValue(""); // ready for the next one
  expect(within(form).getByLabelText("Password")).toHaveValue("");
});

test("an account the server refuses gives its reason, and keeps what was typed", async () => {
  accounts({ "POST /api/users": { status: 409, body: { detail: "a user called Bo already exists" } } });
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  const form = screen.getByRole("region", { name: "Add a user" });
  await user.type(within(form).getByLabelText("Name"), "Bo");
  await user.type(within(form).getByLabelText("Password"), "long enough");
  await user.click(within(form).getByRole("button", { name: "Add user" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("A user called Bo already exists");
  expect(within(form).getByLabelText("Name")).toHaveValue("Bo");
});

test("a short password is refused with the server's reason", async () => {
  accounts({ "POST /api/users": { status: 422, body: { detail: "a password needs at least 8 characters" } } });
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  const form = screen.getByRole("region", { name: "Add a user" });
  expect(within(form).getByText("At least 8 characters.")).toBeInTheDocument();
  await user.type(within(form).getByLabelText("Name"), "Cy");
  await user.type(within(form).getByLabelText("Password"), "short");
  await user.click(within(form).getByRole("button", { name: "Add user" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("A password needs at least 8 characters");
});

test("removing a user asks first, and Keep changes nothing", async () => {
  const fetch = accounts();
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await user.click(await screen.findByRole("button", { name: "Remove Bo" }));
  expect(screen.getByText("Remove Bo? Bo is signed out at once and can no longer sign in.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Keep" }));
  expect(screen.queryByText(/Remove Bo\?/)).toBeNull();
  expect(screen.getByRole("button", { name: "Remove Bo" })).toHaveFocus(); // back where the question started
  expect(sent(fetch, "DELETE")).toEqual([]);
});

test("removing a user, once confirmed, takes them off the list", async () => {
  const fetch = accounts();
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await user.click(await screen.findByRole("button", { name: "Remove Ann Lee" }));
  await user.click(screen.getByRole("button", { name: "Remove account" }));
  const said = await screen.findByText("Removed Ann Lee.");
  expect(said).toHaveFocus(); // the keyboard stays by the list
  expect(sent(fetch, "DELETE")).toEqual([["/api/users/Ann%20Lee", undefined]]);
  await waitFor(() => expect(screen.queryByRole("rowheader", { name: "Ann Lee" })).toBeNull());
});

test("a removal the server refuses says why, in the question", async () => {
  accounts({ "DELETE /api/users/Bo": { status: 404, body: { detail: "no user called Bo" } } });
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await user.click(await screen.findByRole("button", { name: "Remove Bo" }));
  await user.click(screen.getByRole("button", { name: "Remove account" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("No user called Bo");
});

test("your own account has no Remove, so there is always an admin", async () => {
  accounts();
  render(<UsersView me={ME} />);
  const mine = (await screen.findByRole("rowheader", { name: "Asif (you)" })).closest("tr")!;
  expect(within(mine).queryByRole("button", { name: /^Remove/ })).toBeNull();
  expect(within(mine).getByRole("button", { name: "Set password for Asif" })).toBeInTheDocument();
});

test("setting a new password sends it, and says it is done", async () => {
  const fetch = accounts();
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await user.click(await screen.findByRole("button", { name: "Set password for Bo" }));
  await user.type(screen.getByLabelText("New password for Bo"), "a new one!");
  await user.click(screen.getByRole("button", { name: "Save password" }));
  expect(await screen.findByText("New password saved for Bo, who signs in again with it.")).toHaveFocus();
  expect(sent(fetch, "PUT")).toEqual([["/api/users/Bo/password", { password: "a new one!" }]]);
  expect(screen.queryByLabelText("New password for Bo")).toBeNull();
});

test("a new password the server refuses says why, and Cancel puts it away", async () => {
  accounts({ "PUT /api/users/Bo/password": { status: 422, body: { detail: "a password needs at least 8 characters" } } });
  const user = userEvent.setup();
  render(<UsersView me={ME} />);
  await user.click(await screen.findByRole("button", { name: "Set password for Bo" }));
  await user.type(screen.getByLabelText("New password for Bo"), "short");
  await user.click(screen.getByRole("button", { name: "Save password" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("A password needs at least 8 characters");
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByLabelText("New password for Bo")).toBeNull();
  expect(screen.getByRole("button", { name: "Set password for Bo" })).toHaveFocus();
});

test("an admin opens the Users page from the menu", async () => {
  serve((url) => {
    const replies: Record<string, Reply> = {
      "/api/me": { body: ME }, "/api/health": { body: { postgres: "ok", message: "The database is running." } },
      "/api/users": { body: [ANN, ASIF, BO] }, "/api/jobs": { body: [] }, "/api/items": { body: [], total: 0 },
    };
    return replies[url.pathname];
  });
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("link", { name: "Users" }));
  expect(await screen.findByRole("heading", { level: 1, name: "Users" })).toBeInTheDocument();
  expect(await screen.findByRole("rowheader", { name: "Bo" })).toBeInTheDocument();
});
