import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { parseRoute } from "../lib/route";
import { ExportView } from "../views/ExportView";
import { serve } from "./serve";

const hit = (file_id: number, name: string) => ({
  file_id, name, place: "Team site", path: name, kind: "pdf", size_bytes: 1000, modified_at: null,
  matched_in: "name", snippet: null,
});

const document = (id: string, name: string, extra: object = {}) => ({
  id, file_id: Number(id.slice(1)), name, title: name, kind: "pdf", place: "Team site", path: name, copies: 0,
  step: 0, reached_from: null, reached_by: null, how: "the export starts from it", text: "read", why: null,
  parts: 3, characters: 1200, ...extra,
});

const plan = {
  viewer: "anna", cut: 0, characters: 1200, file_name: "ffdrive-export-summary-2026-11-13.zip", links: [],
  documents: [
    document("D01", "Summary.pdf"),
    document("D02", "Plan Rev B.pdf", {
      step: 1, reached_from: "D01", reached_by: "mentions", copies: 1, how: "D01 mentions D02 (names it; strength 0.80)",
      text: "not read", why: "not added to the library yet, so its text is not read", parts: 0, characters: 0,
    }),
  ],
  left_out: [{ id: "D03", name: "Plan Rev A.pdf", place: "Team site", path: "Plan Rev A.pdf", newer: "D02" }],
};

test("/#/export opens the export page", () => {
  expect(parseRoute("#/export")).toEqual({ view: "export" });
});

test("files chosen to start from are followed along the map, then downloaded or read first", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/relations/files") return { body: { viewer: "anna", query: "summary", hits: [hit(1, "Summary.pdf")] } };
    if (url.pathname === "/api/export/plan") return { body: plan };
    if (url.pathname === "/api/export/read" && init?.method === "POST") return { body: { queued: ["Plan Rev B.pdf"] } };
  });
  const user = userEvent.setup();
  render(<ExportView />);
  expect(screen.getByText("Choose at least one file to start from.")).toBeTruthy();
  await user.type(screen.getByLabelText("Find files"), "summary");
  await user.click(screen.getByRole("button", { name: "Find" }));
  await user.click(await screen.findByRole("button", { name: /Summary\.pdf/ }));
  await user.selectOptions(screen.getByLabelText("Least strength"), "0.5");
  await user.click(screen.getByLabelText("Part of"));

  const documents = await screen.findByRole("list", { name: "Documents in the export" });
  const asked = new URL(String(fetch.mock.calls.at(-1)![0]), "http://127.0.0.1");
  expect(asked.pathname).toBe("/api/export/plan");
  expect(asked.searchParams.getAll("seed")).toEqual(["1"]);
  expect(asked.searchParams.get("steps")).toBe("2");
  expect(asked.searchParams.get("min_strength")).toBe("0.5");
  expect(asked.searchParams.get("newest_only")).toBe("true");
  expect(asked.searchParams.getAll("kind")).toEqual(["same_content", "version_of", "shares_slides", "mentions", "same_topic"]);
  expect(within(documents).getByText("D01 mentions D02 (names it; strength 0.80). Text: not read yet.")).toBeTruthy();
  expect(within(documents).getByText("The export starts from it. Text: 3 pages read.")).toBeTruthy();
  expect(within(documents).getByText("and 1 copy, exported once")).toBeTruthy();
  expect(screen.getByText("Left out: Plan Rev A.pdf (Team site / Plan Rev A.pdf), an older version of D02.")).toBeTruthy();
  expect(screen.getByText("2 documents · 1,200 characters of text, about 300 tokens · as anna")).toBeTruthy();

  const download = screen.getByRole("link", { name: "Download the export" });
  expect(download.getAttribute("download")).toBe("ffdrive-export-summary-2026-11-13.zip");
  expect(download.getAttribute("href")).toBe(`/api/export/pack?${asked.searchParams}`);

  await user.click(screen.getByRole("button", { name: "Read the document not read yet" }));
  await waitFor(() => expect(screen.getByRole("status").textContent).toContain("Reading Plan Rev B.pdf."));
  const read = fetch.mock.calls.find(([input]) => String(input).startsWith("/api/export/read"))!;
  expect(read[1]?.method).toBe("POST");

  await user.click(screen.getByRole("button", { name: "Leave out Summary.pdf" }));
  expect(await screen.findByText("Choose at least one file to start from.")).toBeTruthy();
});
