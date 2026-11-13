import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import App from "../App";
import type { GraphReply, Health } from "../api/client";
import { layout, RINGS } from "../lib/graphLayout";
import { SearchView } from "../views/SearchView";
import { serve } from "./serve";

const HEALTHY: Health = {
  postgres: "ok", message: "The database is running.", search: "ok", search_message: "Search is running.",
  answers: "ok", answers_message: "Answers are available.", index_waiting: 0, meaning: "ok",
  meaning_message: "Search by meaning is on.",
};
const TECHNICAL = /OpenSearch|BM25|RRF|EmbeddingGemma|nimble|gemma4/;
const SAVINGS = {
  before_bytes: 1_044_000_000, after_bytes: 34_000_000, saved_bytes: 1_010_000_000, saved_share: 0.967,
  by_cause: { duplicate: 1_010_000_000 }, own_data_bytes: 0,
};

const hit = (id: number, extra: object = {}) => ({
  piece_id: id, content_id: 7, content_kind: "recording", name: "Kick off.mp4", places: ["Team site"],
  page_number: 2, start_s: 14, end_s: 24, slide_id: 3, slide_text: "Launch plan",
  spoken_text: "The launch moves to the second quarter.", revision: null, source_date: "2026-01-15T00:00:00Z",
  date_source: "metadata", older_version: null, score: 0.05, link: "#/library/7?t=14", where: "00:00:14, slide 2",
  ...extra,
});
const searched = (hits = [hit(1)]) => ({ hits, steps: [], trace_id: "s1" });
const answered = {
  status: "answered", text: "The launch moves to the second quarter [1].", trace_id: "a1", message: null,
  citations: [{ n: 1, piece_id: 1, name: "Kick off.mp4", link: "#/library/7?t=14", where: "00:00:14, slide 2",
    date_label: "15 Jan 2026" }],
  hits: [hit(1)],
};
const trace = {
  trace_id: "a1", asked_at: "2026-11-12T18:00:00Z", actor: "user", query: "When does the launch move?", mode: "ask",
  status: "answered", answer: answered.text, shown_piece_ids: [1], cited_piece_ids: [1], duration_ms: 812,
  steps: [
    { step: "search", lists: ["words and codes", "text", "pictures"], codes: [], found: 6, ms: 12 },
    { step: "decide", question: "supports_answer", score: 0.997, cutoff: 0.65, ms: 640 },
    { step: "write", model: "gemma4:e4b-it-qat", ms: 2100 },
  ],
};

function server(replies: Record<string, unknown>) {
  return serve((url, init) => {
    const body = replies[`${init?.method ?? "GET"} ${url.pathname}`];
    return body === undefined ? undefined : { body };
  });
}

afterEach(() => {
  window.location.hash = "";
});

test("the menu has Search between Library and Storage", () => {
  server({ "GET /api/health": HEALTHY, "GET /api/jobs": [], "GET /api/items": [], "GET /api/savings": SAVINGS });
  render(<App />);
  const menu = screen.getByRole("navigation", { name: "Views" });
  expect(within(menu).getAllByRole("link").map((link) => link.textContent))
    .toEqual(["Library", "Search", "Storage", "Clean-up", "Settings"]);
});

test("a question shows a cited answer whose source opens the moment in the recording", async () => {
  server({ "POST /api/search": searched(), "POST /api/ask": answered, "GET /api/places": [] });
  render(<SearchView q="When does the launch move?" health={HEALTHY} />);
  const answer = await screen.findByRole("region", { name: "Answer" });
  expect(within(answer).getByRole("link", { name: "[1]" }).getAttribute("href")).toBe("#/library/7?t=14");
  expect(within(answer).getByText(/00:00:14, slide 2/)).toBeInTheDocument();
});

test("a keyword shows passages, and Answer from these passages asks for an answer", async () => {
  const fetch = server({ "POST /api/search": searched(), "POST /api/ask": answered, "GET /api/places": [] });
  render(<SearchView q="launch" health={HEALTHY} />);
  const passages = await screen.findByRole("region", { name: "Passages" });
  expect(within(passages).getByText("Kick off.mp4")).toBeInTheDocument();
  expect(within(passages).getByText("launch", { selector: "mark" })).toBeInTheDocument();
  expect(fetch.mock.calls.some(([url]) => String(url).includes("/api/ask"))).toBe(false);
  await userEvent.click(screen.getByRole("button", { name: "Answer from these passages" }));
  expect(await screen.findByRole("region", { name: "Answer" })).toBeInTheDocument();
});

