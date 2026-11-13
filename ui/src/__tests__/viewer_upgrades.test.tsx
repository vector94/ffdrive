import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { ViewerView } from "../views/viewer/ViewerView";
import { serve, type Route } from "./serve";

vi.mock("../lib/scroll", () => ({ scrollIntoContainer: vi.fn() }));

const slide = (id: number, page: number, text: string, notes = "") => ({
  id, text, image: `/api/slides/${id}/image`, source: { pdf: "Roadmap.pdf", page, kind: "pdf" }, partly_read: false, notes,
});
const said = (start: number, text: string) => ({ start, end: start + 4, text, unsure: false, speaker: null });
const section = (start: number, end: number, shown: object, sentences: object[] = []) => ({
  start, end, kind: "slide", slide: shown, thumbnail: null, sentences,
});
const TALK_ITEM = {
  kind: "recording", id: 7, name: "Lecture.mp4", path: "/talks/Lecture.mp4", size_before: 114_800_000,
  places: ["Team site"], duration_s: 180, size_after: 2_400_000, partly_read_slides: 0, package_level: "B",
  has_audio: true, motion_warning: false,
};
const TALK = {
  kind: "recording", id: 7, name: "Lecture.mp4", item: TALK_ITEM, sections: [
    section(0, 60, slide(1, 1, "Kickoff"), [said(5, "Welcome everyone.")]),
    section(60, 120, slide(2, 2, "Launch plan", "Mention the second quarter"), [said(70, "The launch moves.")]),
    section(120, 180, slide(3, 3, "Budget"), [said(130, "The budget grows.")]),
  ],
};

function talk(item: object = {}): Route {
  const doc = { ...TALK, item: { ...TALK_ITEM, ...item } };
  return (url) => (url.pathname === "/api/items/7" ? { body: doc } : url.pathname === "/api/items/7/log" ? { body: [] }
    : undefined);
}

const filmstrip = () => screen.findByRole("list", { name: "Sections" });

/** The audio element, with the time and speed it reports made writable: jsdom plays nothing. */
function player(region: HTMLElement): HTMLAudioElement {
  const audio = region.querySelector("audio")!;
  Object.defineProperty(audio, "currentTime", { value: 0, writable: true, configurable: true });
  Object.defineProperty(audio, "playbackRate", { value: 1, writable: true, configurable: true });
  return audio;
}

test("Watch mode plays audio, changes speed, and advances slides as time moves", async () => {
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  serve(talk());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  const bar = await screen.findByRole("region", { name: "Watch with sound" });
  const audio = player(bar);
  expect(audio).toHaveAttribute("src", "/api/items/7/audio");
  await user.click(within(bar).getByRole("button", { name: "Play" }));
  expect(play).toHaveBeenCalled();
  expect(await within(bar).findByRole("button", { name: "Pause" })).toBeInTheDocument();
  await user.selectOptions(within(bar).getByRole("combobox", { name: "Speed" }), "1.5");
  expect(audio.playbackRate).toBe(1.5);
  audio.currentTime = 75;
  fireEvent.timeUpdate(audio);
  const sections = within(await filmstrip()).getAllByRole("button");
  expect(sections[1]).toHaveAttribute("aria-current", "true"); // the slide on screen at 1:15
  expect(within(bar).getByRole("slider", { name: "Position" })).toHaveAttribute("aria-valuetext", "01:15 of 03:00");
});

test("choosing a slide or a sentence moves the sound there; following can be turned off", async () => {
  serve(talk());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  const audio = player(await screen.findByRole("region", { name: "Watch with sound" }));
  await user.click(within(await filmstrip()).getAllByRole("button")[2]);
  expect(audio.currentTime).toBe(120);
  await user.click(screen.getByRole("button", { name: /The launch moves/ }));
  expect(audio.currentTime).toBe(70); // the sentence itself, not the start of its slide
  await user.click(screen.getByRole("checkbox", { name: "Follow slides" }));
  audio.currentTime = 150;
  fireEvent.timeUpdate(audio);
  expect(within(await filmstrip()).getAllByRole("button")[1]).toHaveAttribute("aria-current", "true"); // stays put
});

test("a sentence that starts just before its slide keeps its slide on screen while the sound plays it", async () => {
  const early = { start: 58, end: 68, text: "The launch moves to the second quarter.", unsure: false, speaker: null };
  const doc = { ...TALK, sections: [TALK.sections[0], { ...TALK.sections[1], sentences: [early] }, TALK.sections[2]] };
  serve((url) => (url.pathname === "/api/items/7" ? { body: doc } : url.pathname === "/api/items/7/log" ? { body: [] }
    : undefined));
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  const audio = player(await screen.findByRole("region", { name: "Watch with sound" }));
  await user.click(screen.getByRole("button", { name: /The launch moves to the second quarter/ }));
  expect(audio.currentTime).toBe(58); // the whole sentence is heard
  for (const now of [58, 59.5, 61]) {
    audio.currentTime = now;
    fireEvent.timeUpdate(audio); // a browser says so even while paused, after a seek
    expect(within(await filmstrip()).getAllByRole("button")[1]).toHaveAttribute("aria-current", "true");
  }
  audio.currentTime = 125;
  fireEvent.timeUpdate(audio);
  expect(within(await filmstrip()).getAllByRole("button")[2]).toHaveAttribute("aria-current", "true"); // follows on
});

