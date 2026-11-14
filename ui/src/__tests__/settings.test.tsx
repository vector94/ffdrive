import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { SettingsView } from "../views/SettingsView";
import { serve } from "./serve";

const SETTINGS = {
  rules: {
    unchanged_days: 90,
    leave_alone_from: 0.7,
    large_bytes: { recording: 500_000_000, pdf: 25_000_000, image: 5_000_000 },
    protected_places: [],
    important_globs: ["*contract*"],
    auto_approve_subclips: true,
    precise_after_days: 365,
    precise_min_share: 0.25,
    rebuilt_max_bytes: 2_000_000_000,
    changed_by: null,
    changed_at: null,
  },
  bin_days: { copies: 30, replaced: 90 },
  places: [
    { name: "Team site", kind: "shared_site", principals: ["*"] },
    { name: "HR Vault", kind: "shared_site", principals: ["hr-lead"] },
  ],
};

test("settings previews rule impact, saves rules, unlocks important files, and updates place access", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/settings" && (!init?.method || init.method === "GET")) {
      return { body: SETTINGS };
    }
    if (url.pathname === "/api/cleanup/important" && (!init?.method || init.method === "GET")) {
      return {
        body: [
          {
            file_id: 5,
            path: "/shares/team/Master Agreement.pdf",
            place_name: "Team site",
            size_bytes: 4_200_000,
            owner: "anna",
            important: true,
            important_note: "Signed contract",
          },
        ],
      };
    }
    if (url.pathname === "/api/settings/rules/preview" && init?.method === "POST") {
      return {
        body: {
          would_propose_files: 6,
          would_propose_bytes: 1_800_000_000,
          protected_files: 3,
          protected_bytes: 950_000_000,
        },
      };
    }
    if (url.pathname === "/api/settings/rules" && init?.method === "PUT") {
      return { body: { ...SETTINGS.rules, ...JSON.parse(String(init.body)) } };
    }
    if (url.pathname === "/api/cleanup/important" && init?.method === "POST") {
      const payload = JSON.parse(String(init.body));
      return {
        body: {
          file_id: 5,
          path: payload.path,
          place_name: "Team site",
          size_bytes: 4_200_000,
          owner: "anna",
          important: payload.important,
          important_note: payload.note ?? null,
        },
      };
    }
    if (url.pathname === "/api/settings/places-access" && init?.method === "PUT") {
      const payload = JSON.parse(String(init.body));
      return { body: { name: payload.name, principals: payload.principals, affected_contents: 4 } };
    }
    if (url.pathname === "/api/settings/scans") return { body: [] };
    return undefined;
  });

  const user = userEvent.setup();
  render(<SettingsView />);

  const rulesSection = (await screen.findByRole("heading", { name: "Clean-up & importance rules" })).closest("section")!;
  expect(within(rulesSection).getByRole("checkbox", { name: "Auto-approve verified video sub-clips" })).toBeChecked();
  await user.click(within(rulesSection).getByRole("checkbox", { name: "Protect HR Vault" }));
  const share = within(rulesSection).getByLabelText("At least this much of it repeats (%)");
  expect(share).toHaveValue(25);
  await user.clear(share);
  await user.type(share, "40");
  await user.click(within(rulesSection).getByRole("button", { name: "Preview impact" }));
  expect(
    await within(rulesSection).findByText("Preview: would propose 6 files (freeing 1.8 GB) and protect 3 files (950.0 MB)."),
  ).toBeInTheDocument();

  await user.click(within(rulesSection).getByRole("button", { name: "Save rules" }));
  await waitFor(() =>
    expect(within(rulesSection).getByText("Clean-up rules saved and proposals refreshed.")).toBeInTheDocument(),
  );
  const putRules = fetch.mock.calls.find(([input, init]) => String(input).endsWith("/api/settings/rules") && init?.method === "PUT");
  expect(JSON.parse(String(putRules?.[1]?.body))).toMatchObject({
    protected_places: ["HR Vault"], precise_after_days: 365, precise_min_share: 0.4, rebuilt_max_bytes: 2_000_000_000,
  });

  const importantSection = screen.getByRole("heading", { name: "Files locked as important" }).closest("section")!;
  expect(within(importantSection).getByText(/Signed contract/)).toBeInTheDocument();
  await user.click(within(importantSection).getByRole("button", { name: "Unlock Master Agreement.pdf" }));
  await waitFor(() => expect(within(importantSection).getByText("Master Agreement.pdf is unlocked.")).toBeInTheDocument());

  const accessSection = screen.getByRole("heading", { name: "Who can open each place" }).closest("section")!;
  const hrInput = within(accessSection).getByLabelText("Access for HR Vault");
  await user.clear(hrInput);
  await user.type(hrInput, "hr-lead, legal");
  await user.click(within(accessSection).getByRole("button", { name: "Save access for HR Vault" }));
  await waitFor(() =>
    expect(within(accessSection).getByText("Access saved for HR Vault (4 indexed items updated).")).toBeInTheDocument(),
  );
  const putAccess = fetch.mock.calls.find(([input]) => String(input).endsWith("/api/settings/places-access"));
  expect(JSON.parse(String(putAccess?.[1]?.body))).toEqual({ name: "HR Vault", principals: ["hr-lead", "legal"] });
});

