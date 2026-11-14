import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { Section } from "../api/client";
import { scrollIntoContainer } from "../lib/scroll";
import { sectionLabel } from "../views/viewer/sections";
import { ViewerView } from "../views/viewer/ViewerView";
import { serve, type Route } from "./serve";

vi.mock("../lib/scroll", () => ({ scrollIntoContainer: vi.fn() }));

const slide = (id: number, page: number | null, text: string, partly_read = false) => ({
  id, text, image: `/api/slides/${id}/image`, source: page ? { pdf: "Roadmap.pdf", page, kind: "pdf" } : { picture: true },
  partly_read, notes: "",
});
const said = (start: number, text: string, unsure = false) => ({ start, end: start + 4, text, unsure, speaker: null });
const section = (start: number, end: number, kind: string, shown: object | null, sentences: object[] = []) => ({
  start, end, kind, slide: shown, thumbnail: kind === "speaker_only" ? "/api/thumbnails/7-0.webp" : null, sentences,
});
const LECTURE = {
  kind: "recording", id: 7, name: "Lecture.mp4",
  item: {
    kind: "recording", id: 7, name: "Lecture.mp4", path: "/talks/Lecture.mp4", size_before: 114_800_000,
    places: ["Team site"], duration_s: 1215, size_after: 346_000,
  },
  sections: [
    section(0, 95, "speaker_only", null),
    section(95, 600, "slide", slide(2, 2, "Launch plan\nThe launch moves to the second quarter"),
      [said(100, "Welcome to the course.")]),
    section(600, 960, "slide", slide(5, null, "Ethernet IEEE 802.3"), [said(610, "Ethernet was drafted on a napkin.", true)]),
    section(960, 1100, "slide", slide(2, 2, "Launch plan\nThe launch moves to the second quarter"),
      [said(990, "Back to the launch plan.")]),
    section(1100, 1215, "none", null, [said(1150, "Any questions?")]),
  ],
};
const entry = (step: string, event: string, message: string, data: object = {}) => ({
  run_id: "r1", at: "2026-11-12T10:00:00Z", step, event, message, data,
});
const LOG = [
  entry("check", "file", "114.8 MB, 20:15 long, picture and sound"),
  entry("slides", "area", "slide area 224, 78 to 733, 461: a framed rectangle holding 83% of the changes", { how: "framed" }),
  entry("slides", "matched", '01:35–10:00 → slide 2 "Launch plan": PDF page, words agree', { start_s: 95, end_s: 600 }),
  entry("slides", "matched", '10:00–16:00 → new slide 5 "Ethernet IEEE 802.3"', { start_s: 600, end_s: 960 }),
  entry("slides", "matched", '16:00–18:20 → slide 2 "Launch plan": PDF page, words agree', { start_s: 960, end_s: 1100 }),
];

function lecture(log: object[] = LOG): Route {
  return (url) =>
    url.pathname === "/api/items/7" ? { body: LECTURE } : url.pathname === "/api/items/7/log" ? { body: log } : undefined;
}

const filmstrip = () => screen.findByRole("list", { name: "Sections" });

test("?t=1000 opens the section that contains 16:40", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={1000} />);
  expect(within(await filmstrip()).getByRole("button", { current: true })).toHaveTextContent("16:00–18:20");
});

test("clicking a sentence selects its slide", async () => {
  serve(lecture());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  await user.click(await screen.findByRole("button", { name: /Ethernet was drafted on a napkin/ }));
  expect(within(await filmstrip()).getByRole("button", { current: true })).toHaveTextContent("10:00–16:00");
  expect(screen.getByRole("img", { name: "Slide: Ethernet IEEE 802.3" })).toBeInTheDocument();
});

test("a slide shown twice appears twice in the filmstrip", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={null} />);
  const strip = await filmstrip();
  expect(within(strip).getAllByText("PDF: Roadmap.pdf, page 2")).toHaveLength(2);
  expect(within(strip).getByText("Ethernet IEEE 802.3")).toBeInTheDocument(); // a slide only the recording shows: its title
  expect(within(strip).getByText("Speaker only")).toBeInTheDocument();
});

