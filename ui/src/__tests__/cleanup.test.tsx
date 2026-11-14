import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { CleanupView } from "../views/CleanupView";
import { serve } from "./serve";

const mark = (id: number, extra: object = {}) => ({
  id, file_id: 100 + id, path: `/home/Deck ${id} (1).pdf`, place_name: "Personal drive", action: "delete", level: null, target: null,
  what: "delete", keep_path: `/team/Deck ${id}.pdf`, size_bytes: 1_200_000, why: "copy",
  reason: `an exact copy of Deck ${id}.pdf in Team site`,
  effects: `Nothing is lost: /team/Deck ${id}.pdf stays.`, freed_bytes: 1_200_000, freed_estimated: false,
  status: "proposed", proposed_by: "ffdrive", proposed_at: "2026-11-12T10:00:00Z", approved_by: null,
  approved_at: null, due_at: null, finished_at: null, outcome: null, changed_by: null, changed_at: null, ...extra,
});

type Copy = ReturnType<typeof mark>;

/** A duplicate group: the copy kept and the copies proposed for deletion. */
const group = (keep: string, copies: Copy[], extra: object = {}) => ({
  keep_path: `/team/${keep}`, keep_file_id: 1000 + copies[0].id, keep_bytes: 1_200_000, keep_place: "Team site",
  size_bytes: 1_200_000, files: 1 + copies.length, copies,
  freed_bytes: copies.reduce((sum, copy) => sum + copy.freed_bytes, 0), ...extra,
});

/** Opens every closed group tab, so its files show. */
async function openTabs(user: ReturnType<typeof userEvent.setup>) {
  for (const tab of await screen.findAllByRole("button", { expanded: false })) await user.click(tab);
}

const shrink720 = (id: number) => mark(id, {
  path: `/team/Talk ${id}.mp4`, action: "downgrade", level: "C", target: 720, what: "shrink to 720p", why: "large",
  keep_path: null, reason: "large: 3.2 GB", effects: "The picture is scaled down from 1080p to 720p.",
  freed_estimated: true });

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
    if (url.pathname === "/api/cleanup/approve") {
      const body = JSON.parse(String(init?.body));
      const deleted = (body.copies ?? []).filter((copy: { keep: boolean }) => !copy.keep);
      return { body: [...body.ids, ...deleted.map((copy: { file_id: number }) => copy.file_id)].map((id) => mark(id)) };
    }
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  await openTabs(user);
  expect(await screen.findByRole("checkbox", { name: "Select Deck 1.pdf" })).not.toBeChecked(); // kept by default
  expect(screen.getByRole("checkbox", { name: "Select Deck 1 (1).pdf" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Select Deck 3 (1).pdf" })).toBeChecked(); // the downgrade

  const summary = screen.getByRole("heading", { name: "Estimated storage freed" }).closest("section")!;
  expect(within(summary).getByText("About 3.6 MB across 3 files, 24.0% of scanned storage")).toBeInTheDocument();
  expect(within(summary).getByText("about 11.4 MB")).toBeInTheDocument();
  expect(screen.getByText("3 of 5 files to clean up, freeing about 3.6 MB")).toBeInTheDocument();
  expect(screen.getByText("Why: large: 3.2 GB.")).toBeInTheDocument();

  await user.click(screen.getByRole("checkbox", { name: "Select Deck 2 (1).pdf" })); // two copies of Deck 2 kept
  expect(within(summary).getByText("About 2.4 MB across 2 files, 16.0% of scanned storage")).toBeInTheDocument();
  expect(within(summary).getByText("about 12.6 MB")).toBeInTheDocument();
  expect(screen.getByText("2 of 5 files to clean up, freeing about 2.4 MB")).toBeInTheDocument();
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false); // nothing saved before approving

  await user.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => expect(screen.getByText("2 marks approved.")).toBeInTheDocument());
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/approve"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [3], copies: [
    { file_id: 1001, keep: true }, { file_id: 101, keep: false }, { file_id: 1002, keep: true },
    { file_id: 102, keep: true }] });
});

