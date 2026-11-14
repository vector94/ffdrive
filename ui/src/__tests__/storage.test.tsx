import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { folderHolding } from "../components/PathPicker";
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
    "/api/tree": { body: [] },
    "/api/duplicates": { body: [], total: 0 },
    "/api/subclips": { body: [], total: 0 },
    "/api/near-duplicates": { body: [], total: 0 },
    "/api/cleanup/important": { body: [] },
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
const group = (n: number, extra: object = {}) => ({
  content_id: n, sha256: `sha-${n}`, size_bytes: 1_200_000, extra_bytes: 1_200_000,
  keep: { place_name: "Team site", place_kind: "shared_site", path: `/team/Deck ${n}.pdf` },
  copies: [
    { place_name: "Team site", place_kind: "shared_site", path: `/team/Deck ${n}.pdf`, keep: true },
    { place_name: "Home drive", place_kind: "personal_drive", path: `/home/Deck ${n} (1).pdf`, keep: false },
  ],
  match: "same bytes", differs_in: [], ...extra,
});

test("each group says why its copies count as one file", async () => {
  serve(storage({
    "/api/duplicates": {
      body: [group(1), group(2, { match: "same content", differs_in: ["ModDate", "Producer"] }),
        group(3, { match: "same content" })],
      total: 3,
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText("Identical, byte for byte.")).toBeInTheDocument();
  expect(screen.getByText("The same content; only saving details differ: ModDate, Producer.")).toBeInTheDocument();
  expect(screen.getByText("The same content, stored differently.")).toBeInTheDocument();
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

test("an admin forgets a place only after saying so, and the places load again without it", async () => {
  let known: object[] = [TEAM];
  const forgotten: string[] = [];
  serve((url, init) => {
    if (init?.method === "DELETE") {
      forgotten.push(url.pathname);
      known = [];
      return { body: { forgotten: "Team site", files: 1204 } };
    }
    return storage({ "/api/places": { body: known } })(url, init);
  });
  const user = userEvent.setup();
  render(<StorageView />);
  await user.click(await screen.findByRole("button", { name: "Forget Team site" }));
  await user.click(screen.getByRole("button", { name: "Keep" }));
  expect(forgotten).toEqual([]); // keeping it sends nothing
  await user.click(screen.getByRole("button", { name: "Forget Team site" }));
  expect(screen.getByText(/No file is touched, and you can scan the folder again any time/)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Forget place" }));
  expect(await screen.findByText(/^Forgot Team site: ffdrive no longer knows its/)).toBeInTheDocument();
  expect(forgotten).toEqual(["/api/places/Team%20site"]);
  expect(await screen.findByText("No places scanned yet. Scan a folder above to start.")).toBeInTheDocument();
});

test("the kind bar has a text legend, not only colours", async () => {
  serve(storage({ "/api/places": { body: [TEAM] } }));
  render(<StorageView />);
  const row = (await screen.findByRole("rowheader", { name: /^Team site/ })).closest("tr")!;
  expect(within(row).getByText("Shared site")).toBeInTheDocument();
  expect(within(row).getByText(exactly("Recordings 3.0 GB"))).toBeInTheDocument();
  expect(within(row).getByText(exactly("PDFs 400.0 MB"))).toBeInTheDocument();
});

test("documents and pictures have their own part of the kind bar", async () => {
  const shared = { ...TEAM, by_kind: { document: { files: 3, bytes: 2_000_000 }, image: { files: 9, bytes: 5_000_000 } } };
  serve(storage({ "/api/places": { body: [shared] } }));
  render(<StorageView />);
  const row = (await screen.findByRole("rowheader", { name: /^Team site/ })).closest("tr")!;
  expect(within(row).getByText(exactly("Documents 2.0 MB"))).toBeInTheDocument();
  expect(within(row).getByText(exactly("Pictures 5.0 MB"))).toBeInTheDocument();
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

test("the panel says nothing is freed yet and what clean-up's open proposals could free", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1000, after_bytes: 220, saved_bytes: 780, saved_share: 0.78,
        by_cause: { duplicates: 300, "smaller versions": 500 }, own_data_bytes: 20,
        freed_bytes: 0, would_free_bytes: 780, would_free_estimated: false, open_proposals: 3,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("Nothing freed yet: clean-up has not carried anything out.")))
    .toBeInTheDocument();
  expect(screen.getByText(exactly("3 open proposals could free 780.0 B, 78.0% of the space."))).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Review them on the Clean-up page" })).toHaveAttribute("href", "#/cleanup");
  expect(screen.getByText(/ffdrive's own data/)).toHaveTextContent("20.0 B");
  expect(screen.queryByText(/Duplicates removed|replaced by smaller versions|saved,/)).toBeNull(); // nothing claimed
});

test("space freed by clean-up says how much still waits in the bin and how much is gone for good", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 700, after_bytes: 700, saved_bytes: 0, saved_share: 0,
        by_cause: { duplicates: 0, "smaller versions": 0 }, own_data_bytes: 20,
        bin_bytes: 130, cleaned_in_bin_freed_bytes: 120, purged_bytes: 180,
        freed_bytes: 300, would_free_bytes: 0, would_free_estimated: false, open_proposals: 0,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("Clean-up has freed 300.0 B from the scanned places: 120.0 B of it waits in "
    + "the bin, where it can still be restored, and 180.0 B is gone for good."))).toBeInTheDocument();
  expect(screen.getByText(exactly("No proposals are open."))).toBeInTheDocument();
});

test("space freed by precise compression is counted as freed and said on a line of its own", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 700, after_bytes: 400, saved_bytes: 300, saved_share: 0.43,
        by_cause: { duplicates: 0, "smaller versions": 0, "precise compression": 200 }, own_data_bytes: 20,
        bin_bytes: 100, cleaned_in_bin_freed_bytes: 100, purged_bytes: 0,
        freed_bytes: 300, would_free_bytes: 0, would_free_estimated: false, open_proposals: 0,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("Clean-up has freed 300.0 B from the scanned places: 100.0 B of it waits in "
    + "the bin, where it can still be restored."))).toBeInTheDocument();
  expect(screen.getByText(exactly("200.0 B of it is precise compression: repeated chapters of old files kept once, "
    + "the files rebuilt when opened."))).toBeInTheDocument();
});

const important = (n: number, extra: object = {}) => ({
  file_id: n, path: `/shares/team/Legal/Contract ${n}.pdf`, place_name: "Team site", size_bytes: 1_200_000,
  owner: "anna", important: true, important_note: null, ...extra,
});

test("the files marked important show, and the administrator can unmark one", async () => {
  let marked = [important(1), important(2, { important_note: "Signed contract" })];
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/places") return { body: [TEAM] };
    if (url.pathname === "/api/cleanup/important" && init?.method === "POST") {
      const [gone] = marked;
      marked = marked.slice(1);
      return { body: { ...gone, important: false } };
    }
    if (url.pathname === "/api/cleanup/important") return { body: marked };
    return storage()(url, init);
  });
  const user = userEvent.setup();
  render(<StorageView />);
  const card = (await screen.findByText("Contract 1.pdf")).closest("li")!;
  expect(within(card).getByText("Legal/Contract 1.pdf")).toBeInTheDocument();
  expect(within(card).getByText("1.2 MB · owner anna")).toBeInTheDocument();
  expect(screen.getByText("1.2 MB · owner anna · Signed contract")).toBeInTheDocument();
  expect(screen.getByText("2 files")).toBeInTheDocument();
  await user.click(within(card).getByRole("button", { name: "Unmark Contract 1.pdf as important" }));
  expect(await screen.findByText("Contract 1.pdf is no longer marked important.")).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText("Contract 1.pdf")).not.toBeInTheDocument());
  const sent = fetch.mock.calls.find(([input, init]) => String(input) === "/api/cleanup/important" && init?.method === "POST");
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ path: "/shares/team/Legal/Contract 1.pdf", important: false });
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

