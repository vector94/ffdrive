import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { LibraryView } from "../views/LibraryView";
import { serve, type Reply, type Route } from "./serve";

const recording = (id: number, extra: object = {}) => ({
  kind: "recording", id, name: `Talk ${id}.mp4`, path: `/talks/Talk ${id}.mp4`, size_before: 114_800_000,
  places: ["Team site"], duration_s: 1215, size_after: 346_000, partly_read_slides: 0, ...extra,
});
const pdf = (id: number, extra: object = {}) => ({
  kind: "pdf", id, name: "Roadmap.pdf", path: "/decks/Roadmap.pdf", size_before: 2639, places: ["Added in the app"],
  pages: 4, size_after: null, ...extra,
});

/** The library's calls with nothing in it, except for the replies given. */
function library(replies: Record<string, Reply> = {}): Route {
  const base: Record<string, Reply> = { "/api/items": { body: [], total: 0 }, "/api/jobs": { body: [] } };
  return (url) => replies[url.pathname] ?? base[url.pathname];
}

test("the library comes 50 at a time with its total", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname !== "/api/items") return library()(url, init);
    const offset = Number(url.searchParams.get("offset"));
    return { body: Array.from({ length: Math.min(50, 120 - offset) }, (_, i) => recording(offset + i + 1)), total: 120 };
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  expect(await screen.findByText("50 of 120 files")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: /^Open / })).toHaveLength(50);
  await user.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("100 of 120 files")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("/api/items?limit=50&offset=50", expect.anything());
});

test("a file added in the app is named by the scanned place it is in, else as added in the app", async () => {
  serve(library({
    "/api/items": { body: [pdf(1), recording(2, { places: ["Added in the app", "Team site"] })], total: 2 },
  }));
  render(<LibraryView admin />);
  const [, first, second] = await screen.findAllByRole("row");
  expect(within(first).getByText("Added in the app")).toBeInTheDocument();
  expect(within(second).getByText("Team site")).toBeInTheDocument();
});

test("each file's type is named, and files read page by page show their pages", async () => {
  serve(library({
    "/api/items": {
      body: [pdf(1), pdf(2, { kind: "document", name: "Report.docx", pages: 1 }),
        pdf(3, { kind: "image", name: "Scan.tiff", pages: 2 }), recording(4)],
      total: 4,
    },
  }));
  render(<LibraryView admin />);
  const [, ...rows] = await screen.findAllByRole("row");
  const shown = rows.map((row) => within(row).getAllByRole("cell").slice(2, 4).map((cell) => cell.textContent));
  expect(shown).toEqual([["PDF", "4 pages"], ["Document", "1 page"], ["Picture", "2 pages"], ["Recording", "20:15"]]);
});

test("deleting a PDF a recording still shows names that recording", async () => {
  const fetch = serve((url, init) =>
    init?.method === "DELETE"
      ? { status: 409, body: { detail: "recordings still show its pages: Kick off.mp4" } }
      : library({ "/api/items": { body: [pdf(1)], total: 1 } })(url, init));
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(await screen.findByRole("button", { name: "Delete Roadmap.pdf" }));
  expect(screen.getByText(/The file itself stays where it is\./)).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Delete results" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Recordings still show its pages: Kick off.mp4");
  expect(fetch).toHaveBeenCalledWith("/api/items/1", expect.objectContaining({ method: "DELETE" }));
});

test("the jobs panel shows each step, the share done and the time", async () => {
  const job = {
    id: 1, name: "Lecture.mp4", path: "/talks/Lecture.mp4", kind: "recording", status: "working", step: "slides",
    message: "", size_before: null, size_after: null, fraction: 0.42, detail: "reading picture 12 of 41",
    started: Date.now() / 1000 - 83, finished: null,
  };
  serve(library({ "/api/jobs": { body: [job] } }));
  render(<LibraryView admin />);
  const row = (await screen.findByText("Lecture.mp4")).closest("li")!;
  expect(within(row).getByRole("progressbar", { name: "Lecture.mp4" })).toHaveAttribute("aria-valuenow", "42");
  expect(row).toHaveTextContent("42%");
  expect(row).toHaveTextContent("reading picture 12 of 41");
  expect(row).toHaveTextContent("01:23 elapsed");
  expect(within(row).getByText("Slides").closest("li")).toHaveAttribute("aria-current", "step");
});