test("the Check panel shows the log and highlights the selected section", async () => {
  serve(lecture());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={700} />);
  await user.click(await screen.findByRole("tab", { name: "Check" }));
  const panel = screen.getByRole("tabpanel", { name: "Check" });
  expect(await within(panel).findByText(/slide area 224, 78 to 733, 461: a framed rectangle/)).toBeInTheDocument();
  const mine = within(panel).getAllByRole("listitem").filter((item) => item.getAttribute("aria-current") === "true");
  expect(mine).toHaveLength(1);
  expect(mine[0]).toHaveTextContent("new slide 5");
  expect(mine[0]).toHaveTextContent("This section");
});

test("an empty log says the file came before the log, and how to get one", async () => {
  serve(lecture([]));
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  await user.click(await screen.findByRole("tab", { name: "Check" }));
  expect(await screen.findByText(
    "This file was processed before ffdrive kept a log. Delete it and add it again to see the log.")).toBeInTheDocument();
});

test("an unsure sentence says 'unsure' in words, not only by its style", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={null} />);
  expect(await screen.findByRole("button", { name: /Ethernet was drafted on a napkin/ })).toHaveTextContent("unsure");
  expect(screen.getByRole("button", { name: /Welcome to the course/ })).not.toHaveTextContent("unsure");
});

test("the arrow keys move between sections", async () => {
  serve(lecture());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={0} />);
  const strip = await filmstrip();
  await user.keyboard("{ArrowRight}");
  expect(within(strip).getByRole("button", { current: true })).toHaveTextContent("01:35–10:00");
  await user.keyboard("{ArrowLeft}");
  expect(within(strip).getByRole("button", { current: true })).toHaveTextContent("00:00–01:35");
});

test("the header says where the recording came from, its length and its sizes", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={null} />);
  const header = (await screen.findByRole("heading", { level: 1, name: "Lecture.mp4" })).closest("header")!;
  expect(header).toHaveTextContent("Team site");
  expect(header).toHaveTextContent("20:15");
  expect(header).toHaveTextContent("114.8 MB → 346.0 KB");
});

test("a PDF shows its pages in order with their text", async () => {
  const doc = {
    kind: "pdf", id: 3, name: "Roadmap.pdf", pages: [
      { page: 1, slide_id: 1, text: "Kickoff", notes: "", image: "/api/slides/1/image" },
      { page: 2, slide_id: 2, text: "Launch plan", notes: "", image: "/api/slides/2/image" },
    ],
    item: { kind: "pdf", id: 3, name: "Roadmap.pdf", path: "/decks/Roadmap.pdf", size_before: 2639, places: [], pages: 2,
      size_after: null },
  };
  serve((url) => (url.pathname === "/api/items/3" ? { body: doc } : undefined));
  render(<ViewerView admin id={3} t={null} />);
  const pages = await screen.findAllByRole("article");
  expect(pages.map((page) => within(page).getByRole("heading").textContent)).toEqual(["Page 1", "Page 2"]);
  expect(pages[1]).toHaveTextContent("Launch plan");
});

test("a picture reads page by page like a PDF", async () => {
  const doc = {
    kind: "image", id: 4, name: "Scan.tiff", pages: [
      { page: 1, slide_id: 5, text: "Launch plan", notes: "", image: "/api/slides/5/image" },
      { page: 2, slide_id: 6, text: "", notes: "", image: "/api/slides/6/image" },
    ],
    item: { kind: "image", id: 4, name: "Scan.tiff", path: "/scans/Scan.tiff", size_before: 2400288, places: [], pages: 2,
      size_after: null },
  };
  serve((url) => (url.pathname === "/api/items/4" ? { body: doc } : undefined));
  render(<ViewerView admin id={4} t={null} />);
  const pages = await screen.findAllByRole("article");
  expect(pages.map((page) => within(page).getByRole("heading").textContent)).toEqual(["Page 1", "Page 2"]);
  expect(pages[1]).toHaveTextContent("No text was read from this page.");
  expect(screen.getByRole("heading", { level: 1, name: "Scan.tiff" }).closest("header")).toHaveTextContent("2 pages");
});

test("a slide from a document or a picture names its kind", () => {
  const shown = (source: object) => sectionLabel(section(0, 5, "slide", { id: 1, text: "", image: "", source }) as Section);
  expect(shown({ pdf: "Report.docx", kind: "document", page: 3 })).toBe("Document: Report.docx, page 3");
  expect(shown({ pdf: "chart.png", kind: "image", page: 1 })).toBe("Picture: chart.png, page 1");
  expect(shown({ pdf: "Roadmap.pdf", kind: "pdf", page: 2 })).toBe("PDF: Roadmap.pdf, page 2");
  expect(shown({ pdf: "Radio.pptx", kind: "pptx", page: 4 })).toBe("PowerPoint: Radio.pptx, slide 4");
  expect(shown({})).toBe("Slide from the recording"); // seen only in the recording, with no text read from it
});