test("repeated slides are kept once in ffdrive's own data, and that is not counted as freed", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1000, after_bytes: 220, saved_bytes: 780, saved_share: 0.78,
        by_cause: { duplicates: 300, "smaller versions": 500, "repeated slides": 2000 }, own_data_bytes: 20,
        freed_bytes: 0, would_free_bytes: 0, would_free_estimated: false, open_proposals: 0,
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("A slide shown in more than one file is kept once in ffdrive's own data, "
    + "which keeps 2.0 KB from being stored again. That is not counted as freed."))).toBeInTheDocument();
});

const SAMPLE_TREES = [
  {
    name: "Team site",
    root: "/shares/team",
    kind: "shared_site",
    tree: {
      name: "Team site",
      path: "",
      bytes: 3_400_000_000,
      files: 4,
      important_files: 1,
      by_kind: { recording: 3_000_000_000, pdf: 400_000_000 },
      folders: [
        {
          name: "Recordings",
          path: "Recordings",
          bytes: 3_000_000_000,
          files: 2,
          important_files: 0,
          by_kind: { recording: 3_000_000_000 },
          folders: [
            {
              name: "Q3",
              path: "Recordings/Q3",
              bytes: 2_000_000_000,
              files: 1,
              important_files: 0,
              by_kind: { recording: 2_000_000_000 },
              folders: [],
              items: [{ name: "Townhall.mp4", path: "Recordings/Q3/Townhall.mp4", bytes: 2_000_000_000, kind: "recording",
                important: false }],
              smaller_files: 0,
              smaller_bytes: 0,
            },
          ],
          items: [{ name: "Kick off.mp4", path: "Recordings/Kick off.mp4", bytes: 1_000_000_000, kind: "recording",
            important: false }],
          smaller_files: 0,
          smaller_bytes: 0,
        },
        {
          name: "Docs",
          path: "Docs",
          bytes: 300_000_000,
          files: 1,
          important_files: 0,
          by_kind: { pdf: 300_000_000 },
          folders: [],
          items: [{ name: "Architecture.pdf", path: "Docs/Architecture.pdf", bytes: 300_000_000, kind: "pdf",
            important: false }],
          smaller_files: 0,
          smaller_bytes: 0,
        },
      ],
      items: [{ name: "Overview.pdf", path: "Overview.pdf", bytes: 100_000_000, kind: "pdf", important: true }],
      smaller_files: 0,
      smaller_bytes: 0,
    },
  },
];