test("the rules say who changed them last", async () => {
  let changed = false;
  serve((url, init) => {
    if (url.pathname === "/api/settings" && (!init?.method || init.method === "GET")) {
      return {
        body: changed
          ? {
              ...SETTINGS,
              rules: { ...SETTINGS.rules, changed_by: "admin", changed_at: "2026-11-13T09:30:00Z" },
            }
          : SETTINGS,
      };
    }
    if (url.pathname === "/api/cleanup/important") return { body: [] };
    if (url.pathname === "/api/settings/scans") return { body: [] };
    return undefined;
  });

  const { unmount } = render(<SettingsView />);
  expect(await screen.findByText("Not changed yet: these are ffdrive's defaults.")).toBeInTheDocument();
  unmount();

  changed = true;
  render(<SettingsView />);
  expect(await screen.findByText("Last changed by admin on 13 Nov 2026")).toBeInTheDocument();
});

test("the access log section imports a file and says what it recorded", async () => {
  serve((url, init) => {
    if (url.pathname === "/api/settings" && (!init?.method || init.method === "GET")) return { body: SETTINGS };
    if (url.pathname === "/api/cleanup/important") return { body: [] };
    if (url.pathname === "/api/settings/access-log" && init?.method === "POST") {
      return {
        body: {
          lines: 3,
          recorded: 2,
          repeated: 0,
          unknown: 1,
          unknown_examples: ["/elsewhere/x.pdf"],
        },
      };
    }
    if (url.pathname === "/api/settings/scans") return { body: [] };
    return undefined;
  });

  const user = userEvent.setup();
  render(<SettingsView />);
  const input = await screen.findByLabelText("Access log (CSV)");
  await user.upload(input, new File(["path,time\n/a,2026-11-10T09:00:00Z\n"], "audit.csv", { type: "text/csv" }));
  await user.click(screen.getByRole("button", { name: "Import" }));
  expect(
    await screen.findByText(
      "Read 3 lines: 2 openings recorded, 0 already known, 1 for files not scanned, such as /elsewhere/x.pdf.",
    ),
  ).toBeInTheDocument();
});

test("automatic scans save a place's schedule", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/settings" && (!init?.method || init.method === "GET")) return { body: SETTINGS };
    if (url.pathname === "/api/cleanup/important") return { body: [] };
    if (url.pathname === "/api/settings/scans" && (!init?.method || init.method === "GET")) {
      return {
        body: [
          {
            name: "Team site",
            root: "/shares/team",
            scan_every_hours: null,
            size_limit_bytes: null,
            scan_when_full_percent: null,
            scanned_at: "2026-11-12T10:00:00Z",
            measured_bytes: null,
            measured_at: null,
            last_auto_scan: null,
            full_percent: null,
            fullness: null,
          },
        ],
      };
    }
    if (url.pathname === "/api/settings/scans/Team%20site" && init?.method === "PUT") {
      const payload = JSON.parse(String(init.body));
      return {
        body: {
          name: "Team site",
          root: "/shares/team",
          scan_every_hours: payload.scan_every_hours,
          size_limit_bytes: payload.size_limit_bytes,
          scan_when_full_percent: payload.scan_when_full_percent,
          scanned_at: "2026-11-12T10:00:00Z",
          measured_bytes: payload.size_limit_bytes ? 0 : null,
          measured_at: payload.size_limit_bytes ? "2026-11-13T10:00:00Z" : null,
          last_auto_scan: null,
          full_percent: payload.size_limit_bytes ? 0 : null,
          fullness: payload.size_limit_bytes ? "0% of its 2.0 GB limit" : null,
        },
      };
    }
    return undefined;
  });

  const user = userEvent.setup();
  render(<SettingsView />);
  const group = await screen.findByRole("group", { name: "Team site" });
  expect(within(group).getByText("No automatic scan yet.")).toBeInTheDocument();
  expect(within(group).getByText("Not measured yet.")).toBeInTheDocument();

  const hours = within(group).getByLabelText("Scan every (hours)");
  const limit = within(group).getByLabelText("Storage limit (GB)");
  const full = within(group).getByLabelText("Scan when this full (%)");

  await user.type(hours, "24");
  await user.type(limit, "2");
  await user.type(full, "90");
  await user.click(within(group).getByRole("button", { name: "Save" }));

  await waitFor(() => {
    const put = fetch.mock.calls.find(([input, init]) => String(input).includes("/api/settings/scans/") && init?.method === "PUT");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      scan_every_hours: 24,
      size_limit_bytes: 2_000_000_000,
      scan_when_full_percent: 90,
    });
  });

  await user.clear(hours);
  await user.clear(limit);
  await user.clear(full);
  await user.click(within(group).getByRole("button", { name: "Save" }));

  await waitFor(() => {
    const puts = fetch.mock.calls.filter(([input, init]) => String(input).includes("/api/settings/scans/") && init?.method === "PUT");
    expect(JSON.parse(String(puts.at(-1)?.[1]?.body))).toEqual({
      scan_every_hours: null,
      size_limit_bytes: null,
      scan_when_full_percent: null,
    });
  });
});
