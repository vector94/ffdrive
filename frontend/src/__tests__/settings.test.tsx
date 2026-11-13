import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { SettingsView } from "../views/SettingsView";
import { serve } from "./serve";

const SETTINGS = {
  large_bytes: { recording: 200_000_000, pdf: 20_000_000, document: 20_000_000, image: 5_000_000, other: 100_000_000 },
  leave_alone_from: 0.5, skip_rules: ["node_modules"], important_rules: [], changed_by: null,
  changed_at: null,
};
const schedule = (extra: object = {}) => ({
  name: "Team site", root: "/team", scan_every_hours: null, scan_when_full_percent: null,
  scanned_at: "2026-11-12T10:00:00Z", last_auto_scan: null, drive_full_percent: 73.4, ...extra,
});

test("the rules show as they are saved, and saving sends the sizes in bytes and one rule a line", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/settings" && init?.method === "PUT") {
      return { body: { ...JSON.parse(String(init.body)), changed_by: "anna", changed_at: "2026-11-12T11:00:00Z" } };
    }
    if (url.pathname === "/api/settings") return { body: SETTINGS };
    if (url.pathname === "/api/settings/scans") return { body: [schedule()] };
    if (url.pathname === "/api/settings/access") return { body: [] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<SettingsView />);
  const pdfs = await screen.findByLabelText("PDFs (MB)");
  expect(pdfs).toHaveValue(20);
  expect(screen.getByLabelText("Skip: never scanned")).toHaveValue("node_modules");

  await user.clear(pdfs);
  await user.type(pdfs, "50");
  const cutoff = screen.getByLabelText("Importance below which a file is proposed for a downgrade (0 to 1)");
  await user.clear(cutoff);
  await user.type(cutoff, "0.4");
  await user.type(screen.getByLabelText("Skip: never scanned"), "\n*.tmp\n\n");
  await user.type(screen.getByLabelText("Important: proposals for them start unticked"), "*contract*\nResumes/");
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByText("Settings saved. The clean-up proposals follow them now.")).toBeInTheDocument();
  expect(screen.getByText(/^Last saved by anna on /)).toBeInTheDocument();
  const sent = fetch.mock.calls.find(([input, init]) => String(input).endsWith("/api/settings") && init?.method === "PUT");
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({
    large_bytes: { ...SETTINGS.large_bytes, pdf: 50_000_000 }, leave_alone_from: 0.4,
    skip_rules: ["node_modules", "*.tmp"], important_rules: ["*contract*", "Resumes/"],
  });
});

test("an access log is imported, and the page says what was recorded and which paths were not scanned", async () => {
  const fetch = serve((url) => {
    if (url.pathname === "/api/settings") return { body: SETTINGS };
    if (url.pathname === "/api/settings/scans") return { body: [] };
    if (url.pathname === "/api/settings/access") return { body: [] };
    if (url.pathname === "/api/settings/access-log") return { body: { lines: 3, recorded: 2, repeated: 0, unknown: 1,
      unknown_examples: ["/elsewhere/x.pdf"] } };
    return undefined;
  });
  const user = userEvent.setup();
  render(<SettingsView />);
  expect(await screen.findByText("importance = 1 − (1 − changed) × (1 − opened)")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Import" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Choose the access log to import first.");
  await user.upload(screen.getByLabelText("Access log (CSV)"), new File(["path,time\n"], "access.csv", { type: "text/csv" }));
  await user.click(screen.getByRole("button", { name: "Import" }));
  expect(await screen.findByText("3 lines: 2 openings recorded, 0 imported before, 1 not a scanned file. "
    + "Not scanned: /elsewhere/x.pdf.")).toBeInTheDocument();
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/settings/access-log"))?.[1]?.body;
  expect((sent as FormData).get("log")).toBeInstanceOf(File);
});

test("settings the server refuses say why, and nothing is said to be saved", async () => {
  serve((url, init) => {
    if (url.pathname === "/api/settings" && init?.method === "PUT") {
      return { status: 422, body: { detail: "the important rule '*' would take in every file" } };
    }
    if (url.pathname === "/api/settings") return { body: SETTINGS };
    if (url.pathname === "/api/settings/scans") return { body: [] };
    if (url.pathname === "/api/settings/access") return { body: [] };
    return undefined;
  });
  const user = userEvent.setup();
  render(<SettingsView />);
  await user.type(await screen.findByLabelText("Important: proposals for them start unticked"), "*");
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The important rule '*' would take in every file");
  expect(screen.queryByText("Settings saved. The clean-up proposals follow them now.")).toBeNull();
  expect(screen.getByText("No place scanned yet. Scan one on the Storage page.")).toBeInTheDocument();
});

test("each place shows how full its drive is and saves its own automatic scans", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/settings") return { body: SETTINGS };
    if (url.pathname === "/api/settings/access") return { body: [{ name: "Team site", viewers: ["*"] }, { name: "HR", viewers: ["hr-team"] }] };
    if (url.pathname.startsWith("/api/settings/access/")) {
      return { body: { name: "HR", ...JSON.parse(String(init?.body)) } };
    }
    if (url.pathname === "/api/settings/scans") return {
      body: [
        schedule({
          last_auto_scan: "12 Nov 2026 11:00: scanned because its timed scan every day was due: 3 files, 0 new, "
            + "0 changed, 0 removed",
        }),
        schedule({ name: "Old share", root: "/gone", drive_full_percent: null, scanned_at: null }),
      ],
    };
    if (url.pathname.startsWith("/api/settings/scans/")) return { body: schedule(JSON.parse(String(init?.body))) };
    return undefined;
  });
  const user = userEvent.setup();
  render(<SettingsView />);
  const team = (await screen.findByRole("heading", { name: "Team site" })).closest("li")!;
  expect(within(team).getByText(/^Its drive is 73% full · last scanned /)).toBeInTheDocument();
  expect(within(team).getByText(/^Last scan by itself: 12 Nov 2026 11:00: scanned because/)).toBeInTheDocument();
  const old = screen.getByRole("heading", { name: "Old share" }).closest("li")!;
  expect(within(old).getByText("Its folder cannot be found · last scanned never")).toBeInTheDocument();

  await user.type(within(team).getByLabelText("Scan every … hours"), "24");
  await user.type(within(team).getByLabelText("Scan when the drive is … % full"), "85");
  await user.click(within(team).getByRole("button", { name: "Save the scans of Team site" }));
  await waitFor(() => expect(fetch.mock.calls.some(([input]) => String(input).endsWith("/api/settings/scans/Team%20site")))
    .toBe(true));
  const sent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/settings/scans/Team%20site"));
  expect(JSON.parse(String(sent?.[1]?.body))).toEqual({ scan_every_hours: 24, scan_when_full_percent: 85 });

  const hrAccess = screen.getByLabelText("Who may view HR");
  expect(hrAccess).toHaveValue("hr-team");
  await user.clear(hrAccess);
  await user.type(hrAccess, "hr-team, leadership");
  await user.click(screen.getByRole("button", { name: "Save who may view HR" }));
  await waitFor(() => expect(fetch.mock.calls.some(([input]) => String(input).endsWith("/api/settings/access/HR")))
    .toBe(true));
  const accessSent = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/settings/access/HR"));
  expect(JSON.parse(String(accessSent?.[1]?.body))).toEqual({ viewers: ["hr-team", "leadership"] });
});