test("space map renders sunburst and sorted folder breakdown with drill-down and zoom-out", async () => {
  serve(storage({ "/api/places": { body: [TEAM] }, "/api/tree": { body: SAMPLE_TREES } }));
  const user = userEvent.setup();
  render(<StorageView />);

  const map = await screen.findByRole("region", { name: "Space map" });
  expect(within(map).getByRole("img", { name: "Folder size map for Team site" })).toBeInTheDocument();

  // Breakdown list orders largest folders/files first: Recordings/ (3.0 GB), Docs/ (300.0 MB), Overview.pdf (100.0 MB)
  const list = within(map).getByRole("list", { name: "Folders and files in current view" });
  const rows = within(list).getAllByRole("listitem");
  expect(rows[0]).toHaveTextContent("Recordings/");
  expect(rows[0]).toHaveTextContent("3.0 GB");
  expect(rows[1]).toHaveTextContent("Docs/");
  expect(rows[2]).toHaveTextContent("Overview.pdf");

  // Drill down into Recordings/ via the breakdown button
  await user.click(within(list).getByRole("button", { name: /Recordings\// }));
  expect(within(map).getByRole("img", { name: "Folder size map for Recordings" })).toBeInTheDocument();
  expect(within(map).getByText("Q3/")).toBeInTheDocument();
  expect(within(map).getByText("Kick off.mp4")).toBeInTheDocument();

  // Drill deeper into Q3/
  await user.click(within(map).getByRole("button", { name: /Q3\// }));
  expect(within(map).getByText("Townhall.mp4")).toBeInTheDocument();

  // Zoom out one level using the center circle button
  await user.click(within(map).getByRole("button", { name: "Zoom out from Q3" }));
  expect(within(map).getByRole("img", { name: "Folder size map for Recordings" })).toBeInTheDocument();

  // Jump straight back to root via breadcrumb
  const crumbs = within(map).getByRole("navigation", { name: "Folder path" });
  await user.click(within(crumbs).getByRole("button", { name: "Team site" }));
  expect(within(map).getByRole("img", { name: "Folder size map for Team site" })).toBeInTheDocument();

  // Storage map stays free of clean-up action buttons
  expect(within(map).queryByRole("button", { name: /delete|downgrade|clean/i })).toBeNull();
});

test("on the space map the administrator marks a folder or a file important, or unmarks it", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/important" && init?.method === "PUT") {
      const sent = JSON.parse(String(init.body));
      return { body: { files: sent.path === "Recordings" ? 2 : 1, changed: 1 } };
    }
    return storage({ "/api/places": { body: [TEAM] }, "/api/tree": { body: SAMPLE_TREES } })(url, init);
  });
  const user = userEvent.setup();
  render(<StorageView />);
  const map = await screen.findByRole("region", { name: "Space map" });
  const list = within(map).getByRole("list", { name: "Folders and files in current view" });
  expect(within(list).getByText("PDF · Important")).toBeInTheDocument();

  await user.click(within(list).getByRole("button", { name: "Mark Recordings and everything in it as important" }));
  expect(await within(map).findByText("2 files in Recordings marked important.")).toBeInTheDocument();
  await user.click(within(list).getByRole("button", { name: "Unmark Overview.pdf as important" }));
  expect(await within(map).findByText("Overview.pdf no longer marked important.")).toBeInTheDocument();
  // the folder in view has its own button, for every file in it
  expect(within(map).getByRole("button", { name: "Mark Team site and everything in it as important" }))
    .toBeInTheDocument();

  const sent = fetch.mock.calls.filter(([, init]) => init?.method === "PUT").map(([, init]) => JSON.parse(String(init!.body)));
  expect(sent).toEqual([{ place: "Team site", path: "Recordings", important: true },
    { place: "Team site", path: "Overview.pdf", important: false }]);
});

test("the folder list loads the smaller files the map grouped, largest first", async () => {
  const place = {
    name: "Team site", root: "/shares/team", kind: "shared_site",
    tree: {
      name: "Team site", path: "", bytes: 1_000_600, files: 4, by_kind: { pdf: 1_000_600 },
      folders: [],
      items: [{ name: "Big.pdf", path: "Big.pdf", bytes: 1_000_000, kind: "pdf" }],
      smaller_files: 3, smaller_bytes: 600,
    },
  };
  const fetch = serve(storage({
    "/api/tree": { body: [place] },
    "/api/tree/files": { body: [
      { name: "b.pdf", path: "b.pdf", bytes: 300, kind: "pdf" },
      { name: "c.pdf", path: "c.pdf", bytes: 200, kind: "pdf" },
      { name: "d.pdf", path: "d.pdf", bytes: 100, kind: "pdf" },
    ], total: 4 },
  }));
  const user = userEvent.setup();
  render(<StorageView />);
  const map = await screen.findByRole("region", { name: "Space map" });
  const list = within(map).getByRole("list", { name: "Folders and files in current view" });
  await user.click(within(list).getByRole("button", { name: /3 smaller files/ }));
  await waitFor(() => expect(within(list).getAllByRole("listitem")).toHaveLength(4));
  expect(within(list).getAllByRole("listitem").map((row) => row.textContent?.split("PDF")[0]))
    .toEqual(["Big.pdf", "b.pdf", "c.pdf", "d.pdf"]);
  expect(within(list).queryByRole("button", { name: /smaller files?/ })).toBeNull(); // nothing is left out
  const asked = fetch.mock.calls.map(([input]) => String(input)).find((url) => url.includes("/api/tree/files"));
  expect(asked).toContain("place=Team+site");
  expect(asked).toContain("offset=1");
});

test("space map switches across multiple scanned places and shows an All places ring", async () => {
  const secondPlace = {
    name: "Personal drive",
    root: "/home/drive",
    kind: "personal_drive",
    tree: {
      name: "Personal drive",
      path: "",
      bytes: 600_000_000,
      files: 1,
      by_kind: { pdf: 600_000_000 },
      folders: [],
      items: [{ name: "Thesis.pdf", path: "Thesis.pdf", bytes: 600_000_000, kind: "pdf" }],
      smaller_files: 0,
      smaller_bytes: 0,
    },
  };
  serve(storage({ "/api/tree": { body: [...SAMPLE_TREES, secondPlace] } }));
  const user = userEvent.setup();
  render(<StorageView />);

  const map = await screen.findByRole("region", { name: "Space map" });
  expect(within(map).getByRole("img", { name: "Folder size map for All places" })).toBeInTheDocument();

  // Click Personal drive pill to inspect that place directly
  const switcher = within(map).getByRole("group", { name: "Scanned places" });
  await user.click(within(switcher).getByRole("button", { name: /Personal drive/ }));
  expect(within(map).getByRole("img", { name: "Folder size map for Personal drive" })).toBeInTheDocument();
  expect(within(map).getByText("Thesis.pdf")).toBeInTheDocument();
});

test("savings panel renders what was freed, three what-if scenarios, and processing cost vs what it could save", async () => {
  serve(storage({
    "/api/savings": {
      body: {
        before_bytes: 1_000_000_000,
        after_bytes: 250_000_000,
        saved_bytes: 750_000_000,
        saved_share: 0.75,
        by_cause: { duplicates: 300_000_000, "smaller versions": 460_000_000 },
        own_data_bytes: 10_000_000,
        bin_bytes: 120_000_000,
        cleaned_in_bin_freed_bytes: 115_000_000,
        purged_bytes: 80_000_000,
        freed_bytes: 195_000_000,
        would_free_bytes: 0,
        would_free_estimated: false,
        open_proposals: 0,
        scenarios: [
          {
            key: "duplicates_only",
            name: "Duplicates only",
            what: "Remove duplicate copies and empty files; keep every original untouched",
            after_bytes: 820_000_000,
            saved_bytes: 300_000_000,
            saved_share: 0.268,
            estimated: false,
          },
          {
            key: "balanced",
            name: "Balanced clean-up",
            what: "Duplicates removed plus low-importance recordings and PDFs replaced with compact versions",
            after_bytes: 370_000_000,
            saved_bytes: 750_000_000,
            saved_share: 0.67,
            estimated: true,
          },
          {
            key: "maximum",
            name: "Maximum shrinkage",
            what: "Duplicates removed and every recording, PDF and oversized picture replaced with its compact version",
            after_bytes: 220_000_000,
            saved_bytes: 900_000_000,
            saved_share: 0.804,
            estimated: true,
          },
        ],
        compute: {
          processed_files: 3,
          processing_seconds: 18.4,
          estimated_total_seconds: 24.0,
          compute_cost_eur: 0.0005,
          annual_storage_saved_eur: 0.1875,
        },
      },
    },
  }));
  render(<StorageView />);
  expect(await screen.findByText(exactly("Clean-up has freed 195.0 MB from the scanned places: 115.0 MB of it waits in "
    + "the bin, where it can still be restored, and 80.0 MB is gone for good."))).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "What if: three clean-up scenarios" })).toBeInTheDocument();
  expect(screen.getByText("Duplicates only")).toBeInTheDocument();
  expect(screen.getByText("Balanced clean-up")).toBeInTheDocument();
  expect(screen.getByText("Maximum shrinkage")).toBeInTheDocument();
  expect(screen.getByText("80.4%")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Processing cost vs the storage it could save" })).toBeInTheDocument();
  expect(screen.getByText(/3 files processed in 18 s \(about 24 s for all the recordings\) · one-time compute about under €0\.01, against about €0\.19 a year/)).toBeInTheDocument();
});