test("a file added in the app says so plainly in its header", async () => {
  serve((url) => url.pathname === "/api/items/7"
    ? { body: { ...LECTURE, item: { ...LECTURE.item, places: ["Added in the app"] } } }
    : url.pathname === "/api/items/7/log" ? { body: LOG } : undefined);
  render(<ViewerView admin id={7} t={null} />);
  const header = (await screen.findByRole("heading", { level: 1, name: "Lecture.mp4" })).closest("header")!;
  expect(header).toHaveTextContent("Added in the app");
  expect(header).not.toHaveTextContent("From");
});

test("a recording where nothing was found still shows its Check panel", async () => {
  serve((url) => url.pathname === "/api/items/7" ? { body: { ...LECTURE, sections: [] } }
    : url.pathname === "/api/items/7/log" ? { body: LOG } : undefined);
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  expect(await screen.findByText("Nothing was found in this recording.")).toBeInTheDocument();
  await user.click(screen.getByRole("tab", { name: "Check" }));
  expect(await screen.findByText(/slide area 224, 78 to 733, 461/)).toBeInTheDocument(); // why, when it matters most
});

test("a section with nothing said linked to it says so", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={0} />);
  expect(await screen.findByText("Nothing said is linked to this section.")).toBeInTheDocument();
});

test("a new time in the address moves the open recording there", async () => {
  serve(lecture());
  const { rerender } = render(<ViewerView admin id={7} t={0} />);
  const strip = await filmstrip();
  rerender(<ViewerView admin id={7} t={1000} />);
  expect(within(strip).getByRole("button", { current: true })).toHaveTextContent("16:00–18:20");
});

test("each tab names a panel that is there", async () => {
  serve(lecture());
  render(<ViewerView admin id={7} t={null} />);
  for (const tab of await screen.findAllByRole("tab")) {
    expect(document.getElementById(tab.getAttribute("aria-controls")!)).not.toBeNull();
  }
});

test("clicking a sentence does not scroll the transcript away from it", async () => {
  serve(lecture());
  const user = userEvent.setup();
  render(<ViewerView admin id={7} t={null} />);
  const sentence = await screen.findByRole("button", { name: /Back to the launch plan/ });
  vi.mocked(scrollIntoContainer).mockClear();
  await user.click(sentence);
  const panels = vi.mocked(scrollIntoContainer).mock.calls.map(([element]) => element?.getAttribute("role"));
  expect(panels).not.toContain("tabpanel"); // the filmstrip may move; the list just clicked stays put
});

test("a slide only partly read says so, under the picture and in the filmstrip", async () => {
  const flowchart = {
    ...LECTURE,
    sections: [section(0, 95, "slide", slide(8, null, "Medium Access Control", true)), LECTURE.sections[1]],
  };
  serve((url) => url.pathname === "/api/items/7" ? { body: flowchart }
    : url.pathname === "/api/items/7/log" ? { body: LOG } : undefined);
  render(<ViewerView admin id={7} t={0} />);
  expect(await screen.findByText(
    "Parts of this slide are not in its text: a diagram, a picture, or text too small or unclear to read.",
  )).toBeInTheDocument();
  const [first, second] = within(await filmstrip()).getAllByRole("button");
  expect(first).toHaveTextContent("Partly read");
  expect(second).not.toHaveTextContent("Partly read");
});

test("a PowerPoint deck shows its slides in order, and its header counts slides", async () => {
  const doc = {
    kind: "pptx", id: 4, name: "Radio review.pptx", pages: [
      { page: 1, slide_id: 5, text: "Radio 4490", notes: "", image: "/api/slides/5/image" },
      { page: 2, slide_id: 6, text: "Thermal budget", notes: "", image: "/api/slides/6/image" },
    ],
    item: { kind: "pptx", id: 4, name: "Radio review.pptx", path: "/decks/Radio review.pptx", size_before: 48_200,
      places: [], pages: 2, size_after: null },
  };
  serve((url) => (url.pathname === "/api/items/4" ? { body: doc } : undefined));
  render(<ViewerView admin id={4} t={null} />);
  const slides = await screen.findAllByRole("article");
  expect(slides.map((one) => within(one).getByRole("heading").textContent)).toEqual(["Slide 1", "Slide 2"]);
  expect(within(slides[0]).getByRole("img", { name: "Slide 1" })).toBeInTheDocument();
  const header = screen.getByRole("heading", { level: 1, name: "Radio review.pptx" }).closest("header")!;
  expect(header).toHaveTextContent("2 slides");
});