test("ffdrive leaves its copy to keep unticked; ticking every copy warns that nothing of the file is kept", async () => {
  const fetch = serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ duplicates: [
      group("Deck 1.pdf", [mark(1), mark(2, { path: "/home/Deck 1 (2).pdf" })])] }) };
    if (url.pathname === "/api/cleanup/approve") return { body: [mark(1), mark(2)] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  await openTabs(user);
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes.map((box) => [box.getAttribute("aria-label"), (box as HTMLInputElement).checked])).toEqual([
    ["Select Deck 1.pdf", false], ["Select Deck 1 (1).pdf", true], ["Select Deck 1 (2).pdf", true]]);
  expect(screen.getByText(/cleaning up 2 of 3/)).toBeInTheDocument();
  await user.click(screen.getByRole("checkbox", { name: "Select Deck 1.pdf" }));
  expect(screen.getByText(/every copy of this file is deleted when you approve/)).toBeInTheDocument();
  expect(screen.getByText("3 of 3 files to clean up, freeing 3.6 MB")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Approve" }));
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/approve"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [], copies: [
    { file_id: 1001, keep: false }, { file_id: 101, keep: false }, { file_id: 102, keep: false }] });
});

test("each group is a closed tab saying what it holds; opened, it shows its files, in the server's order",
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
          mark(8, { path: "/team/Townhall.mp4", action: "downgrade", level: "C", target: 720,
            size_bytes: 3_200_000_000, what: "shrink to 720p", why: "large", keep_path: null }),
        ],
        empty: [mark(6, { path: "/team/empty.txt", size_bytes: 0, freed_bytes: 0, why: "empty", keep_path: null,
          reason: "an empty file" })],
      }) };
      return undefined;
    });
    const user = userEvent.setup();
    render(<CleanupView />);
    const duplicates = (await screen.findByRole("heading", { name: "Duplicates" })).closest("section")!;
    const groups = within(duplicates).getAllByRole("heading", { level: 4 }).map((h) => h.textContent);
    expect(groups).toEqual(["Talk.mp4: 3 identical files", "Deck 3.pdf: 2 identical files"]);
    expect(within(duplicates).getByText("900.0 MB each · cleaning up 2 of 3, freeing 1.8 GB")).toBeInTheDocument();
    expect(within(duplicates).queryAllByRole("checkbox")).toHaveLength(0); // closed: only the tab and its line
    const downgrades = screen.getByRole("heading", { name: "Downgrades" }).closest("section")!;
    expect(within(downgrades).getAllByRole("heading", { level: 4 }).map((h) => h.textContent)).toEqual([
      "Larger than 1 GB", "Smaller than 10 MB"]);
    expect(within(downgrades).getByText("2 files · 2 selected, freeing 2.4 MB")).toBeInTheDocument();

    await openTabs(user);
    const keptRow = within(duplicates).getByRole("heading", { level: 5, name: "Talk.mp4" }).closest("li")!;
    expect(within(keptRow).getByText("Kept by default")).toBeInTheDocument();
    expect(within(keptRow).getByText("Team site · /team/Talk.mp4 · 1.2 MB")).toBeInTheDocument();
    expect(within(keptRow).getByRole("checkbox", { name: "Select Talk.mp4" })).not.toBeChecked();
    expect(within(duplicates).getAllByRole("checkbox").map((box) => box.getAttribute("aria-label"))).toEqual([
      "Select Talk.mp4", "Select Talk (1).mp4", "Select Talk (2).mp4", "Select Deck 3.pdf", "Select Deck 3 (1).pdf"]);

    expect(within(downgrades).getAllByRole("heading", { level: 5 }).map((h) => h.textContent)).toEqual([
      "Townhall.mp4", "Big.png", "Small.png"]);
    expect(within(downgrades).getByText("Personal drive · 8.0 MB · Proposed")).toBeInTheDocument();

    const empty = screen.getByRole("heading", { name: "Empty files" }).closest("section")!;
    expect(within(empty).getByRole("checkbox", { name: "Select empty.txt" })).toBeChecked();
    expect(screen.getByText("7 of 9 files to clean up, freeing 1.8 GB")).toBeInTheDocument();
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
    await openTabs(user);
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

const inBin = (extra: object = {}) => ({
  held_bytes: 2_639, days: { copies: 30, replaced: 90 },
  files: [{ mark_id: 6, kind: "copy", path: "/home/Deck 6 (1).pdf", place_name: "Personal drive", size_bytes: 2_639,
    binned_at: "2026-11-12T12:00:00Z", keep_until: "2026-12-12T12:00:00Z",
    pointer_path: "/home/Deck 6 (1).pdf.ffdrive.html", placed_path: null }],
  ...extra,
});