test("video sub-clips and near-duplicate revised decks are surfaced with 4-gate status and revision badges", async () => {
  serve(storage({
    "/api/subclips": {
      body: [
        {
          child_content_id: 11,
          parent_content_id: 10,
          child: { place_name: "Personal drive", place_kind: "personal_drive", path: "/home/Highlight_30m.mp4" },
          parent: { place_name: "Team site", place_kind: "shared_site", path: "/team/Townhall_Full_60m.mp4" },
          child_size_bytes: 280_000_000,
          parent_size_bytes: 620_000_000,
          child_duration_s: 1800,
          parent_duration_s: 3600,
          offset_s: 720,
          end_s: 2520,
          matched_share: 0.99,
          audio_coverage: 0.99,
          visual_coverage: 0.98,
          max_unmatched_s: 0,
          quality_ok: true,
          extraction_verified: true,
          ready_to_clean: true,
          block_reason: null,
        },
      ],
      total: 1,
    },
    "/api/near-duplicates": {
      body: [
        {
          older_content_id: 21,
          newer_content_id: 22,
          older: { place_name: "Team site", place_kind: "shared_site", path: "/team/Branch_Network_final2.pptx" },
          newer: { place_name: "Team site", place_kind: "shared_site", path: "/team/Branch_Network_final.pptx" },
          older_size_bytes: 16_000_000,
          newer_size_bytes: 17_000_000,
          older_revision: "A",
          newer_revision: "B",
          doc_number: "6/221 09-ABC 100 0001",
          older_slides: 25,
          newer_slides: 28,
          shared_slides: 25,
          added_slides: 3,
          changed_slides: 0,
          removed_slides: 0,
          similarity: 1.0,
          in_library: true,
          summary: "Rev A → Rev B (6/221 09-ABC 100 0001); 25 unchanged, 3 added",
        },
      ],
      total: 1,
    },
  }));
  render(<StorageView />);
  const subclipSec = (await screen.findByRole("heading", { name: "Video sub-clips" })).closest("section")!;
  expect(within(subclipSec).getByText("Highlight_30m.mp4")).toBeInTheDocument();
  expect(within(subclipSec).getByText("4/4 gates verified")).toBeInTheDocument();
  expect(within(subclipSec).getByText(/Taken from Townhall_Full_60m\.mp4 \(12:00–42:00 of 1:00:00\)/)).toBeInTheDocument();

  const nearSec = screen.getByRole("heading", { name: "Near-duplicate & revised files" }).closest("section")!;
  expect(within(nearSec).getByText("Branch_Network_final2.pptx → Branch_Network_final.pptx")).toBeInTheDocument();
  expect(within(nearSec).getByText("Rev A → Rev B")).toBeInTheDocument();
  expect(within(nearSec).getByRole("link", { name: "Open & compare revisions in Library" }))
    .toHaveAttribute("href", "#/library/22");
});

