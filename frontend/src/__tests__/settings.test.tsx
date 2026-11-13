import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { SettingsView } from "../views/SettingsView";
import { serve } from "./serve";

const SETTINGS = {
  large_bytes: { recording: 200_000_000, pdf: 20_000_000, document: 20_000_000, image: 5_000_000, other: 100_000_000 },
  leave_alone_from: 0.5, skip_rules: ["node_modules"], important_rules: [], changed_by: null,
  changed_at: null,
};

test("the rules show as they are saved, and saving sends the sizes in bytes and one rule a line", async () => {
  const fetch = serve((url, init) => {
    if (url.pathname === "/api/settings" && init?.method === "PUT") {
      return { body: { ...JSON.parse(String(init.body)), changed_by: "anna", changed_at: "2026-11-12T11:00:00Z" } };
    }
    if (url.pathname === "/api/settings") return { body: SETTINGS };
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
    return undefined;
  });
  const user = userEvent.setup();
  render(<SettingsView />);
  await user.type(await screen.findByLabelText("Important: proposals for them start unticked"), "*");
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The important rule '*' would take in every file");
  expect(screen.queryByText("Settings saved. The clean-up proposals follow them now.")).toBeNull();
});
