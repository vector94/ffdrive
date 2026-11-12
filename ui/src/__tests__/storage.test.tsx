import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { StorageView } from "../views/StorageView";
import { exactly, serve, type Reply, type Route } from "./serve";

const NOTHING_SCANNED = {
  before_bytes: 0, after_bytes: 0, saved_bytes: 0, saved_share: 0, by_cause: { duplicates: 0, "smaller versions": 0 },
  own_data_bytes: 0,
};

/** The storage API with nothing scanned, except for the replies given. */
function storage(replies: Record<string, Reply> = {}): Route {
  const base: Record<string, Reply> = {
    "/api/places": { body: [] },
    "/api/duplicates": { body: [], total: 0 },
    "/api/savings": { body: NOTHING_SCANNED },
  };
  return (url) => replies[url.pathname] ?? base[url.pathname];
}

const TEAM = {
  name: "Team site", root: "/shares/team", kind: "shared_site", files: 1204, bytes: 3_400_000_000,
  by_kind: { recording: { files: 4, bytes: 3_000_000_000 }, pdf: { files: 1200, bytes: 400_000_000 } },
  empty: 1, unreadable: 1,
  flagged: [
    { path: "/shares/team/notes.txt", state: "empty", note: null },
    { path: "/shares/team/locked.pdf", state: "unreadable", note: "password protected" },
  ],
};
const SCANNED = {
  place_id: 1, place_name: "Team site", root: "/shares/team", files: 1204, new: 1204, changed: 0, removed: 0, empty: 1, unreadable: 1,
  total_bytes: 3_400_000_000, by_kind: TEAM.by_kind,
  unopened_folders: [{ path: "/shares/team/HR", reason: "permission denied" }],
};
const group = (n: number) => ({
  content_id: n, sha256: `sha-${n}`, size_bytes: 1_200_000, extra_bytes: 1_200_000,
  keep: { place_name: "Team site", place_kind: "shared_site", path: `/team/Deck ${n}.pdf` },
  copies: [
    { place_name: "Team site", place_kind: "shared_site", path: `/team/Deck ${n}.pdf`, keep: true },
    { place_name: "Home drive", place_kind: "personal_drive", path: `/home/Deck ${n} (1).pdf`, keep: false },
  ],
});

async function scanFolder(path: string, name: string) {
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("Folder to scan"), path);
  await user.type(screen.getByLabelText("Name of the place"), name);
  await user.click(screen.getByRole("button", { name: "Scan" }));
}

test("the page says scanning never moves or deletes anything", () => {
  serve(storage());
  render(<StorageView />);
  expect(screen.getByText("Scanning only reads files. Nothing is moved or deleted.")).toBeInTheDocument();
});

test("a scan that overlaps a place shows the server's message", async () => {
  const refusal = "the folder lies inside Team site, which is scanned already";
  serve((url, init) => (url.pathname === "/api/scan" ? { status: 409, body: { detail: refusal } } : storage()(url, init)));
  render(<StorageView />);
  await scanFolder("/shares/team/projects", "Projects");
  expect(await screen.findByRole("alert")).toHaveTextContent("The folder lies inside Team site, which is scanned already");
});

test("empty, unreadable and unopened items are called out with their reasons", async () => {
  const fetch = serve((url, init) =>
    url.pathname === "/api/scan" ? { body: SCANNED } : storage({ "/api/places": { body: [TEAM] } })(url, init));
  render(<StorageView />);
  await scanFolder("/shares/team", "Team site");
  const result = await screen.findByRole("region", { name: "Last scan" });
  expect(within(result).getByText(exactly("Team site: 1,204 files, 3.4 GB (new 1,204, changed 0, removed 0)")))
    .toBeInTheDocument();
  expect(within(result).getByText(exactly("notes.txt: empty (0 B)"))).toBeInTheDocument(); // within the place
  expect(within(result).getByText(exactly("locked.pdf: password protected"))).toBeInTheDocument();
  expect(within(result).getByText(exactly("HR: permission denied"))).toBeInTheDocument();
  const scan = fetch.mock.calls.find(([input]) => String(input) === "/api/scan")!;
  expect(JSON.parse(String(scan[1]?.body))).toEqual({ path: "/shares/team", name: "Team site" }); // kind as before
});

test("the kind bar has a text legend, not only colours", async () => {
  serve(storage({ "/api/places": { body: [TEAM] } }));
  render(<StorageView />);
  const row = (await screen.findByRole("rowheader", { name: /^Team site/ })).closest("tr")!;
  expect(within(row).getByText("Shared site")).toBeInTheDocument();
  expect(within(row).getByText(exactly("Recordings 3.0 GB"))).toBeInTheDocument();
  expect(within(row).getByText(exactly("PDFs 400.0 MB"))).toBeInTheDocument();
});

test("duplicates come 25 at a time", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname !== "/api/duplicates") return storage()(url, init);
    const offset = Number(url.searchParams.get("offset"));
    return { body: Array.from({ length: Math.min(25, 60 - offset) }, (_, i) => group(offset + i)), total: 60 };
  });
  const user = userEvent.setup();
  render(<StorageView />);
  expect(await screen.findByText("25 of 60 groups")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("50 of 60 groups")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("/api/duplicates?limit=25&offset=25", expect.anything());
});

