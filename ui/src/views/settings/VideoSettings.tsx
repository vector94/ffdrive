import { LoaderCircle } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import {
  getJson,
  messageOf,
  sendJson,
  type GingerOptions,
  type VideoEngineChoice,
  type VideoSettingsBody,
  type VideoSettingsReply,
} from "../../api/client";
import { Failure } from "../../components/Failure";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { Section } from "../../components/Section";
import { PRIMARY, SECONDARY } from "../../lib/styles";
import { usePolling } from "../../lib/usePolling";

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted";

const GINGER_DEFAULTS: GingerOptions = {
  timeline_fps: 2.0,
  timeline_width: 640,
  min_stretch_s: 3.0,
  min_subhold_s: 2.0,
  occlusion_bridge_s: 6.0,
  merge_builds: true,
  use_attention: true,
};

type PresetKey = "fast" | "balanced" | "thorough" | "custom";

const PRESETS: { key: Exclude<PresetKey, "custom">; label: string; fps: number; width: number }[] = [
  { key: "fast", label: "Fast (2× / sec · 640 px)", fps: 2.0, width: 640 },
  { key: "balanced", label: "Balanced (4× / sec · 640 px)", fps: 4.0, width: 640 },
  { key: "thorough", label: "Thorough (6× / sec · 960 px)", fps: 6.0, width: 960 },
];

function presetFor(fps: number, width: number): PresetKey {
  for (const preset of PRESETS) {
    if (Math.abs(fps - preset.fps) < 1e-6 && width === preset.width) return preset.key;
  }
  return "custom";
}

interface GingerDraft {
  timeline_fps: string;
  timeline_width: string;
  min_stretch_s: string;
  min_subhold_s: string;
  occlusion_bridge_s: string;
  merge_builds: boolean;
  use_attention: boolean;
}

interface PepperDraft {
  use_llm: boolean;
  llm_model: string;
  ollama_url: string;
}

interface SaffronDraft {
  use_vlm: boolean;
  vlm_model: string;
  ollama_url: string;
  max_vlm_calls: string;
  read_diagrams: boolean;
  rescue_spoken_gaps: boolean;
  min_stretch_s: string;
}

interface DraftState {
  video_engine: string;
  ginger: GingerDraft;
  pepper: PepperDraft;
  saffron: SaffronDraft;
}

function toDraft(reply: VideoSettingsReply): DraftState {
  return {
    video_engine: reply.video_engine,
    ginger: {
      timeline_fps: String(reply.ginger.timeline_fps),
      timeline_width: String(reply.ginger.timeline_width),
      min_stretch_s: String(reply.ginger.min_stretch_s),
      min_subhold_s: String(reply.ginger.min_subhold_s),
      occlusion_bridge_s: String(reply.ginger.occlusion_bridge_s),
      merge_builds: reply.ginger.merge_builds,
      use_attention: reply.ginger.use_attention,
    },
    pepper: {
      use_llm: reply.pepper.use_llm,
      llm_model: reply.pepper.llm_model,
      ollama_url: reply.pepper.ollama_url,
    },
    saffron: {
      use_vlm: reply.saffron.use_vlm,
      vlm_model: reply.saffron.vlm_model,
      ollama_url: reply.saffron.ollama_url,
      max_vlm_calls: String(reply.saffron.max_vlm_calls),
      read_diagrams: reply.saffron.read_diagrams,
      rescue_spoken_gaps: reply.saffron.rescue_spoken_gaps,
      min_stretch_s: String(reply.saffron.min_stretch_s),
    },
  };
}