test("nothing found is said plainly, with the closest passages under it", async () => {
  server({
    "POST /api/search": searched(),
    "POST /api/ask": { ...answered, status: "nothing_found", text: null, citations: [] },
    "GET /api/places": [],
  });
  render(<SearchView q="What is the office address?" health={HEALTHY} />);
  expect(await screen.findByText("Nothing in the files you can open answers this.")).toBeInTheDocument();
  expect(screen.getByRole("region", { name: "Closest passages" })).toBeInTheDocument();
});

test("technical names appear only inside How this was found", async () => {
  server({ "POST /api/search": searched(), "POST /api/ask": answered, "GET /api/questions/a1": trace,
    "GET /api/places": [] });
  render(<SearchView q="When does the launch move?" health={HEALTHY} />);
  await screen.findByRole("region", { name: "Answer" });
  const fold = screen.getByText("How this was found").closest("details")!;
  const outside = document.body.cloneNode(true) as HTMLElement;
  outside.querySelector("details")?.remove();
  expect(outside.textContent).not.toMatch(TECHNICAL);
  await userEvent.click(within(fold).getByText("How this was found"));
  await waitFor(() => expect(fold.textContent).toMatch(/RRF/));
  expect(fold.textContent).toMatch(/nimble/);
});

test("when search is not running the page says how to start it", async () => {
  const down: Health = { ...HEALTHY, search: "down",
    search_message: "Search is not running: start it with `docker compose up -d --wait opensearch`." };
  server({ "GET /api/places": [] });
  render(<SearchView q={null} health={down} />);
  const notice = await screen.findByRole("alert");
  expect(within(notice).getByText("docker compose up -d --wait opensearch")).toBeInTheDocument();
});

test("#/search?q= runs the search when the page opens", async () => {
  const fetch = server({ "GET /api/health": HEALTHY, "POST /api/search": searched(), "GET /api/places": [],
    "GET /api/savings": SAVINGS });
  window.location.hash = "#/search?q=launch";
  render(<App />);
  await screen.findByRole("region", { name: "Passages" });
  const call = fetch.mock.calls.find(([url]) => String(url).includes("/api/search"));
  expect(JSON.parse(String(call?.[1]?.body)).query).toBe("launch");
});

test("when search by meaning is off the page says how to get the model", async () => {
  const off: Health = { ...HEALTHY, meaning: "off",
    meaning_message: "Search by meaning is off: connect to the internet once and run `uv run ffdrive index`." };
  server({ "GET /api/places": [] });
  render(<SearchView q={null} health={off} />);
  expect(await screen.findByText("uv run ffdrive index")).toBeInTheDocument();
});

test("a search that fails says the server's own reason, not that the database is down", async () => {
  serve((url, init) => url.pathname === "/api/search" && init?.method === "POST"
    ? { status: 503, body: { detail: "Search is not running: start it with `docker compose up -d --wait opensearch`." } }
    : url.pathname === "/api/places" ? { body: [] } : undefined);
  render(<SearchView q="launch" health={HEALTHY} />);
  expect(await screen.findByText(/Search is not running/)).toBeInTheDocument();
  expect(screen.queryByText(/database/)).toBeNull();
});

test("the Files choice asks for documents, decks and PDFs together, or for pictures", async () => {
  const fetch = server({ "POST /api/search": searched(), "GET /api/places": [] });
  const user = userEvent.setup();
  window.location.hash = "#/search?q=launch"; // searching again for the same words runs at once
  render(<SearchView q="launch" health={HEALTHY} />);
  const sent = () => fetch.mock.calls.filter(([url]) => String(url).endsWith("/api/search"))
    .map(([, init]) => JSON.parse(String(init?.body)).kinds);
  await waitFor(() => expect(sent()).toEqual([undefined])); // all files
  await user.selectOptions(screen.getByRole("combobox", { name: "Files" }), "documents");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await waitFor(() => expect(sent()).toEqual([undefined, ["pdf", "pptx", "document"]]));
  await user.selectOptions(screen.getByRole("combobox", { name: "Files" }), "pictures");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await waitFor(() => expect(sent()).toEqual([undefined, ["pdf", "pptx", "document"], ["image"]]));
});

