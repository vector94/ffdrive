import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CleanupView } from "../views/CleanupView";
import { serve } from "./serve";

const mark = (id: number, extra: object = {}) => ({
  id, path: `/home/Deck ${id} (1).pdf`, place_name: "Personal drive", action: "delete", level: null, target: null,
  what: "delete", keep_path: `/team/Deck ${id}.pdf`, size_bytes: 1_200_000, why: "copy",
  reason: `an exact copy of Deck ${id}.pdf in Team site`,
  effects: `Nothing is lost: /team/Deck ${id}.pdf stays.`, freed_bytes: 1_200_000, freed_estimated: false,
  status: "proposed", proposed_by: "ffdrive", proposed_at: "2026-11-12T10:00:00Z", approved_by: null,
  approved_at: null, due_at: null, finished_at: null, outcome: null, changed_by: null, changed_at: null,
  important: false, ...extra,
});

type Copy = ReturnType<typeof mark>;

/** A duplicate group: the copy kept and the copies proposed for deletion. */
const group = (keep: string, copies: Copy[], extra: object = {}) => ({
  keep_path: `/team/${keep}`, keep_place: "Team site", size_bytes: 1_200_000, files: 1 + copies.length, copies,
  freed_bytes: copies.reduce((sum, copy) => sum + copy.freed_bytes, 0), ...extra,
});

const proposals = (extra: object = {}) => ({ duplicates: [], downgrades: [], empty: [], ...extra });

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
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({
      duplicates: [group("Deck 1.pdf", [mark(1)]), group("Deck 2.pdf", [mark(2)])],
      downgrades: [mark(3, {
        action: "downgrade", level: "C", target: 720, what: "shrink to 720p", why: "large",
        reason: "large: 3.2 GB", effects: "The picture is scaled down from 1080p to 720p.", freed_estimated: true })],
    }) };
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