test("browsing again with the field empty starts in the folder of the last choice", async () => {
  localStorage.clear();
  const asked: string[] = [];
  serve((url, init) => {
    if (url.pathname === "/api/fs/browse") {
      const target = url.searchParams.get("path") ?? "";
      asked.push(target);
      return target === "/storage/OneDrive - Erik"
        ? { body: { path: target, parent: "/storage", selected_file: null, entries: [] } }
        : { body: { path: "/storage", parent: "/", selected_file: null,
          entries: [{ name: "OneDrive - Erik", path: "/storage/OneDrive - Erik", kind: "folder", size_bytes: null }] } };
    }
    return storage()(url, init);
  });
  const user = userEvent.setup();
  render(<StorageView />);
  await user.click(screen.getByRole("button", { name: "Browse for folder to scan" }));
  let dialog = await screen.findByRole("dialog", { name: "Choose a folder to scan" });
  await user.click(await within(dialog).findByRole("button", { name: "OneDrive - Erik/" }));
  await waitFor(() => expect(within(dialog).getByText("/storage/OneDrive - Erik")).toBeInTheDocument());
  await user.click(within(dialog).getByRole("button", { name: "Choose this folder" }));
  await user.clear(screen.getByLabelText("Folder to scan"));
  await user.click(screen.getByRole("button", { name: "Browse for folder to scan" }));
  dialog = await screen.findByRole("dialog", { name: "Choose a folder to scan" });
  await waitFor(() => expect(asked.at(-1)).toBe("/storage")); // beside the place chosen last, not at home
  expect(asked[0]).toBe(""); // the very first time: home
  localStorage.clear();
});