test("a slide a recording shows from a deck names the deck and the slide", async () => {
  const fromDeck = { ...slide(9, 3, "Radio 4490"), source: { pdf: "Radio review.pptx", page: 3, kind: "pptx" } };
  serve(lecture());
  const doc = { ...LECTURE, sections: [section(0, 60, "slide", fromDeck)] };
  serve((url) => (url.pathname === "/api/items/7" ? { body: doc } : url.pathname === "/api/items/7/log" ? { body: [] }
    : undefined));
  render(<ViewerView admin id={7} t={null} />);
  expect(within(await filmstrip()).getByText("PowerPoint: Radio review.pptx, slide 3")).toBeInTheDocument();
});

test("a PDF's header gives its size before and after when it has a smaller copy", async () => {
  const doc = {
    kind: "pdf", id: 3, name: "Bloated.pdf", pages: [{ page: 1, slide_id: 1, text: "Page 1", notes: "", image: "/x" }],
    item: { kind: "pdf", id: 3, name: "Bloated.pdf", path: "/decks/Bloated.pdf", size_before: 1_112_922, places: [],
      pages: 1, size_after: 29_000 },
  };
  serve((url) => (url.pathname === "/api/items/3" ? { body: doc } : undefined));
  render(<ViewerView admin id={3} t={null} />);
  const header = (await screen.findByRole("heading", { level: 1, name: "Bloated.pdf" })).closest("header")!;
  expect(header).toHaveTextContent("1.1 MB → 29.0 KB");
});

test("a user's recording has no Check tab, and its log is never asked for", async () => {
  const fetch = serve(lecture());
  render(<ViewerView id={7} t={null} admin={false} />);
  const tabs = await screen.findByRole("tablist");
  expect(within(tabs).getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Transcript", "Related"]);
  expect(screen.queryByRole("tabpanel", { name: "Check", hidden: true })).toBeNull();
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith("/log"))).toBe(false);
});

test("a recording's header offers full and metadata-only MP4 reconstruction and smart slide deck links, while a PDF does not", async () => {
  serve(lecture());
  const { unmount } = render(<ViewerView admin id={7} t={null} />);
  const fullLink = await screen.findByRole("link", { name: "Reconstruct .mp4" });
  const metaLink = screen.getByRole("link", { name: "Metadata-only .mp4" });
  const pptxLink = screen.getByRole("link", { name: "Smart .pptx deck" });
  const pdfLink = screen.getByRole("link", { name: "Smart .pdf deck" });
  expect(fullLink).toHaveAttribute("href", "/api/items/7/reconstruct.mp4");
  expect(metaLink).toHaveAttribute("href", "/api/items/7/reconstruct.mp4?metadata_only=true");
  expect(pptxLink).toHaveAttribute("href", "/api/items/7/slides?format=pptx");
  expect(pdfLink).toHaveAttribute("href", "/api/items/7/slides?format=pdf");
  unmount();

  const pdfDoc = {
    kind: "pdf", id: 3, name: "Roadmap.pdf", pages: [{ page: 1, slide_id: 1, text: "Page 1", notes: "", image: "/x" }],
    item: { kind: "pdf", id: 3, name: "Roadmap.pdf", path: "/decks/Roadmap.pdf", size_before: 2639, places: [], pages: 1,
      size_after: null },
  };
  serve((url) => (url.pathname === "/api/items/3" ? { body: pdfDoc } : undefined));
  render(<ViewerView admin id={3} t={null} />);
  await screen.findByRole("heading", { level: 1, name: "Roadmap.pdf" });
  expect(screen.queryByRole("link", { name: "Reconstruct .mp4" })).toBeNull();
  expect(screen.queryByRole("link", { name: "Smart .pptx deck" })).toBeNull();
});
