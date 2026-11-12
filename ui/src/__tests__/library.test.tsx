import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { LibraryView } from "../views/LibraryView";
import { serve, type Reply, type Route } from "./serve";

const recording = (id: number, extra: object = {}) => ({
  kind: "recording", id, name: `Talk ${id}.mp4`, path: `/talks/Talk ${id}.mp4`, size_before: 114_800_000,
  places: ["Team site"], duration_s: 1215, size_after: 346_000, ...extra,
});
const pdf = (id: number, extra: object = {}) => ({
  kind: "pdf", id, name: "Roadmap.pdf", path: "/decks/Roadmap.pdf", size_before: 2639, places: ["Added in the app"],
  pages: 4, ...extra,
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
  render(<LibraryView />);
  expect(await screen.findByText("50 of 120 files")).toBeInTheDocument();
  expect(screen.getAllByRole("link", { name: /^Open / })).toHaveLength(50);
  await user.click(screen.getByRole("button", { name: "Show more" }));
  expect(await screen.findByText("100 of 120 files")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("/api/items?limit=50&offset=50", expect.anything());
});

test("a quick upload shows as 'Quick upload' under From", async () => {
  serve(library({
    "/api/items": { body: [pdf(1), recording(2, { places: ["Added in the app", "Team site"] })], total: 2 },
  }));
  render(<LibraryView />);
  const [, first, second] = await screen.findAllByRole("row");
  expect(within(first).getByText("Quick upload")).toBeInTheDocument();
  expect(within(second).getByText("Team site, Quick upload")).toBeInTheDocument();
});

test("deleting a PDF a recording still shows names that recording", async () => {
  const fetch = serve((url, init) =>
    init?.method === "DELETE"
      ? { status: 409, body: { detail: "recordings still show its pages: Kick off.mp4" } }
      : library({ "/api/items": { body: [pdf(1)], total: 1 } })(url, init));
  const user = userEvent.setup();
  render(<LibraryView />);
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
  render(<LibraryView />);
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
  render(<LibraryView />);
  expect(screen.getByText(/Files stay where they are\./)).toBeInTheDocument();
  await user.type(screen.getByLabelText("File or folder on this computer"), "/talks");
  await user.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByText("1 file queued. Not processed yet (other file types): notes.docx.")).toBeInTheDocument();
  expect(fetch).toHaveBeenCalledWith("/api/add", expect.objectContaining({ body: JSON.stringify({ path: "/talks" }) }));
});