test("View as sends the chosen viewer, and Show on map opens the two-step relation graph with a trail", async () => {
  const graph1: GraphReply = {
    viewer: "hr-team", focus: 10,
    nodes: [
      { file_id: 10, name: "Kick off.mp4", place: "Team site", path: "Kick off.mp4", kind: "recording",
        size_bytes: 5_000_000, modified_at: "2026-01-15T00:00:00Z", depth: 0, via: null, more: 1 },
      { file_id: 11, name: "Launch Plan.pdf", place: "Team site", path: "Launch Plan.pdf", kind: "pdf",
        size_bytes: 400_000, modified_at: "2026-01-14T00:00:00Z", depth: 1, via: 10, more: 0 },
      { file_id: 12, name: "Budget.docx", place: "HR", path: "Budget.docx", kind: "document",
        size_bytes: 120_000, modified_at: "2026-01-13T00:00:00Z", depth: 2, via: 11, more: 0 },
    ],
    edges: [
      { from_file: 10, to_file: 11, kind: "shares_slides", strength: 0.85, evidence: "4 shared slides",
        source: "ffdrive", directed: false },
      { from_file: 11, to_file: 12, kind: "mentions", strength: 0.65, evidence: "mentions Budget.docx",
        source: "ffdrive", directed: true },
    ],
  };
  const graph2: GraphReply = {
    viewer: "hr-team", focus: 11,
    nodes: [
      { file_id: 11, name: "Launch Plan.pdf", place: "Team site", path: "Launch Plan.pdf", kind: "pdf",
        size_bytes: 400_000, modified_at: "2026-01-14T00:00:00Z", depth: 0, via: null, more: 0 },
      { file_id: 10, name: "Kick off.mp4", place: "Team site", path: "Kick off.mp4", kind: "recording",
        size_bytes: 5_000_000, modified_at: "2026-01-15T00:00:00Z", depth: 1, via: 11, more: 0 },
      { file_id: 12, name: "Budget.docx", place: "HR", path: "Budget.docx", kind: "document",
        size_bytes: 120_000, modified_at: "2026-01-13T00:00:00Z", depth: 1, via: 11, more: 0 },
    ],
    edges: graph1.edges,
  };
  const points = layout(graph1);
  expect(points.get(10)).toEqual({ x: 0, y: -0 });
  expect(Math.hypot(points.get(11)!.x, points.get(11)!.y)).toBeCloseTo(RINGS[1]);
  expect(Math.hypot(points.get(12)!.x, points.get(12)!.y)).toBeCloseTo(RINGS[2]);

  const fetch = serve((url, init) => {
    if (url.pathname === "/api/places") return { body: [] };
    if (url.pathname === "/api/search" && init?.method === "POST") {
      return { body: searched([hit(1, { file_id: 10 })]) };
    }
    if (url.pathname === "/api/relations/files") {
      return {
        body: {
          viewer: url.searchParams.get("viewer") ?? "user", query: url.searchParams.get("q") ?? "",
          hits: [{ file_id: 10, name: "Kick off.mp4", place: "Team site", path: "Kick off.mp4", kind: "recording",
            size_bytes: 5_000_000, modified_at: "2026-01-15T00:00:00Z", matched_in: "name", snippet: null }],
        },
      };
    }
    if (url.pathname === "/api/relations/graph") {
      return { body: url.searchParams.get("file") === "11" ? graph2 : graph1 };
    }
    return undefined;
  });

  const user = userEvent.setup();
  window.location.hash = "#/search?q=launch";
  render(<SearchView q="launch" health={HEALTHY} />);
  await screen.findByRole("region", { name: "Passages" });
  await user.type(screen.getByLabelText("View as"), "hr-team");
  await user.click(screen.getByRole("button", { name: "Search" }));
  await waitFor(() => {
    const postCalls = fetch.mock.calls.filter(([u]) => String(u).endsWith("/api/search"));
    expect(JSON.parse(String(postCalls.at(-1)?.[1]?.body)).view_as).toBe("hr-team");
  });

  await user.click(screen.getByRole("button", { name: "Show on map" }));
  expect(await screen.findByRole("group", { name: "Files related to Kick off.mp4, up to two steps away" }))
    .toBeInTheDocument();
  expect(screen.getByText("+1")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Launch Plan.pdf, PDF in Team site" }));
  expect(await screen.findByRole("group", { name: "Files related to Launch Plan.pdf, up to two steps away" }))
    .toBeInTheDocument();
  const lookedAt = screen.getByRole("navigation", { name: "Files looked at" });
  expect(within(lookedAt).getByRole("button", { name: "Kick off.mp4" })).toBeInTheDocument();
});