test("the bin shows the space it holds and until when each file can be restored, restores one, and sets its days",
  async () => {
    const fetch = serve((url, init) => {
      if (url.pathname === "/api/cleanup/stats") return { body: stats() };
      if (url.pathname === "/api/cleanup/marks") return { body: [] };
      if (url.pathname === "/api/cleanup/proposals") return { body: proposals() };
      if (url.pathname === "/api/cleanup/bin") return { body: inBin() };
      if (url.pathname === "/api/cleanup/restore") return { body: [mark(6, { status: "restored" })] };
      if (url.pathname === "/api/cleanup/bin/days") return { body: JSON.parse(String(init?.body)) };
      return undefined;
    });
    const user = userEvent.setup();
    render(<CleanupView />);
    const bin = (await screen.findByRole("heading", { name: "Bin" })).closest("section")!;
    expect(await within(bin).findByText("The bin holds 2.6 KB in 1 file.")).toBeInTheDocument();
    expect(within(bin).getByText("Personal drive · 2.6 KB · can be restored until 12 Dec 2026")).toBeInTheDocument();
    expect(screen.getByText(/copies and empty files for 30 days, originals replaced by a smaller version for 90/))
      .toBeInTheDocument();

    await user.click(within(bin).getByRole("button", { name: "Restore Deck 6 (1).pdf" }));
    await waitFor(() => expect(screen.getByText("1 mark restored.")).toBeInTheDocument());
    const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/restore"));
    expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [6] });

    const copies = within(bin).getByLabelText("Copies and empty files, days");
    await user.clear(copies);
    await user.type(copies, "45");
    await user.click(within(bin).getByRole("button", { name: "Save days" }));
    await waitFor(() => expect(within(bin).getByText(
      "The bin now keeps copies and empty files 45 days, and replaced originals 90.")).toBeInTheDocument());
    const days = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/bin/days"));
    expect([days?.[1]?.method, JSON.parse(String(days?.[1]?.body))]).toEqual(["PUT", { copies: 45, replaced: 90 }]);
  });

test("an empty bin says so", async () => {
  serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals() };
    if (url.pathname === "/api/cleanup/bin") return { body: inBin({ held_bytes: 0, files: [] }) };
    return undefined;
  });
  render(<CleanupView />);
  const bin = (await screen.findByRole("heading", { name: "Bin" })).closest("section")!;
  expect(await within(bin).findByText("The bin is empty.")).toBeInTheDocument();
});

test("approve and carry out now, owner notices keep original, and departing person's files work in plain words", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ duplicates: [group("Deck 1.pdf", [mark(1)])] }) };
    if (url.pathname === "/api/cleanup/approve-and-run") {
      return { body: [mark(1, { status: "done", outcome: "deleted; /team/Deck 1.pdf stays" })] };
    }    if (url.pathname === "/api/cleanup/notices") {
      return {
        body: [
          {
            owner: "anna",
            files: 1,
            downgrades: 1,
            deletions: 0,
            freed_bytes: 500_000_000,
            freed_estimated: true,
            earliest_due_at: "2026-11-25T10:00:00Z",
            message: "Notice for anna",
            items: [
              {
                mark_id: 9,
                path: "/home/anna/Townhall.mp4",
                place_name: "Personal drive",
                action: "downgrade",
                what: "shrink to 720p",
                effects: "Scaled to 720p.",
                keep_path: null,
                freed_bytes: 500_000_000,
                freed_estimated: true,
                status: "approved",
                due_at: "2026-11-25T10:00:00Z",
              },
            ],
          },
        ],
      };
    }
    if (url.pathname === "/api/cleanup/keep") return { body: [mark(9, { status: "withdrawn" })] };
    if (url.pathname === "/api/cleanup/leaver/targets") {
      return {
        body: {
          owners: [{ owner: "erik", files: 2, bytes: 3_000_000 }],
          places: [{ name: "Erik drive", kind: "personal_drive", files: 2, bytes: 3_000_000 }],
        },
      };
    }
    if (url.pathname === "/api/cleanup/leaver") {
      return {
        body: {
          owner: "erik",
          place: null,
          total_files: 2,
          total_bytes: 3_000_000,
          safe_freed_bytes: 1_200_000,
          only_copies_bytes: 1_800_000,
          safe_to_remove: [
            {
              file_id: 11,
              path: "/erik/Deck 1 (copy).pdf",
              place_name: "Erik drive",
              size_bytes: 1_200_000,
              sha256: "abc",
              keep_file_id: 2,
              keep_path: "/team/Deck 1.pdf",
              keep_place: "Team site",
              reason: "exact copy in Team site",
              already_marked: false,
            },
          ],
          only_copies: [
            {
              file_id: 12,
              path: "/erik/Handover Notes.pdf",
              place_name: "Erik drive",
              size_bytes: 1_800_000,
              content_id: null,
              in_library: false,
              important: false,
            },
          ],
          unreadable: [],
        },
      };
    }
    if (url.pathname === "/api/cleanup/leaver/propose" && init?.method === "POST") {
      return {
        body: {
          report: {
            owner: "erik",
            place: null,
            total_files: 2,
            total_bytes: 3_000_000,
            safe_freed_bytes: 1_200_000,
            only_copies_bytes: 1_800_000,
            safe_to_remove: [],
            only_copies: [],
            unreadable: [],
          },
          added: [mark(21, { why: "leaver" })],
        },
      };
    }
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);

  await user.click(await screen.findByRole("button", { name: "Approve & carry out now" }));
  await waitFor(() => expect(screen.getByText("1 carried out right away.")).toBeInTheDocument());
  const ran = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/approve-and-run"));
  expect(JSON.parse(String(ran?.[1]?.body))).toEqual({ ids: [], copies: [
    { file_id: 1001, keep: true }, { file_id: 101, keep: false }] });

  const noticesSection = screen.getByRole("heading", { name: "Owner notices" }).closest("section")!;
  expect(within(noticesSection).getByText("Owner: anna")).toBeInTheDocument();
  await user.click(within(noticesSection).getByRole("button", { name: "Keep original Townhall.mp4" }));
  await waitFor(() => expect(screen.getByText("1 original kept; its clean-up mark was withdrawn.")).toBeInTheDocument());

  const leaverSection = screen.getByRole("heading", { name: "Departing person's files" }).closest("section")!;
  await user.click(within(leaverSection).getByRole("button", { name: "Check files" }));
  expect(await within(leaverSection).findByText(/1 file safe to remove \(freeing 1\.2 MB\)/)).toBeInTheDocument();
  expect(within(leaverSection).getByText("Handover Notes.pdf")).toBeInTheDocument();
  await user.click(within(leaverSection).getByRole("button", { name: "Propose deleting safe copies" }));
  await waitFor(() =>
    expect(within(leaverSection).getByText("1 proposal added for safe copies; unique files stay untouched.")).toBeInTheDocument(),
  );
  expect(document.body.textContent).not.toMatch(/level/i);
});