test("a group shows its size and extra space, and the kept copy first", async () => {
  serve(storage({ "/api/duplicates": { body: [group(1)], total: 1 } }));
  render(<StorageView />);
  const card = (await screen.findByRole("heading", { name: "Deck 1.pdf" })).closest("li")!;
  expect(within(card).getByText(exactly("2 copies of 1.2 MB, 1.2 MB extra"))).toBeInTheDocument();
  const [kept, other] = within(within(card).getByRole("list")).getAllByRole("listitem");
  expect(kept).toHaveTextContent("Kept");
  expect(kept).toHaveTextContent("/team/Deck 1.pdf");
  expect(other).not.toHaveTextContent("Kept");
  expect(other).toHaveTextContent("/home/Deck 1 (1).pdf");
  expect(screen.getByText("1 group")).toBeInTheDocument(); // all shown: no "1 of 1"
});

test("the two scenarios use the report's numbers", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1000, after_bytes: 220, saved_bytes: 780, saved_share: 0.78,
        by_cause: { duplicates: 300, "smaller versions": 500 }, own_data_bytes: 20,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("Only remove duplicates: frees 300.0 B (30.0%)"))).toBeInTheDocument();
  expect(screen.getByText(exactly("Also replace recordings and PDFs with their smaller versions: frees 800.0 B (80.0%)")))
    .toBeInTheDocument(); // more clean-up never frees less
  expect(screen.getByText(/includes Slimstore's own data/)).toHaveTextContent("20.0 B");
});

test("when Slimstore's own data outweighs what clean-up frees, nothing is called saved", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1_504_078, after_bytes: 1_755_391, saved_bytes: -251_313, saved_share: -0.167,
        by_cause: { duplicates: 2_639, "smaller versions": 0 }, own_data_bytes: 253_952,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("No space saved yet: 251.3 KB more than before"))).toBeInTheDocument();
  expect(screen.getByText(exactly("Only remove duplicates: frees 2.6 KB (0.2%)"))).toBeInTheDocument();
  expect(screen.getByText(exactly("Also replace recordings and PDFs with their smaller versions: frees 2.6 KB (0.2%). "
    + "No recording or PDF in these places has a smaller version yet."))).toBeInTheDocument(); // not a copy of the line above
});

test("the places table says which folder each place is", async () => {
  serve(storage({ "/api/places": { body: [TEAM] } }));
  render(<StorageView />);
  const row = (await screen.findByRole("rowheader", { name: /Team site/ })).closest("tr")!;
  expect(within(row).getByText("/shares/team")).toBeInTheDocument();
});

test("duplicate copies show their path within their place", async () => {
  const home = { ...TEAM, name: "Home drive", root: "/home", kind: "personal_drive", flagged: [] };
  serve(storage({
    "/api/places": { body: [home, { ...TEAM, root: "/team" }] },
    "/api/duplicates": { body: [group(1)], total: 1 },
  }));
  render(<StorageView />);
  const card = (await screen.findByRole("heading", { name: "Deck 1.pdf" })).closest("li")!;
  await waitFor(() => expect(within(card).getAllByText("Deck 1.pdf")).toHaveLength(2)); // the heading and the kept copy
  expect(within(card).getByText("Deck 1 (1).pdf")).toBeInTheDocument();
  expect(within(card).getByText("Deck 1 (1).pdf").closest("[title]")).toHaveAttribute("title", "/home/Deck 1 (1).pdf");
});

test("a scan's callouts can show every file", async () => {
  const many = Array.from({ length: 25 }, (_, i) => ({ path: `/shares/team/empty ${i + 1}.txt`, state: "empty", note: null }));
  serve((url, init) => url.pathname === "/api/scan" ? { body: { ...SCANNED, empty: 25 } }
    : storage({ "/api/places": { body: [{ ...TEAM, flagged: many }] } })(url, init));
  render(<StorageView />);
  await scanFolder("/shares/team", "Team site");
  const result = await screen.findByRole("region", { name: "Last scan" });
  expect(await within(result).findByText("empty 20.txt")).toBeInTheDocument();
  expect(within(result).queryByText("empty 21.txt")).toBeNull();
  await userEvent.setup().click(within(result).getByRole("button", { name: "Show all 25" }));
  expect(within(result).getByText("empty 25.txt")).toBeInTheDocument();
});

test("repeated slides show on a line of their own, kept once and not part of the total saved", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1000, after_bytes: 220, saved_bytes: 780, saved_share: 0.78,
        by_cause: { duplicates: 300, "smaller versions": 500, "repeated slides": 2000 }, own_data_bytes: 20,
      },
    },
  }));
  render(<StorageView />);
  const term = await screen.findByText("Repeated slides stored once");
  expect(term.nextElementSibling).toHaveTextContent("2.0 KB");
  expect(screen.getByText("Recordings and PDFs replaced by smaller versions").nextElementSibling)
    .toHaveTextContent("500.0 B");
  expect(screen.getByText(/kept once in Slimstore's own data/)).toHaveTextContent("not part of the space saved");
});