/** Video engine choice and per-engine options backed by `ffdrive.toml`. */
export function VideoSettings() {
  const remote = usePolling(
    (signal) => getJson<VideoSettingsReply>("/api/settings/video", { signal }).then((r) => r.data),
    0,
    false,
  );
  const [draft, setDraft] = useState<DraftState | null>(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState<{ text: string; problem: boolean } | null>(null);

  const ids = {
    engine: useId(),
    preset: useId(),
    minStretch: useId(),
    mergeBuilds: useId(),
    useAttention: useId(),
    fps: useId(),
    width: useId(),
    subhold: useId(),
    bridge: useId(),
    pepperUseLlm: useId(),
    pepperModel: useId(),
    pepperUrl: useId(),
    saffronUseVlm: useId(),
    saffronModel: useId(),
    saffronUrl: useId(),
    saffronCalls: useId(),
    saffronDiagrams: useId(),
    saffronRescue: useId(),
    saffronStretch: useId(),
  };

  useEffect(() => {
    if (remote.data && draft === null) {
      setDraft(toDraft(remote.data));
    }
  }, [remote.data, draft]);

  if (remote.error && !draft) {
    return (
      <Section title="Video slide capture">
        <Failure what="The video settings" error={remote.error} />
      </Section>
    );
  }

  if (!draft) {
    return (
      <Section title="Video slide capture">
        <p className="text-muted">Loading video settings…</p>
      </Section>
    );
  }

  const parsedFps = Number(draft.ginger.timeline_fps);
  const parsedWidth = Number(draft.ginger.timeline_width);
  const currentPreset =
    Number.isFinite(parsedFps) && Number.isInteger(parsedWidth)
      ? presetFor(parsedFps, parsedWidth)
      : "custom";

  const listed: VideoEngineChoice[] = remote.data?.engines?.length
    ? remote.data.engines
    : [{ name: draft.video_engine, role: "" }];
  const engineChoices: VideoEngineChoice[] = listed.some((e) => e.name === draft.video_engine)
    ? listed
    : [{ name: draft.video_engine, role: "" }, ...listed];

  function choosePreset(next: PresetKey) {
    const found = PRESETS.find((p) => p.key === next);
    if (!found) return;
    setSaid(null);
    setDraft((prev) =>
      prev
        ? {
            ...prev,
            ginger: {
              ...prev.ginger,
              timeline_fps: String(found.fps),
              timeline_width: String(found.width),
            },
          }
        : prev,
    );
  }

  function resetGingerDefaults() {
    setSaid(null);
    setDraft((prev) =>
      prev
        ? {
            ...prev,
            ginger: {
              timeline_fps: String(GINGER_DEFAULTS.timeline_fps),
              timeline_width: String(GINGER_DEFAULTS.timeline_width),
              min_stretch_s: String(GINGER_DEFAULTS.min_stretch_s),
              min_subhold_s: String(GINGER_DEFAULTS.min_subhold_s),
              occlusion_bridge_s: String(GINGER_DEFAULTS.occlusion_bridge_s),
              merge_builds: Boolean(GINGER_DEFAULTS.merge_builds),
              use_attention: Boolean(GINGER_DEFAULTS.use_attention),
            },
          }
        : prev,
    );
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;

    const fps = Number(draft.ginger.timeline_fps);
    const width = Number(draft.ginger.timeline_width);
    const minStretch = Number(draft.ginger.min_stretch_s);
    const minSubhold = Number(draft.ginger.min_subhold_s);
    const bridge = Number(draft.ginger.occlusion_bridge_s);
    const maxCalls = Number(draft.saffron.max_vlm_calls);
    const saffronStretch = Number(draft.saffron.min_stretch_s);

    if (!Number.isFinite(fps) || fps < 0.5 || fps > 10) {
      setSaid({ text: "Skim rate must be between 0.5 and 10.0 snapshots per second.", problem: true });
      return;
    }
    if (!Number.isInteger(width) || width < 320 || width > 1280) {
      setSaid({ text: "Skim width must be a whole number between 320 and 1280 pixels.", problem: true });
      return;
    }
    if (!Number.isFinite(minStretch) || minStretch <= 0) {
      setSaid({ text: "Minimum slide hold must be greater than 0 seconds.", problem: true });
      return;
    }
    if (!Number.isFinite(minSubhold) || minSubhold <= 0) {
      setSaid({ text: "Fast-click rescue hold must be greater than 0 seconds.", problem: true });
      return;
    }
    if (!Number.isFinite(bridge) || bridge < 0) {
      setSaid({ text: "Interruption bridge window must be 0 seconds or greater.", problem: true });
      return;
    }
    if (!Number.isInteger(maxCalls) || maxCalls < 0) {
      setSaid({ text: "Most model calls per recording must be 0 or more.", problem: true });
      return;
    }
    if (!Number.isFinite(saffronStretch) || saffronStretch <= 0) {
      setSaid({ text: "Seconds a slide must stay still must be greater than 0.", problem: true });
      return;
    }

    setBusy(true);
    setSaid(null);
    try {
      const body: VideoSettingsBody = {
        video_engine: draft.video_engine,
        ginger: {
          timeline_fps: fps,
          timeline_width: width,
          min_stretch_s: minStretch,
          min_subhold_s: minSubhold,
          occlusion_bridge_s: bridge,
          merge_builds: draft.ginger.merge_builds,
          use_attention: draft.ginger.use_attention,
        },
        pepper: {
          use_llm: draft.pepper.use_llm,
          llm_model: draft.pepper.llm_model,
          ollama_url: draft.pepper.ollama_url,
        },
        saffron: {
          use_vlm: draft.saffron.use_vlm,
          vlm_model: draft.saffron.vlm_model,
          ollama_url: draft.saffron.ollama_url,
          max_vlm_calls: maxCalls,
          read_diagrams: draft.saffron.read_diagrams,
          rescue_spoken_gaps: draft.saffron.rescue_spoken_gaps,
          min_stretch_s: saffronStretch,
        },
      };
      const saved = await sendJson<VideoSettingsReply>("PUT", "/api/settings/video", body);
      setDraft(toDraft(saved));
      remote.reload();
      setSaid({ text: "Saved to ffdrive.toml. Newly queued recordings will use these settings.", problem: false });
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section
      title="Video slide capture"
      aside={
        draft.video_engine === "ginger" ? (
          <button type="button" onClick={resetGingerDefaults} disabled={busy} className={SECONDARY}>
            Reset section defaults
          </button>
        ) : undefined
      }
    >
      <form onSubmit={save} noValidate className="grid gap-6">
        <fieldset className="grid gap-2.5">
          <legend className="mb-1 text-sm font-medium">Video engine</legend>
          <div className="grid gap-2.5 md:grid-cols-2">
            {engineChoices.map((choice) => (
              <label
                key={choice.name}
                className={`flex cursor-pointer items-start gap-3 rounded-md border p-3 text-sm ${
                  draft.video_engine === choice.name ? "border-cobalt bg-cobalt-soft/40" : "border-line bg-surface"
                }`}
              >
                <input
                  type="radio"
                  name={ids.engine}
                  value={choice.name}
                  checked={draft.video_engine === choice.name}
                  onChange={() => {
                    setSaid(null);
                    setDraft({ ...draft, video_engine: choice.name });
                  }}
                  className="mt-1 size-4 accent-cobalt"
                />
                <span>
                  <span className="font-semibold">{choice.name}</span>
                  {choice.role && (
                    <>
                      {" "}
                      <span className="mt-0.5 block text-xs font-normal text-muted">{choice.role}</span>
                    </>
                  )}
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        {draft.video_engine === "mint" && (
          <p className="text-sm text-muted">mint has no options.</p>
        )}

        {draft.video_engine === "ginger" && (
          <div className="grid gap-4">
            <div className="grid gap-4 md:grid-cols-2">
              <Field id={ids.preset} label="Scan detail preset">
                <select
                  id={ids.preset}
                  className={INPUT}
                  value={currentPreset}
                  onChange={(e) => choosePreset(e.target.value as PresetKey)}
                >
                  {PRESETS.map((p) => (
                    <option key={p.key} value={p.key}>
                      {p.label}
                    </option>
                  ))}
                  {currentPreset === "custom" && (
                    <option value="custom">
                      {`Custom (${draft.ginger.timeline_fps}× / sec · ${draft.ginger.timeline_width} px)`}
                    </option>
                  )}
                </select>
              </Field>
            </div>

            <div className="grid gap-4 rounded-md border border-line bg-surface p-4 md:grid-cols-2">
              <Field id={ids.minStretch} label="Minimum slide hold (seconds)">
                <input
                  id={ids.minStretch}
                  type="number"
                  step="0.5"
                  min="0.5"
                  className={INPUT}
                  value={draft.ginger.min_stretch_s}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, ginger: { ...draft.ginger, min_stretch_s: e.target.value } });
                  }}
                />
                <span className="text-xs text-muted">How long a slide stays still to be captured on its own.</span>
              </Field>

              <div className="flex flex-col justify-center gap-1.5">
                <label htmlFor={ids.mergeBuilds} className="flex cursor-pointer items-start gap-2.5 text-sm font-medium">
                  <input
                    id={ids.mergeBuilds}
                    type="checkbox"
                    className="mt-1 size-4 accent-cobalt"
                    checked={draft.ginger.merge_builds}
                    onChange={(e) => {
                      setSaid(null);
                      setDraft({ ...draft, ginger: { ...draft.ginger, merge_builds: e.target.checked } });
                    }}
                  />
                  <span>
                    Combine slide build-up clicks
                    <span className="mt-1 block text-xs font-normal text-muted">
                      Fold bullet-by-bullet reveals and live-ink additions into the completed slide.
                    </span>
                  </span>
                </label>
              </div>

              <div className="flex flex-col justify-center gap-1.5 md:col-span-2">
                <label htmlFor={ids.useAttention} className="flex cursor-pointer items-start gap-2.5 text-sm font-medium">
                  <input
                    id={ids.useAttention}
                    type="checkbox"
                    className="mt-1 size-4 accent-cobalt"
                    checked={draft.ginger.use_attention}
                    onChange={(e) => {
                      setSaid(null);
                      setDraft({ ...draft, ginger: { ...draft.ginger, use_attention: e.target.checked } });
                    }}
                  />
                  <span>
                    Match what was said to the screen
                    <span className="mt-1 block text-xs font-normal text-muted">
                      Catch slow fades, keep brief slides the speaker talks about, and carry finished build-ups across
                      cutaways. Off: ginger goes by stillness alone, as before.
                    </span>
                  </span>
                </label>
              </div>
            </div>

            <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-4">
              <Field id={ids.fps} label="Skim rate (snapshots / sec)">
                <input
                  id={ids.fps}
                  type="number"
                  step="0.5"
                  min="0.5"
                  max="10"
                  className={INPUT}
                  value={draft.ginger.timeline_fps}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, ginger: { ...draft.ginger, timeline_fps: e.target.value } });
                  }}
                />
                <span className="text-xs text-muted">0.5 to 10.0 (2.0 fast, 4.0 balanced).</span>
              </Field>

              <Field id={ids.width} label="Skim width (pixels)">
                <input
                  id={ids.width}
                  type="number"
                  step="64"
                  min="320"
                  max="1280"
                  className={INPUT}
                  value={draft.ginger.timeline_width}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, ginger: { ...draft.ginger, timeline_width: e.target.value } });
                  }}
                />
                <span className="text-xs text-muted">320 to 1280 px (960 catches tiny font edits).</span>
              </Field>

              <Field id={ids.subhold} label="Fast-click rescue hold (seconds)">
                <input
                  id={ids.subhold}
                  type="number"
                  step="0.5"
                  min="0.5"
                  className={INPUT}
                  value={draft.ginger.min_subhold_s}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, ginger: { ...draft.ginger, min_subhold_s: e.target.value } });
                  }}
                />
                <span className="text-xs text-muted">Rescues quicker clicks between longer holds.</span>
              </Field>

              <Field id={ids.bridge} label="Interruption bridge (seconds)">
                <input
                  id={ids.bridge}
                  type="number"
                  step="0.5"
                  min="0"
                  className={INPUT}
                  value={draft.ginger.occlusion_bridge_s}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, ginger: { ...draft.ginger, occlusion_bridge_s: e.target.value } });
                  }}
                />
                <span className="text-xs text-muted">Stitches the same slide across brief glitches.</span>
              </Field>
            </div>
          </div>
        )}

        {draft.video_engine === "pepper" && (
          <div className="grid gap-4 rounded-md border border-line bg-surface p-4 md:grid-cols-2">
            <div className="md:col-span-2">
              <label htmlFor={ids.pepperUseLlm} className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
                <input
                  id={ids.pepperUseLlm}
                  type="checkbox"
                  className="size-4 accent-cobalt"
                  checked={draft.pepper.use_llm}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, pepper: { ...draft.pepper, use_llm: e.target.checked } });
                  }}
                />
                <span>Plan the talk with a language model</span>
              </label>
            </div>

            <Field id={ids.pepperModel} label="Language model (Ollama)">
              <input
                id={ids.pepperModel}
                type="text"
                className={INPUT}
                value={draft.pepper.llm_model}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, pepper: { ...draft.pepper, llm_model: e.target.value } });
                }}
              />
            </Field>

            <Field id={ids.pepperUrl} label="Ollama address">
              <input
                id={ids.pepperUrl}
                type="text"
                className={INPUT}
                value={draft.pepper.ollama_url}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, pepper: { ...draft.pepper, ollama_url: e.target.value } });
                }}
              />
            </Field>
          </div>
        )}

        {draft.video_engine === "saffron" && (
          <div className="grid gap-4 rounded-md border border-line bg-surface p-4 md:grid-cols-2">
            <div className="md:col-span-2">
              <label htmlFor={ids.saffronUseVlm} className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
                <input
                  id={ids.saffronUseVlm}
                  type="checkbox"
                  className="size-4 accent-cobalt"
                  checked={draft.saffron.use_vlm}
                  onChange={(e) => {
                    setSaid(null);
                    setDraft({ ...draft, saffron: { ...draft.saffron, use_vlm: e.target.checked } });
                  }}
                />
                <span>Use the vision-language model</span>
              </label>
            </div>

            <Field id={ids.saffronModel} label="Vision-language model (Ollama)">
              <input
                id={ids.saffronModel}
                type="text"
                className={INPUT}
                value={draft.saffron.vlm_model}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, vlm_model: e.target.value } });
                }}
              />
            </Field>

            <Field id={ids.saffronUrl} label="Ollama address">
              <input
                id={ids.saffronUrl}
                type="text"
                className={INPUT}
                value={draft.saffron.ollama_url}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, ollama_url: e.target.value } });
                }}
              />
            </Field>

            <Field id={ids.saffronCalls} label="Most model calls per recording">
              <input
                id={ids.saffronCalls}
                type="number"
                min="0"
                step="1"
                className={INPUT}
                value={draft.saffron.max_vlm_calls}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, max_vlm_calls: e.target.value } });
                }}
              />
            </Field>

            <Field id={ids.saffronStretch} label="Seconds a slide must stay still">
              <input
                id={ids.saffronStretch}
                type="number"
                min="0.5"
                step="0.5"
                className={INPUT}
                value={draft.saffron.min_stretch_s}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, min_stretch_s: e.target.value } });
                }}
              />
            </Field>

            <label htmlFor={ids.saffronDiagrams} className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
              <input
                id={ids.saffronDiagrams}
                type="checkbox"
                className="size-4 accent-cobalt"
                checked={draft.saffron.read_diagrams}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, read_diagrams: e.target.checked } });
                }}
              />
              <span>Read diagrams</span>
            </label>

            <label htmlFor={ids.saffronRescue} className="flex cursor-pointer items-center gap-2.5 text-sm font-medium">
              <input
                id={ids.saffronRescue}
                type="checkbox"
                className="size-4 accent-cobalt"
                checked={draft.saffron.rescue_spoken_gaps}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, saffron: { ...draft.saffron, rescue_spoken_gaps: e.target.checked } });
                }}
              />
              <span>Rescue spoken cues the picture missed</span>
            </label>
          </div>
        )}

        <div className="flex flex-wrap items-center gap-4">
          <button type="submit" disabled={busy} className={PRIMARY}>
            {busy && <LoaderCircle aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />}
            {busy ? "Saving…" : "Save settings"}
          </button>
          {said && (
            <p role={said.problem ? "alert" : "status"} className={`text-sm ${said.problem ? "text-bad" : ""}`}>
              {said.problem ? <Message text={said.text} /> : said.text}
            </p>
          )}
        </div>
      </form>
    </Section>
  );
}