test("a recording without sound shows no player", async () => {
  serve(talk({ has_audio: false, package_level: "A" }));
  render(<ViewerView admin id={7} t={null} />);
  await filmstrip();
  expect(screen.queryByRole("region", { name: "Watch with sound" })).toBeNull();
});

const PAGES = [
  { page: 1, slide_id: 11, text: "Title: Radio 4490", notes: "Check thermal margin", image: "/api/slides/11/image" },
  { page: 2, slide_id: 12, text: "Baseband: Radio 4490 uses chip X9", notes: "", image: "/api/slides/12/image" },
];
const REV_B_ITEM = {
  kind: "pdf", id: 3, name: "Architecture Rev B.pdf", path: "/decks/Architecture Rev B.pdf", size_before: 52_000,
  places: ["Team site"], pages: 2, size_after: null, revision: "B", doc_date: "2026-03-15T10:00:00Z",
  date_source: "metadata",
};
const RELATED = {
  copies: [{ place_name: "Team site", place_kind: "shared_site", path: "/team/Architecture Rev B.pdf" }],
  older_versions: [],
  newer_versions: [{ content_id: 4, name: "Architecture Rev C.pdf", kind: "pdf", revision: "C", slides: 3, in_library: true },
    { content_id: 5, name: "Architecture Rev D.pdf", kind: "pdf", revision: "D", slides: 0, in_library: false }],
  recordings_showing: [{ content_id: 7, name: "Kickoff.mp4", kind: "recording", first_start_s: 754.2, slides: 2 }],
  decks_shown: [],
  shared_slides: [{ content_id: 9, name: "Sales deck.pdf", kind: "pdf", slides: 1 }],
};
const side = (slideId: number, page: number, text: string) => ({ slide_id: slideId, page, image: `/api/slides/${slideId}/image`, text });
const word = (op: string, w: string, number = false) => ({ op, word: w, number });
const DIFF = {
  older: { id: 3, name: "Architecture Rev B.pdf", kind: "pdf", revision: "B", pages: 3 },
  newer: { id: 4, name: "Architecture Rev C.pdf", kind: "pdf", revision: "C", pages: 3 },
  counts: { unchanged: 1, changed: 1, added: 1, removed: 1 },
  slides: [
    { change: "unchanged", older: side(11, 1, "Title"), newer: side(21, 1, "Title"), words: [word("same", "Title")] },
    { change: "added", older: null, newer: side(22, 2, "New thermal overview"),
      words: [word("added", "New"), word("added", "thermal"), word("added", "overview")] },
    { change: "changed", older: side(12, 2, "Baseband uses chip X9"), newer: side(23, 3, "Baseband uses chip X10"),
      words: [word("same", "Baseband"), word("same", "uses"), word("same", "chip"), word("removed", "X9", true),
        word("added", "X10", true)] },
    { change: "removed", older: side(13, 3, "Legacy appendix"), newer: null,
      words: [word("removed", "Legacy"), word("removed", "appendix")] },
  ],
};

function deck(item: object = {}, pages = PAGES): Route {
  const doc = { kind: "pdf", id: 3, name: "Architecture Rev B.pdf", pages, item: { ...REV_B_ITEM, ...item } };
  return (url) => (url.pathname === "/api/items/3" ? { body: doc } : url.pathname === "/api/items/3/related"
    ? { body: RELATED } : url.pathname === "/api/items/3/diff/4" ? { body: DIFF } : undefined);
}

test("Related tab lists copies, newer revisions, and jumps to the moment a recording shows a deck", async () => {
  serve(deck());
  const user = userEvent.setup();
  render(<ViewerView admin id={3} t={null} />);
  await user.click(await screen.findByRole("tab", { name: "Related" }));
  const panel = screen.getByRole("tabpanel", { name: "Related" });
  expect(await within(panel).findByText("/team/Architecture Rev B.pdf")).toBeInTheDocument();
  expect(within(panel).getByRole("link", { name: "Compare with Architecture Rev C.pdf" }))
    .toHaveAttribute("href", "#/library/3?compare=4");
  expect(within(panel).getByRole("link", { name: "Open Architecture Rev C.pdf" })).toHaveAttribute("href", "#/library/4");
  expect(within(panel).getByText("Architecture Rev D.pdf").closest("li")).toHaveTextContent("Not added to ffdrive");
  expect(within(panel).queryByRole("link", { name: "Compare with Architecture Rev D.pdf" })).toBeNull();
  expect(within(panel).getByRole("link", { name: /Kickoff\.mp4/ })).toHaveAttribute("href", "#/library/7?t=754.2");
  expect(within(panel).getByRole("link", { name: /Sales deck\.pdf/ })).toHaveTextContent("1 slide in common");
});

