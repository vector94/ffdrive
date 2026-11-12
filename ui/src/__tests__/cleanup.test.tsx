import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CleanupView } from "../views/CleanupView";
import { serve } from "./serve";

const mark = (id: number, extra: object = {}) => ({
  id, path: `/home/Deck ${id} (1).pdf`, place_name: "Personal drive", action: "delete", level: null, target: null,
  what: "delete", keep_path: `/team/Deck ${id}.pdf`, why: "copy", reason: `an exact copy of Deck ${id}.pdf in Team site`,
  effects: `Nothing is lost: /team/Deck ${id}.pdf stays.`, freed_bytes: 1_200_000, freed_estimated: false,
  status: "proposed", proposed_by: "slimstore", proposed_at: "2026-11-12T10:00:00Z", approved_by: null,
  approved_at: null, due_at: null, finished_at: null, outcome: null, ...extra,
});

const stats = (extra: object = {}) => ({
  scanned_files: 6, before_bytes: 15_000_000, after_bytes: 11_400_000, files: 3, freed_bytes: 3_600_000,
  freed_estimated: true, saved_share: 0.24,
  proposed: { files: 3, freed_bytes: 3_600_000, freed_estimated: true },
  approved: { files: 0, freed_bytes: 0, freed_estimated: false },
  done: { files: 0, freed_bytes: 0, freed_estimated: false },
  ...extra,
});

test("every proposal starts selected, estimated storage freed updates live, and approving sends selected ids", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [mark(1), mark(2), mark(3, {
      action: "downgrade", level: "B", target: 720, what: "downgrade to level B, 720p", why: "large",
      reason: "large: 3.2 GB", effects: "The picture is scaled down from 1080p to 720p.", freed_estimated: true })] };
    if (url.pathname === "/api/cleanup/approve") return { body: JSON.parse(String(init?.body)).ids.map((id: number) => mark(id)) };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes.every((box) => (box as HTMLInputElement).checked)).toBe(true);

  const summary = screen.getByRole("heading", { name: "Estimated storage freed" }).closest("section")!;
  expect(within(summary).getByText("About 3.6 MB across 3 files, 24.0% of scanned storage")).toBeInTheDocument();
  expect(within(summary).getByText("about 11.4 MB")).toBeInTheDocument();
  expect(screen.getByText("3 of 3 selected, freeing about 3.6 MB")).toBeInTheDocument();
  expect(screen.getByText("Why: large: 3.2 GB.")).toBeInTheDocument();

  await user.click(screen.getByRole("checkbox", { name: "Select Deck 2 (1).pdf" }));
  expect(within(summary).getByText("About 2.4 MB across 2 files, 16.0% of scanned storage")).toBeInTheDocument();
  expect(within(summary).getByText("about 12.6 MB")).toBeInTheDocument();
  expect(screen.getByText("2 of 3 selected, freeing about 2.4 MB")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Approve selected" }));
  await waitFor(() => expect(screen.getByText("2 marks approved.")).toBeInTheDocument());
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/approve"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [1, 3] });
});

test("an approved mark shows its day and counts in estimated storage freed; carried-out and failed marks show properly", async () => {
  const fetch = serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats({
      before_bytes: 10_000_000, after_bytes: 8_800_000, files: 1, freed_bytes: 1_200_000, freed_estimated: false,
      saved_share: 0.12,
      proposed: { files: 0, freed_bytes: 0, freed_estimated: false },
      approved: { files: 1, freed_bytes: 1_200_000, freed_estimated: false },
      done: { files: 1, freed_bytes: 2_500_000, freed_estimated: false },
    }) };
    if (url.pathname === "/api/cleanup/marks") return { body: [
      mark(4, { status: "approved", due_at: "2026-11-19T12:00:00Z" }),
      mark(5, { status: "failed", outcome: "the file changed since it was marked" }),
      mark(6, { status: "done", freed_bytes: 2_500_000, outcome: "deleted; /team/Deck 6.pdf stays" })] };
    if (url.pathname === "/api/cleanup/cancel") return { body: [mark(4, { status: "cancelled" })] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  const waiting = (await screen.findByRole("heading", { name: "Waiting for their day" })).closest("section")!;
  expect(within(waiting).getByText("Personal drive · on 19 Nov 2026")).toBeInTheDocument();

  const summary = screen.getByRole("heading", { name: "Estimated storage freed" }).closest("section")!;
  expect(within(summary).getByText("1.2 MB across 1 file, 12.0% of scanned storage")).toBeInTheDocument();
  expect(within(summary).getByText("1 file · 2.5 MB")).toBeInTheDocument();

  const finished = screen.getByRole("heading", { name: "Finished" }).closest("section")!;
  expect(within(finished).getByText("The file changed since it was marked.")).toBeInTheDocument();
  await user.click(within(waiting).getByRole("button", { name: "Cancel Deck 4 (1).pdf" }));
  await waitFor(() => expect(screen.getByText("1 mark cancelled.")).toBeInTheDocument());
  expect(fetch.mock.calls.some(([input]) => String(input).endsWith("/api/cleanup/cancel"))).toBe(true);
});

test("finding proposals and carrying out what is due say what happened", async () => {
  serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats({
      scanned_files: 0, before_bytes: 0, after_bytes: 0, files: 0, freed_bytes: 0, freed_estimated: false, saved_share: 0,
      proposed: { files: 0, freed_bytes: 0, freed_estimated: false },
    }) };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/propose") return { body: { added: 2, updated: 1, withdrawn: 0 } };
    if (url.pathname === "/api/cleanup/run") return { body: [] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  expect(await screen.findByText("Scan a place to see how much space clean-up would free.")).toBeInTheDocument();
  expect(screen.getByText("No proposals. Scan your places, then find proposals.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Find proposals" }));
  expect(await screen.findByText("2 new, 1 still standing, 0 withdrawn.")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Carry out what is due" }));
  expect(await screen.findByText("Nothing is due yet.")).toBeInTheDocument();
});
