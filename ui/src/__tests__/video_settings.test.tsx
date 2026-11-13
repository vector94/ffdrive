import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import App from "../App";
import type { VideoSettingsBody, VideoSettingsReply } from "../api/client";
import { serve } from "./serve";

afterEach(() => {
  window.location.hash = "";
});

const INITIAL_VIDEO: VideoSettingsReply = {
  video_engine: "stretches",
  available_engines: ["sections", "stretches"],
  timeline_fps: 2.0,
  timeline_width: 640,
  min_stretch_s: 3.0,
  min_subhold_s: 2.0,
  occlusion_bridge_s: 6.0,
  merge_builds: true,
};

function setupSettingsServer(initial: VideoSettingsReply = INITIAL_VIDEO) {
  let state = { ...initial };
  const puts: VideoSettingsBody[] = [];

  serve((url, init) => {
    if (url.pathname === "/api/me") return { body: { name: "Asif", role: "admin" } }; // Settings is an admin's page
    if (url.pathname === "/api/health") {
      return { body: { postgres: "ok", message: "The database is running." } };
    }
    if (url.pathname === "/api/savings") {
      return {
        body: {
          before_bytes: 0,
          after_bytes: 0,
          saved_bytes: 0,
          saved_share: 0,
          by_cause: {},
          own_data_bytes: 0,
        },
      };
    }
    if (url.pathname === "/api/jobs") return { body: [] };
    if (url.pathname === "/api/settings/video") {
      if (init?.method === "PUT") {
        const parsed = JSON.parse(String(init.body)) as VideoSettingsBody;
        puts.push(parsed);
        state = { ...state, ...parsed };
      }
      return { body: state };
    }
    return undefined;
  });

  return { puts };
}

test("settings view loads video options, switches presets, edits all 6 knobs, and saves", async () => {
  const { puts } = setupSettingsServer();
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  expect(await screen.findByRole("heading", { level: 1, name: "Settings" })).toBeInTheDocument();

  const engineSelect = await screen.findByLabelText("Video engine");
  expect(engineSelect).toHaveValue("stretches");

  await user.selectOptions(engineSelect, "sections");
  await user.selectOptions(screen.getByLabelText("Scan detail preset"), "thorough");

  expect(screen.getByLabelText("Skim rate (snapshots / sec)")).toHaveValue(6);
  expect(screen.getByLabelText("Skim width (pixels)")).toHaveValue(960);

  const minHold = screen.getByLabelText("Minimum slide hold (seconds)");
  await user.clear(minHold);
  await user.type(minHold, "2.5");

  const subhold = screen.getByLabelText("Fast-click rescue hold (seconds)");
  await user.clear(subhold);
  await user.type(subhold, "1.5");

  const bridge = screen.getByLabelText("Interruption bridge (seconds)");
  await user.clear(bridge);
  await user.type(bridge, "4");

  await user.click(screen.getByLabelText(/Combine slide build-up clicks/));

  await user.click(screen.getByRole("button", { name: "Save settings" }));

  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]).toEqual({
    video_engine: "sections",
    timeline_fps: 6.0,
    timeline_width: 960,
    min_stretch_s: 2.5,
    min_subhold_s: 1.5,
    occlusion_bridge_s: 4.0,
    merge_builds: false,
  });
  expect(await screen.findByText(/Saved to ffdrive\.toml/)).toBeInTheDocument();
});

test("settings view shows custom preset when skim rate is non-standard and resets defaults", async () => {
  setupSettingsServer({ ...INITIAL_VIDEO, video_engine: "sections", timeline_fps: 3.5, timeline_width: 800, merge_builds: false });
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  const preset = await screen.findByLabelText("Scan detail preset");
  expect(preset).toHaveValue("custom");

  await user.click(screen.getByRole("button", { name: "Reset section defaults" }));
  expect(preset).toHaveValue("fast");
  expect(screen.getByLabelText("Skim rate (snapshots / sec)")).toHaveValue(2);
  expect(screen.getByLabelText("Skim width (pixels)")).toHaveValue(640);
  expect(screen.getByLabelText(/Combine slide build-up clicks/)).toBeChecked();
});

test("settings view rejects out-of-range skim width before calling the server", async () => {
  const { puts } = setupSettingsServer();
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  const widthInput = await screen.findByLabelText("Skim width (pixels)");
  await user.clear(widthInput);
  await user.type(widthInput, "200");
  await user.click(screen.getByRole("button", { name: "Save settings" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/between 320 and 1280/);
  expect(puts).toHaveLength(0);
});