test("Compare versions highlights changed numbers in words and marks added/removed slides", async () => {
  serve(deck());
  const user = userEvent.setup();
  render(<ViewerView admin id={3} t={null} compare={4} />);
  const panel = await screen.findByRole("tabpanel", { name: "Compare versions" });
  expect(await within(panel).findByText("Rev B → Rev C")).toBeInTheDocument();
  const rows = within(panel).getAllByRole("article");
  expect(rows.map((row) => within(row).getByRole("heading").textContent)).toEqual([
    "Unchanged", "Added", "Changed", "Removed"]);
  const changed = rows[2];
  expect(within(changed).getByText("Number changed")).toBeInTheDocument();
  expect(within(changed).getByText("X9").closest("del")).toHaveTextContent("removed X9");
  expect(within(changed).getByText("X10").closest("ins")).toHaveTextContent("added X10");
  expect(within(rows[1]).getByText("Not in Rev B")).toBeInTheDocument();
  expect(within(rows[3]).getByText("Not in Rev C")).toBeInTheDocument();
  await user.click(within(panel).getByRole("radio", { name: "Changed only" }));
  expect(within(panel).getAllByRole("article")).toHaveLength(3);
});

test("Speaker notes appear in a plain fold-out when present", async () => {
  serve(deck({ kind: "pptx", name: "Radio review.pptx" }));
  render(<ViewerView admin id={3} t={null} />);
  const slides = await screen.findAllByRole("article");
  expect(within(slides[0]).getByText("Speaker notes").closest("details")).toHaveTextContent("Check thermal margin");
  expect(within(slides[1]).queryByText("Speaker notes")).toBeNull();
});

test("a recording's slide shows its speaker notes too", async () => {
  serve(talk());
  render(<ViewerView admin id={7} t={70} />);
  expect((await screen.findByText("Speaker notes")).closest("details")).toHaveTextContent("Mention the second quarter");
});

test("a document's header gives its revision and where its date came from", async () => {
  serve(deck());
  render(<ViewerView admin id={3} t={null} />);
  const header = (await screen.findByRole("heading", { level: 1, name: "Architecture Rev B.pdf" })).closest("header")!;
  expect(header).toHaveTextContent("Rev B");
  expect(header).toHaveTextContent("Dated 15 Mar 2026, from inside the file");
});

test("a date taken from a file's modified time says so", async () => {
  serve(deck({ doc_date: "2026-01-01T00:00:00Z", date_source: "file_mtime", revision: null }));
  render(<ViewerView admin id={3} t={null} />);
  const header = (await screen.findByRole("heading", { level: 1 })).closest("header")!;
  expect(header).toHaveTextContent("Dated 1 Jan 2026, from when the file was last changed");
  expect(within(header).queryByText(/^Rev [A-Z]/)).toBeNull(); // no revision is known
});

test("?page= marks that page", async () => {
  serve(deck());
  render(<ViewerView admin id={3} t={null} page={2} />);
  const slides = await screen.findAllByRole("article");
  expect(slides[1]).toHaveAttribute("aria-current", "true");
  expect(slides[0]).not.toHaveAttribute("aria-current");
});

test("a recording with continuous motion warns in its header", async () => {
  serve(talk({ motion_warning: true }));
  render(<ViewerView admin id={7} t={null} />);
  expect(await screen.findByText(/continuous motion/)).toHaveTextContent("the slides kept may miss what moved");
});

test("when the sound cannot be loaded the player says so and stops offering to play", async () => {
  serve(talk());
  render(<ViewerView admin id={7} t={null} />);
  const bar = await screen.findByRole("region", { name: "Watch with sound" });
  fireEvent.error(bar.querySelector("audio")!);
  expect(await within(bar).findByRole("alert")).toHaveTextContent("The sound could not be played");
  expect(within(bar).getByRole("button", { name: "Play" })).toBeDisabled();
});

test("a deck whose pictures were drawn from its text says so", async () => {
  serve(deck({ kind: "pptx", name: "Radio review.pptx", drawn_from_text: true }));
  render(<ViewerView admin id={3} t={null} />);
  expect(await screen.findByText(/drawn from their text/)).toHaveTextContent("LibreOffice");
});

test("a play interrupted by a pause is no failure", async () => {
  vi.spyOn(HTMLMediaElement.prototype, "play").mockRejectedValue(new DOMException("interrupted by pause()", "AbortError"));
  serve(talk());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  const bar = await screen.findByRole("region", { name: "Watch with sound" });
  await user.click(within(bar).getByRole("button", { name: "Play" }));
  expect(within(bar).queryByRole("alert")).toBeNull();
  expect(within(bar).getByRole("button", { name: "Play" })).toBeEnabled();
});