test("adding a folder says what was queued and what was skipped", async () => {
  const fetch = serve((url, init) =>
    url.pathname === "/api/add" ? { body: { queued: ["Talk.mp4"], skipped: ["notes.docx"] } } : library()(url, init));
  const user = userEvent.setup();
  render(<LibraryView admin />);
  expect(screen.getByText(/Files stay where they are\./)).toBeInTheDocument();
  await user.type(screen.getByLabelText("File or folder on this computer"), "/talks");
  await user.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByText("1 file queued. Not processed yet (other file types): notes.docx.")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("/api/add",
    expect.objectContaining({ body: JSON.stringify({ path: "/talks", level: "A" }) })); // no sound unless asked
});

const job = (id: number, name: string, status: string, extra: object = {}) => ({
  id, name, path: `/talks/${name}`, kind: "recording", status, step: status === "working" ? "speech" : null,
  message: "", size_before: null, size_after: null, fraction: null, detail: "", started: null, finished: null, ...extra,
});

test("a failed job says what happened plainly, with the details folded away", async () => {
  serve(library({ "/api/jobs": { body: [job(1, "broken.mp4", "failed", {
    step: "check", message: "this file could not be read as a recording: it may be damaged, or still being copied",
    detail: "moov atom not found", started: 1, finished: 1,
  })] } }));
  render(<LibraryView admin />);
  const row = (await screen.findByText("broken.mp4")).closest("li")!;
  expect(row).toHaveTextContent("This file could not be read as a recording: it may be damaged, or still being copied");
  expect(within(row).getByText("Details")).toBeInTheDocument();
  expect(within(row).queryByRole("progressbar")).toBeNull(); // nothing is moving any more
});

test("running jobs come first, and finished ones take one line", async () => {
  serve(library({ "/api/jobs": { body: [
    job(1, "done.mp4", "done", { size_before: 1000, size_after: 100, started: 1, finished: 11 }),
    job(2, "working.mp4", "working"), job(3, "waiting.mp4", "waiting"),
    job(4, "failed.mp4", "failed", { message: "processing stopped because of an unexpected problem" }),
  ] } }));
  render(<LibraryView admin />);
  const panel = await screen.findByRole("region", { name: "Processing" });
  const names = within(panel).getAllByText(/\.mp4$/).map((name) => name.textContent);
  expect(names).toEqual(["working.mp4", "waiting.mp4", "failed.mp4", "done.mp4"]);
  const done = within(panel).getByText("done.mp4").closest("li")!;
  expect(within(done).queryByRole("progressbar")).toBeNull();
  expect(within(done).queryByRole("list", { name: "Steps" })).toBeNull();
  expect(done).toHaveTextContent("1.0 KB → 100.0 B");
});

test("a file's folder shows under its name, with its full path on hover", async () => {
  serve(library({ "/api/items": { body: [recording(1)], total: 1 } }));
  render(<LibraryView admin />);
  const folder = await screen.findByText("/talks");
  expect(folder.closest("[title]")).toHaveAttribute("title", "/talks/Talk 1.mp4");
});

test("after Keep, the keyboard is back on the row's Delete button", async () => {
  serve(library({ "/api/items": { body: [pdf(1)], total: 1 } }));
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(await screen.findByRole("button", { name: "Delete Roadmap.pdf" }));
  await user.click(screen.getByRole("button", { name: "Keep" }));
  expect(screen.getByRole("button", { name: "Delete Roadmap.pdf" })).toHaveFocus();
});