test("the folder holding a path is found with either system's separators", () => {
  expect(folderHolding("/Volumes/Team")).toBe("/Volumes");
  expect(folderHolding("/Volumes/Team/")).toBe("/Volumes");
  expect(folderHolding("/Team")).toBe("/");
  expect(folderHolding("C:\\Shares\\Team")).toBe("C:\\Shares");
});

test("browsing for a folder to scan opens the folder picker without files and fills the folder input", async () => {
  serve((url, init) => {
    if (url.pathname === "/api/fs/browse") {
      const target = url.searchParams.get("path") ?? "";
      if (target === "/Volumes/Team") {
        return { body: { path: "/Volumes/Team", parent: "/Volumes", selected_file: null, entries: [] } };
      }
      return {
        body: {
          path: "/Volumes",
          parent: "/",
          selected_file: null,
          entries: [
            { name: "Team", path: "/Volumes/Team", kind: "folder", size_bytes: null },
            { name: "README.txt", path: "/Volumes/README.txt", kind: "file", size_bytes: 120 },
          ],
        },
      };
    }
    return storage()(url, init);
  });
  const user = userEvent.setup();
  render(<StorageView />);
  await user.click(screen.getByRole("button", { name: "Browse for folder to scan" }));
  const dialog = await screen.findByRole("dialog", { name: "Choose a folder to scan" });
  expect(within(dialog).queryByText("README.txt")).toBeNull();
  await user.click(within(dialog).getByRole("button", { name: "Team/" }));
  await waitFor(() => expect(within(dialog).getByText("/Volumes/Team")).toBeInTheDocument());
  await user.click(within(dialog).getByRole("button", { name: "Choose this folder" }));
  expect(screen.getByLabelText("Folder to scan")).toHaveValue("/Volumes/Team");
});
