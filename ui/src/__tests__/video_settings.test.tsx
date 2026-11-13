import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import App from "../App";
import type { VideoSettingsBody, VideoSettingsReply } from "../api/client";
import { serve } from "./serve";

afterEach(() => {
  window.location.hash = "";
});

const INITIAL_VIDEO: VideoSettingsReply = {
  video_engine: "mint",
  engines: [
    { name: "mint", role: "Fast, lightweight still-frame baseline" },
    { name: "ginger", role: "Multi-layout, PiP and overlay-aware CV" },
    { name: "pepper", role: "Speech + CV + LLM chapter planner and shot filter" },
    { name: "saffron", role: "Autonomous agentic video curator" },
  ],
  ginger: {
    timeline_fps: 2.0,
    timeline_width: 640,
    min_stretch_s: 3.0,
    min_subhold_s: 2.0,
    occlusion_bridge_s: 6.0,
    merge_builds: true,
    use_attention: true,
  },
  pepper: {
    use_llm: true,
    llm_model: "llama3.1:8b",
    ollama_url: "http://127.0.0.1:11434",
  },
  saffron: {
    use_vlm: true,
    vlm_model: "gemma4:e4b-it-qat",
    ollama_url: "http://127.0.0.1:11434",
    max_vlm_calls: 12,
    read_diagrams: true,
    rescue_spoken_gaps: true,
    min_stretch_s: 3.0,
  },
};

function setupSettingsServer(
  initial: VideoSettingsReply = INITIAL_VIDEO,
  putError?: { status: number; detail: string },
) {
  let state: VideoSettingsReply = structuredClone(initial);
  const puts: VideoSettingsBody[] = [];

  serve((url, init) => {
    if (url.pathname === "/api/me") return { body: { name: "Asif", role: "admin" } };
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
        if (putError) {
          return { status: putError.status, body: { detail: putError.detail } };
        }
        state = {
          ...state,
          video_engine: parsed.video_engine,
          ginger: parsed.ginger ?? state.ginger,
          pepper: parsed.pepper ?? state.pepper,
          saffron: parsed.saffron ?? state.saffron,
        };
      }
      return { body: state };
    }
    return undefined;
  });

  return { puts };
}

test("engine picker lists the four engines with their roles in order and mint shows no option fields", async () => {
  setupSettingsServer();
  window.location.hash = "#/settings";
  render(<App />);

  const group = await screen.findByRole("group", { name: "Video engine" });
  const radios = within(group).getAllByRole("radio");
  expect(radios).toHaveLength(4);
  expect(radios[0]).toHaveAccessibleName(/mint.*Fast, lightweight still-frame baseline/i);
  expect(radios[1]).toHaveAccessibleName(/ginger.*Multi-layout, PiP and overlay-aware CV/i);
  expect(radios[2]).toHaveAccessibleName(/pepper.*Speech \+ CV \+ LLM chapter planner and shot filter/i);
  expect(radios[3]).toHaveAccessibleName(/saffron.*Autonomous agentic video curator/i);
  expect(radios[0]).toBeChecked();

  expect(screen.getByText("mint has no options.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Skim rate (snapshots / sec)")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Language model (Ollama)")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Vision-language model (Ollama)")).not.toBeInTheDocument();
});

test("choosing pepper shows its three fields and saves pepper edits while keeping ginger and saffron as loaded", async () => {
  const { puts } = setupSettingsServer();
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  const group = await screen.findByRole("group", { name: "Video engine" });
  await user.click(within(group).getByRole("radio", { name: /^pepper\b/i }));

  expect(screen.queryByText("mint has no options.")).not.toBeInTheDocument();
  const useLlm = screen.getByLabelText("Plan the talk with a language model");
  const modelInput = screen.getByLabelText("Language model (Ollama)");
  const urlInput = screen.getByLabelText("Ollama address");

  expect(useLlm).toBeChecked();
  expect(modelInput).toHaveValue("llama3.1:8b");
  expect(urlInput).toHaveValue("http://127.0.0.1:11434");

  await user.click(useLlm);
  await user.clear(modelInput);
  await user.type(modelInput, "gemma4:e4b-it-qat");
  await user.click(screen.getByRole("button", { name: "Save settings" }));

  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]).toEqual({
    video_engine: "pepper",
    ginger: INITIAL_VIDEO.ginger,
    pepper: {
      use_llm: false,
      llm_model: "gemma4:e4b-it-qat",
      ollama_url: "http://127.0.0.1:11434",
    },
    saffron: INITIAL_VIDEO.saffron,
  });
  expect(await screen.findByText(/Saved to ffdrive\.toml/)).toBeInTheDocument();
});