test("a delete says what it removed and what stays", async () => {
  let kept = [recording(1), recording(2)];
  serve((url, init) => {
    if (init?.method === "DELETE") {
      kept = kept.filter((item) => `/api/items/${item.id}` !== url.pathname);
      return { body: { deleted: 1 } };
    }
    return library({ "/api/items": { body: kept, total: kept.length } })(url, init);
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(await screen.findByRole("button", { name: "Delete Talk 1.mp4" }));
  await user.click(screen.getByRole("button", { name: "Delete results" }));
  const said = await screen.findByText("Deleted ffdrive's results for Talk 1.mp4. The file itself is untouched.");
  expect(said).toHaveFocus(); // the keyboard does not fall back to the top of the page
  expect(screen.queryByRole("button", { name: "Delete Talk 1.mp4" })).toBeNull();
});

test("a finished job keeps the pages already shown, and an open question open", async () => {
  let calls = 0;
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/jobs") {
      calls += 1;
      return { body: [job(1, "Lecture.mp4", calls < 3 ? "working" : "done", { size_before: 10, size_after: 1 })] };
    }
    if (url.pathname !== "/api/items") return library()(url, init);
    const offset = Number(url.searchParams.get("offset")), limit = Number(url.searchParams.get("limit"));
    return { body: Array.from({ length: Math.min(limit, 120 - offset) }, (_, i) => recording(offset + i + 1)), total: 120 };
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await screen.findByText("50 of 120 files");
  await user.click(screen.getByRole("button", { name: "Show more" }));
  await screen.findByText("100 of 120 files");
  await user.click(screen.getByRole("button", { name: "Delete Talk 1.mp4" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/items?limit=100&offset=0", expect.anything()),
    { timeout: 4000 });
  expect(await screen.findByText("100 of 120 files")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Delete results" })).toBeInTheDocument();
});

test("uploading with no file chosen says so by the upload, and choosing one clears it", async () => {
  serve(library());
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(screen.getByRole("button", { name: "Upload" }));
  expect(screen.getByText("Choose files to upload first.")).toBeInTheDocument();
  await user.upload(screen.getByLabelText("Or upload files"), new File(["x"], "talk.mp4", { type: "video/mp4" }));
  expect(screen.queryByText("Choose files to upload first.")).toBeNull();
});

test("a recording with slides only partly read says how many, so it gets a look", async () => {
  serve(library({ "/api/items": { body: [recording(1, { partly_read_slides: 2 }), recording(2)], total: 2 } }));
  render(<LibraryView admin />);
  const [, first, second] = await screen.findAllByRole("row");
  expect(first).toHaveTextContent("2 slides only partly read");
  expect(second).not.toHaveTextContent("partly read");
});

const deck = (id: number, extra: object = {}) => ({
  kind: "pptx", id, name: "Radio review.pptx", path: "/decks/Radio review.pptx", size_before: 48_200,
  places: ["Added in the app"], pages: 12, size_after: null, ...extra,
});

test("a PowerPoint deck shows as one, with its slides counted", async () => {
  serve(library({ "/api/items": { body: [deck(1), pdf(2, { pages: 1 })], total: 2 } }));
  render(<LibraryView admin />);
  const [, first, second] = await screen.findAllByRole("row");
  expect(within(first).getByText("PowerPoint")).toBeInTheDocument();
  expect(within(first).getByText("12 slides")).toBeInTheDocument();
  expect(within(second).getByText("PDF")).toBeInTheDocument();
  expect(within(second).getByText("1 page")).toBeInTheDocument();
});

test("a deck being read shows its one step, and says how many slides when done", async () => {
  serve(library({
    "/api/jobs": { body: [
      job(1, "Radio review.pptx", "working", { kind: "pptx", step: "slides", fraction: 0.5 }),
      job(2, "Thermal.pptx", "done", { kind: "pptx", step: "slides", message: "12 slides", size_before: 48_200 }),
    ] },
  }));
  render(<LibraryView admin />);
  const steps = await screen.findByRole("list", { name: "Steps" });
  expect(within(steps).getAllByRole("listitem").map((step) => step.textContent)).toEqual(["Slides", "Index"]);
  expect(await screen.findByText("Done: 12 slides")).toBeInTheDocument();
});

test("PowerPoint decks can be uploaded, and the page says decks go first", async () => {
  serve(library());
  render(<LibraryView admin />);
  expect((await screen.findByLabelText("Or upload files")).getAttribute("accept")).toContain(".pptx");
  expect(screen.getByText(/PDFs, decks, documents and pictures go first/)).toBeInTheDocument();
});

test("a PDF with a smaller copy shows its size after and the share saved; one kept as it is says Kept", async () => {
  serve(library({ "/api/items": { body: [pdf(1, { size_before: 1_112_922, size_after: 29_000 }), deck(2)], total: 2 } }));
  render(<LibraryView admin />);
  const [, first, second] = await screen.findAllByRole("row");
  expect(within(first).getByText("29.0 KB")).toBeInTheDocument();
  expect(within(first).getByText("97.4%")).toBeInTheDocument();
  expect(within(second).getByText("Kept")).toBeInTheDocument();
});

test("a PDF being read shows its two steps, and its sizes when done", async () => {
  serve(library({
    "/api/jobs": { body: [
      job(1, "Bloated.pdf", "working", { kind: "pdf", step: "package", fraction: 0.5 }),
      job(2, "Report.pdf", "done", { kind: "pdf", step: "package", message: "6 pages", size_before: 1_112_922,
        size_after: 29_000 }),
      job(3, "Tiny.pdf", "done", { kind: "pdf", step: "package", message: "1 page, kept as it is", size_before: 900 }),
    ] },
  }));
  render(<LibraryView admin />);
  const steps = await screen.findByRole("list", { name: "Steps" });
  expect(within(steps).getAllByRole("listitem").map((step) => step.textContent))
    .toEqual(["Pages(done)", "Package", "Index"]);
  expect(await screen.findByText("Done: 6 pages, 1.1 MB → 29.0 KB (97.4% saved)")).toBeInTheDocument();
  expect(screen.getByText("Done: 1 page, kept as it is")).toBeInTheDocument();
});

test("the jobs panel lists Index as the last step", async () => {
  serve(library({ "/api/jobs": { body: [job(1, "Kick off.mp4", "working", { step: "index", fraction: 0.5 })] } }));
  render(<LibraryView admin />);
  const steps = await screen.findByRole("list", { name: "Steps" });
  expect(within(steps).getAllByRole("listitem").map((step) => step.textContent))
    .toEqual(["Check(done)", "Speech to text(done)", "Slides(done)", "Link(done)", "Package(done)", "Index"]);
});

test("a finished recording shows its message", async () => {
  serve(library({ "/api/jobs": { body: [job(1, "Kick off.mp4", "done", {
    step: "index", message: "searchable by words until the search model is installed", size_before: 10_000_000,
    size_after: 1_000_000 })] } }));
  render(<LibraryView admin />);
  expect(await screen.findByText(
    "Done: searchable by words until the search model is installed, 10.0 MB → 1.0 MB (90.0% saved)")).toBeInTheDocument();
});

test("a recording with continuous motion says so in the library", async () => {
  serve(library({ "/api/items": { body: [recording(1, { motion_warning: true })], total: 1 } }));
  render(<LibraryView admin />);
  const [, row] = await screen.findAllByRole("row");
  expect(within(row).getByText(/continuous motion/)).toBeInTheDocument();
});

test("keeping the speech as sound asks for level B, for files added by path and by upload", async () => {
  const fetch = serve(library({ "/api/add": { body: { queued: ["Lecture.mp4"], skipped: [] } } }));
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(await screen.findByRole("checkbox", { name: /Also keep the speech as sound/ }));
  await user.type(screen.getByLabelText("File or folder on this computer"), "/talks/Lecture.mp4");
  await user.click(screen.getByRole("button", { name: "Add" }));
  const [, init] = fetch.mock.calls.find(([url]) => String(url).endsWith("/api/add"))!;
  expect(JSON.parse(String(init?.body))).toEqual({ path: "/talks/Lecture.mp4", level: "B" });
});

test("an upload sends each file's own modified time, so its date is the file's", async () => {
  const fetch = serve(library({ "/api/upload": { body: { queued: ["Lecture.mp4"] } } }));
  const user = userEvent.setup();
  render(<LibraryView admin />);
  const file = new File(["x"], "Lecture.mp4", { type: "video/mp4", lastModified: 1767225600000 });
  await user.upload(await screen.findByLabelText("Or upload files"), file);
  await user.click(screen.getByRole("button", { name: "Upload" }));
  const [, init] = fetch.mock.calls.find(([url]) => String(url).endsWith("/api/upload"))!;
  expect((init?.body as FormData).getAll("modified")).toEqual(["1767225600000"]);
});

test("a user's library lists and opens files, with no adding, processing or deleting", async () => {
  const fetch = serve(library({
    "/api/items": { body: [recording(1)], total: 1 },
    "/api/jobs": { body: [job(2, "Lecture.mp4", "working")] },
  }));
  render(<LibraryView admin={false} />);
  expect(await screen.findByRole("link", { name: "Open Talk 1.mp4" })).toBeInTheDocument();
  expect(screen.queryByRole("region", { name: "Add files" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Processing" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Delete Talk 1.mp4" })).toBeNull();
  expect(fetch.mock.calls.map(([url]) => String(url)) // besides the files, only the places, open to users, for the filter
    .filter((url) => !url.startsWith("/api/items?") && url !== "/api/places")).toEqual([]);
});

test("browsing for a file to add fills the path field", async () => {
  serve((url, init) => {
    if (url.pathname === "/api/fs/browse") {
      return {
        body: {
          path: "/Users/me/Recordings",
          parent: "/Users/me",
          selected_file: null,
          entries: [
            { name: "Kick off.mp4", path: "/Users/me/Recordings/Kick off.mp4", kind: "file", size_bytes: 1024 },
          ],
        },
      };
    }
    return library()(url, init);
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await user.click(await screen.findByRole("button", { name: "Browse for a file or folder to add" }));
  const dialog = await screen.findByRole("dialog", { name: "Choose a file or folder to add" });
  await user.click(within(dialog).getByRole("button", { name: /Kick off\.mp4/ }));
  await user.click(within(dialog).getByRole("button", { name: "Choose Kick off.mp4" }));
  expect(screen.getByLabelText("File or folder on this computer")).toHaveValue("/Users/me/Recordings/Kick off.mp4");
});

test("a typed path that does not exist says so", async () => {
  serve((url, init) => {
    if (url.pathname === "/api/fs/inspect") {
      const target = url.searchParams.get("path") ?? "";
      if (target.endsWith(".xyz")) {
        return { body: { exists: true, kind: "file", resolved: target, processable: false } };
      }
      return { body: { exists: false, kind: null, resolved: null, processable: false } };
    }
    return library()(url, init);
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  const input = await screen.findByLabelText("File or folder on this computer");
  await user.type(input, "/Users/me/missing");
  await user.tab();
  expect(await screen.findByText("No such file or folder.")).toBeInTheDocument();

  await user.clear(input);
  await user.type(input, "/Users/me/notes.xyz");
  await user.tab();
  expect(await screen.findByText("ffdrive cannot read this kind of file.")).toBeInTheDocument();
});

test("a recording not processed yet says so under its name, and one processed does not", async () => {
  serve(library({
    "/api/items": { body: [recording(1, { size_after: null, duration_s: null }), recording(2)], total: 2 },
  }));
  render(<LibraryView admin />);
  const [, waiting, processed] = await screen.findAllByRole("row");
  expect(within(waiting).getByText(/Not processed yet/)).toBeInTheDocument();
  expect(within(processed).queryByText(/Not processed yet/)).toBeNull();
});

test("the files can be narrowed by name, type and place, and the filters cleared", async () => {
  const asked: string[] = [];
  serve((url, init) => {
    if (url.pathname === "/api/places") {
      return { body: [{ name: "Team site", root: "/team", kind: "shared_site", files: 1, bytes: 1, by_kind: {}, empty: 0,
        unreadable: 0, flagged: [] }] };
    }
    if (url.pathname !== "/api/items") return library()(url, init);
    const params = new URLSearchParams(url.search);
    params.delete("limit");
    params.delete("offset");
    asked.push(params.toString());
    return { body: [recording(1)], total: 1 };
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await screen.findByRole("link", { name: "Open Talk 1.mp4" });
  const bar = screen.getByRole("search", { name: "Filter the files" });
  await user.selectOptions(within(bar).getByRole("combobox", { name: "Type" }), "recording");
  await waitFor(() => expect(asked.at(-1)).toBe("kind=recording"));
  await within(bar).findByRole("option", { name: "Team site" });
  await user.selectOptions(within(bar).getByRole("combobox", { name: "Place" }), "Team site");
  await waitFor(() => expect(asked.at(-1)).toBe("kind=recording&place=Team+site"));
  await user.type(within(bar).getByRole("searchbox", { name: "Name" }), "talk one");
  await waitFor(() => expect(asked.at(-1)).toBe("q=talk+one&kind=recording&place=Team+site"));
  expect(screen.getByText("1 matching file")).toBeInTheDocument();
  await user.click(within(bar).getByRole("button", { name: "Clear filters" }));
  await waitFor(() => expect(asked.at(-1)).toBe("")); // everything again
  expect(within(bar).queryByRole("button", { name: "Clear filters" })).toBeNull();
});

test("when no file matches the filters it says so, not that the library is empty", async () => {
  serve((url, init) => {
    if (url.pathname !== "/api/items") return library()(url, init);
    return url.searchParams.get("kind") ? { body: [], total: 0 } : { body: [recording(1)], total: 1 };
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await screen.findByRole("link", { name: "Open Talk 1.mp4" });
  await user.selectOptions(screen.getByRole("combobox", { name: "Type" }), "image");
  expect(await screen.findByText("No files match these filters.")).toBeInTheDocument();
  expect(screen.queryByText(/Nothing here yet/)).toBeNull();
  expect(screen.getByRole("combobox", { name: "Type" })).toBeInTheDocument(); // the filters stay, to change them back
});

test("clicking a column heading sorts by it: ascending, then descending, then newest first again", async () => {
  const asked: string[] = [];
  serve((url, init) => {
    if (url.pathname !== "/api/items") return library()(url, init);
    const params = new URLSearchParams(url.search);
    params.delete("limit");
    params.delete("offset");
    asked.push(params.toString());
    return { body: [recording(1)], total: 1 };
  });
  const user = userEvent.setup();
  render(<LibraryView admin />);
  await screen.findByRole("link", { name: "Open Talk 1.mp4" });
  const saved = screen.getByRole("columnheader", { name: "Saved" });
  expect(saved).toHaveAttribute("aria-sort", "none");
  for (const [params, state] of [["sort=saved&order=asc", "ascending"], ["sort=saved&order=desc", "descending"],
    ["", "none"]]) {
    await user.click(within(saved).getByRole("button", { name: "Saved" }));
    await waitFor(() => expect(asked.at(-1)).toBe(params));
    expect(saved).toHaveAttribute("aria-sort", state);
  }
  await user.click(within(saved).getByRole("button", { name: "Saved" })); // ascending again
  await user.click(within(screen.getByRole("columnheader", { name: "Name" })).getByRole("button", { name: "Name" }));
  await waitFor(() => expect(asked.at(-1)).toBe("sort=name&order=asc")); // another column starts ascending
  expect(saved).toHaveAttribute("aria-sort", "none");
});