test("verified video sub-clips show their parent time window in proposals and waiting marks", async () => {
  const sub = mark(30, {
    path: "/home/Cut_30m.mp4",
    keep_path: "/team/Master_60m.mp4",
    keep_offset_s: 600,
    keep_end_s: 2400,
    size_bytes: 250_000_000,
    freed_bytes: 250_000_000,
    why: "subclip",
    reason: "a 30:00 sub-clip fully contained in Master_60m.mp4 (10:00–40:00)",
    effects: "Nothing is lost: slides and speech are verified in /team/Master_60m.mp4, and a pointer to 10:00 is left in its place.",
  });
  serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [sub] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ subclips: [sub] }) };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  expect(await screen.findByRole("heading", { name: "Video sub-clips" })).toBeInTheDocument();
  expect(screen.getByText("1 file · 1 selected, freeing 250.0 MB")).toBeInTheDocument();
  await openTabs(user);
  expect(screen.getByText("Parent window: 10:00–40:00 in Master_60m.mp4")).toBeInTheDocument();
});

test("declining with ask again sends the number of days", async () => {
  const fetch = serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") {
      return { body: [mark(9, { status: "declined", ask_again_at: "2026-12-13T10:00:00Z" })] };
    }
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ downgrades: [shrink720(1)] }) };
    if (url.pathname === "/api/cleanup/decline") {
      return { body: [mark(1, { status: "declined", ask_again_at: "2026-12-13T10:00:00Z" })] };
    }
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  const select = await screen.findByLabelText("When declined, ask again");
  await user.selectOptions(select, "30");
  await user.click(screen.getByRole("button", { name: "Decline selected" }));
  await waitFor(() => expect(screen.getByText("1 mark declined.")).toBeInTheDocument());
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/decline"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [1], ask_again_days: 30 });
  expect(screen.getByText(/Declined, asks again on 13 Dec 2026/)).toBeInTheDocument();
});

test("declining as before sends only the ids", async () => {
  const fetch = serve((url) => {
    if (url.pathname === "/api/cleanup/stats") return { body: stats() };
    if (url.pathname === "/api/cleanup/marks") return { body: [] };
    if (url.pathname === "/api/cleanup/proposals") return { body: proposals({ downgrades: [shrink720(1)] }) };
    if (url.pathname === "/api/cleanup/decline") return { body: [mark(1, { status: "declined" })] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<CleanupView />);
  await screen.findByLabelText("When declined, ask again");
  await user.click(screen.getByRole("button", { name: "Decline selected" }));
  await waitFor(() => expect(screen.getByText("1 mark declined.")).toBeInTheDocument());
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/cleanup/decline"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ ids: [1] });
});