test("choosing saffron shows its seven fields and refuses negative model calls before calling the server", async () => {
  const { puts } = setupSettingsServer();
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  const group = await screen.findByRole("group", { name: "Video engine" });
  await user.click(within(group).getByRole("radio", { name: /^saffron\b/i }));

  expect(screen.getByLabelText("Use the vision-language model")).toBeChecked();
  expect(screen.getByLabelText("Vision-language model (Ollama)")).toHaveValue("gemma4:e4b-it-qat");
  expect(screen.getByLabelText("Ollama address")).toHaveValue("http://127.0.0.1:11434");
  const callsInput = screen.getByLabelText("Most model calls per recording");
  expect(callsInput).toHaveValue(12);
  expect(screen.getByLabelText("Read diagrams")).toBeChecked();
  expect(screen.getByLabelText("Rescue spoken cues the picture missed")).toBeChecked();
  expect(screen.getByLabelText("Seconds a slide must stay still")).toHaveValue(3);

  await user.clear(callsInput);
  await user.type(callsInput, "-1");
  await user.click(screen.getByRole("button", { name: "Save settings" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/0 or more/i);
  expect(puts).toHaveLength(0);
});

test("choosing ginger edits its six knobs, switches presets, resets defaults, and refuses out-of-range skim width", async () => {
  const { puts } = setupSettingsServer({
    ...INITIAL_VIDEO,
    video_engine: "ginger",
    ginger: { ...INITIAL_VIDEO.ginger, timeline_fps: 3.5, timeline_width: 800, merge_builds: false, use_attention: false },
  });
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
  expect(screen.getByLabelText(/Match what was said to the screen/)).toBeChecked();

  const widthInput = screen.getByLabelText("Skim width (pixels)");
  await user.clear(widthInput);
  await user.type(widthInput, "200");
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(/between 320 and 1280/);
  expect(puts).toHaveLength(0);

  await user.selectOptions(preset, "thorough");
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]?.video_engine).toBe("ginger");
  expect(puts[0]?.ginger?.timeline_fps).toBe(6.0);
  expect(puts[0]?.ginger?.timeline_width).toBe(960);
});

test("ginger's attention shows as loaded, can be turned off, and is saved with the other knobs", async () => {
  const { puts } = setupSettingsServer({ ...INITIAL_VIDEO, video_engine: "ginger" });
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  const attention = await screen.findByLabelText(/Match what was said to the screen/);
  expect(attention).toBeChecked();
  await user.click(attention);
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  await waitFor(() => expect(puts).toHaveLength(1));
  expect(puts[0]?.ginger?.use_attention).toBe(false);
  expect(puts[0]?.ginger?.merge_builds).toBe(true);
});

test("a 422 from the server shows its message next to the save button", async () => {
  const { puts } = setupSettingsServer(
    { ...INITIAL_VIDEO, video_engine: "pepper" },
    { status: 422, detail: "the language model needs a name" },
  );
  window.location.hash = "#/settings";
  const user = userEvent.setup();
  render(<App />);

  await screen.findByLabelText("Language model (Ollama)");
  await user.click(screen.getByRole("button", { name: "Save settings" }));

  await waitFor(() => expect(puts).toHaveLength(1));
  expect(await screen.findByRole("alert")).toHaveTextContent(/the language model needs a name/i);
});