test("proposals show in a duplicate group with its kept file, a downgrade group and empty files, in the server's order",
  async () => {
    serve((url) => {
      if (url.pathname === "/api/cleanup/stats") return { body: stats() };
      if (url.pathname === "/api/cleanup/marks") return { body: [] };
      if (url.pathname === "/api/cleanup/proposals") return { body: proposals({
        duplicates: [
          group("Talk.mp4", [mark(1, { path: "/home/Talk (1).mp4", size_bytes: 900_000_000, freed_bytes: 900_000_000 }),
            mark(2, { path: "/home/Talk (2).mp4", size_bytes: 900_000_000, freed_bytes: 900_000_000 })],
          { size_bytes: 900_000_000 }),
          group("Deck 3.pdf", [mark(3)]),
        ],
        downgrades: [
          mark(4, { path: "/team/Big.png", action: "downgrade", level: "C", target: 1440, size_bytes: 8_000_000,
            what: "shrink to 1440p", why: "large", keep_path: null }),
          mark(5, { path: "/team/Small.png", action: "downgrade", level: "C", target: 1440, size_bytes: 6_000_000,
            what: "shrink to 1440p", why: "large", keep_path: null }),
        ],
        empty: [mark(6, { path: "/team/empty.txt", size_bytes: 0, freed_bytes: 0, why: "empty", keep_path: null,
          reason: "an empty file" })],
      }) };
      return undefined;
    });
    render(<CleanupView />);
    const duplicates = (await screen.findByRole("heading", { name: "Duplicates" })).closest("section")!;
    const groups = within(duplicates).getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(groups).toEqual(["Talk.mp4: 3 identical files", "Deck 3.pdf: 2 identical files"]);
    expect(within(duplicates).getByText("Kept: /team/Talk.mp4 · Team site")).toBeInTheDocument();
    expect(within(duplicates).getByText("900.0 MB each, deleting the copies frees 1.8 GB")).toBeInTheDocument();
    expect(within(duplicates).getAllByRole("checkbox").map((box) => box.getAttribute("aria-label"))).toEqual([
      "Select Talk (1).mp4", "Select Talk (2).mp4", "Select Deck 3 (1).pdf"]);

    const downgrades = screen.getByRole("heading", { name: "Downgrades" }).closest("section")!;
    expect(within(downgrades).getAllByRole("heading", { level: 4 }).map((h) => h.textContent)).toEqual([
      "Big.png", "Small.png"]);
    expect(within(downgrades).getByText("Personal drive · 8.0 MB · Proposed")).toBeInTheDocument();

    const empty = screen.getByRole("heading", { name: "Empty files" }).closest("section")!;
    expect(within(empty).getByRole("checkbox", { name: "Select empty.txt" })).toBeChecked();
    expect(screen.getByText("6 of 6 selected, freeing 1.8 GB")).toBeInTheDocument();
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
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals() };
    if (url.pathname === "/api/cleanup/cancel") return { body: [mark(4, { status: "cancelled" })] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  const waiting = (await screen.findByRole("heading", { name: "Waiting for their day" })).closest("section")!;
  expect(within(waiting).getByText("Personal drive · 1.2 MB · on 19 Nov 2026")).toBeInTheDocument();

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
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals() };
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

test("the admin changes a proposal: the choices show what each frees, none deletes the only copy, and saving sends the choice",
  async () => {
    const shrink = mark(7, { path: "/team/Talk.mp4", action: "downgrade", level: "C", target: 720, keep_path: null,
      what: "shrink to 720p", why: "large", size_bytes: 900_000_000, freed_bytes: 500_000_000, freed_estimated: true,
      reason: "large: 900.0 MB, and of low importance (0.20 of 1)" });
    const fetch = serve((url, init) => {
      if (url.pathname === "/api/cleanup/stats") return { body: stats() };
      if (url.pathname === "/api/cleanup/marks") return { body: [] };
      if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ downgrades: [shrink] }) };
      if (url.pathname === "/api/cleanup/marks/7/choices") return { body: [ // the only copy: deleting is never offered
        { action: "downgrade", level: "C", target: 720, what: "shrink to 720p", freed_bytes: 500_000_000,
          freed_estimated: true, effects: "The picture is scaled down from 1080p to 720p.", current: true },
        { action: "downgrade", level: "C", target: 360, what: "shrink to 360p", freed_bytes: 800_000_000,
          freed_estimated: true, effects: "The picture is scaled down from 1080p to 360p.", current: false },
      ] };
      if (url.pathname === "/api/cleanup/marks/7/change") return { body: { ...shrink, ...JSON.parse(String(init?.body)),
        what: "shrink to 360p", changed_by: "anna" } };
      return undefined;
    });
    const user = userEvent.setup();
    render(<CleanupView />);
    await user.click(await screen.findByRole("button", { name: "Change Talk.mp4" }));
    const form = (await screen.findByRole("group", { name: "Change what happens to Talk.mp4" }));
    expect(within(form).getByRole("radio", { name: /^Shrink to 720p \(now\), frees about 500\.0 MB/ })).toBeChecked();
    const save = within(form).getByRole("button", { name: "Save change" });
    expect(save).toBeDisabled(); // already the one chosen: nothing to save
    expect(within(form).getAllByRole("radio")).toHaveLength(2);
    expect(within(form).queryByText(/warning/i)).toBeNull();

    await user.click(within(form).getByRole("radio", { name: /^Shrink to 360p, frees about 800\.0 MB/ }));
    await user.click(save);
    await waitFor(() => expect(screen.queryByRole("group", { name: "Change what happens to Talk.mp4" })).toBeNull());
    const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/marks/7/change"));
    expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ action: "downgrade", level: "C", target: 360 });
    expect(document.body.textContent).not.toMatch(/level/i); // the text shown to people never names a level
  });

test("the page says that what is carried out cannot be taken back, and has no bin", async () => {
  serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals() };
    return undefined;
  });
  render(<CleanupView />);
  expect(await screen.findByText(/Once carried out, it cannot be taken back/)).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Bin" })).toBeNull();
});

test("important proposals start unticked, and putting a proposal aside sends the chosen reminder days or never", async () => {
  const ordinary = mark(10, { path: "/home/Deck 10 (1).pdf" });
  const importantCopy = mark(11, { path: "/home/Contract (1).pdf", important: true });
  const fetch = serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return {
      body: proposals({ duplicates: [group("Contract.pdf", [ordinary, importantCopy])] }),
    };
    if (url.pathname === "/api/cleanup/marks/11/suppress") return { body: { ...importantCopy, status: "withdrawn" } };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);

  expect(await screen.findByRole("checkbox", { name: "Select Deck 10 (1).pdf" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Select Contract (1).pdf" })).not.toBeChecked();
  expect(screen.getByText("Important")).toBeInTheDocument();
  expect(screen.getByText("1 of 2 selected, freeing 1.2 MB")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Don't propose again for Contract (1).pdf" }));
  const form = screen.getByRole("group", { name: "Put Contract (1).pdf aside" });
  expect(within(form).getByRole("radio", { name: "30 days" })).toBeChecked();
  await user.click(within(form).getByRole("radio", { name: "Never propose again" }));
  await user.click(within(form).getByRole("button", { name: "Put aside" }));

  await waitFor(() => expect(screen.queryByRole("group", { name: "Put Contract (1).pdf aside" })).toBeNull());
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/marks/11/suppress"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ days: null });
});
