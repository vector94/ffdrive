import { LoaderCircle } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import {
  getJson,
  messageOf,
  sendJson,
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

const DEFAULTS: Omit<VideoSettingsBody, "video_engine"> = {
  timeline_fps: 2.0,
  timeline_width: 640,
  min_stretch_s: 3.0,
  min_subhold_s: 2.0,
  occlusion_bridge_s: 6.0,
  merge_builds: true,
};

type PresetKey = "fast" | "balanced" | "thorough" | "custom";

const PRESETS: { key: Exclude<PresetKey, "custom">; label: string; fps: number; width: number }[] = [
  { key: "fast", label: "Fast (2× / sec · 640 px)", fps: 2.0, width: 640 },
  { key: "balanced", label: "Balanced (4× / sec · 640 px)", fps: 4.0, width: 640 },
  { key: "thorough", label: "Thorough (6× / sec · 960 px)", fps: 6.0, width: 960 },
];

const ENGINE_LABELS: Record<string, string> = {
  sections: "Sections — multi-layout slide detector, overlay masking & pan capture",
  stretches: "Stretches — classic single slide-box detector",
};

function presetFor(fps: number, width: number): PresetKey {
  for (const preset of PRESETS) {
    if (Math.abs(fps - preset.fps) < 1e-6 && width === preset.width) return preset.key;
  }
  return "custom";
}

interface DraftState {
  video_engine: string;
  timeline_fps: string;
  timeline_width: string;
  min_stretch_s: string;
  min_subhold_s: string;
  occlusion_bridge_s: string;
  merge_builds: boolean;
}

function toDraft(reply: VideoSettingsReply): DraftState {
  return {
    video_engine: reply.video_engine,
    timeline_fps: String(reply.timeline_fps),
    timeline_width: String(reply.timeline_width),
    min_stretch_s: String(reply.min_stretch_s),
    min_subhold_s: String(reply.min_subhold_s),
    occlusion_bridge_s: String(reply.occlusion_bridge_s),
    merge_builds: reply.merge_builds,
  };
}

/** Video slide-capture settings backed by `ffdrive.toml` (`[engines]` + `[options.video.sections]`). */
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
    fps: useId(),
    width: useId(),
    subhold: useId(),
    bridge: useId(),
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

  const parsedFps = Number(draft.timeline_fps);
  const parsedWidth = Number(draft.timeline_width);
  const currentPreset =
    Number.isFinite(parsedFps) && Number.isInteger(parsedWidth)
      ? presetFor(parsedFps, parsedWidth)
      : "custom";

  const available = remote.data?.available_engines?.length
    ? remote.data.available_engines
    : ["sections", "stretches"];
  const engineOptions = available.includes(draft.video_engine)
    ? available
    : [draft.video_engine, ...available];

  function choosePreset(next: PresetKey) {
    const found = PRESETS.find((p) => p.key === next);
    if (!found) return;
    setSaid(null);
    setDraft((prev) =>
      prev
        ? { ...prev, timeline_fps: String(found.fps), timeline_width: String(found.width) }
        : prev,
    );
  }

  function resetDefaults() {
    setSaid(null);
    setDraft((prev) =>
      prev
        ? {
            ...prev,
            timeline_fps: String(DEFAULTS.timeline_fps),
            timeline_width: String(DEFAULTS.timeline_width),
            min_stretch_s: String(DEFAULTS.min_stretch_s),
            min_subhold_s: String(DEFAULTS.min_subhold_s),
            occlusion_bridge_s: String(DEFAULTS.occlusion_bridge_s),
            merge_builds: Boolean(DEFAULTS.merge_builds),
          }
        : prev,
    );
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;

    const fps = Number(draft.timeline_fps);
    const width = Number(draft.timeline_width);
    const minStretch = Number(draft.min_stretch_s);
    const minSubhold = Number(draft.min_subhold_s);
    const bridge = Number(draft.occlusion_bridge_s);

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

    setBusy(true);
    setSaid(null);
    try {
      const body: VideoSettingsBody = {
        video_engine: draft.video_engine,
        timeline_fps: fps,
        timeline_width: width,
        min_stretch_s: minStretch,
        min_subhold_s: minSubhold,
        occlusion_bridge_s: bridge,
        merge_builds: draft.merge_builds,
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
        <button type="button" onClick={resetDefaults} disabled={busy} className={SECONDARY}>
          Reset section defaults
        </button>
      }
    >
      <form onSubmit={save} noValidate className="grid gap-6">
        <div className="grid gap-4 md:grid-cols-2">
          <Field id={ids.engine} label="Video engine">
            <select
              id={ids.engine}
              className={INPUT}
              value={draft.video_engine}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, video_engine: e.target.value });
              }}
            >
              {engineOptions.map((name) => (
                <option key={name} value={name}>
                  {ENGINE_LABELS[name] ?? name}
                </option>
              ))}
            </select>
          </Field>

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
                  {`Custom (${draft.timeline_fps}× / sec · ${draft.timeline_width} px)`}
                </option>
              )}
            </select>
          </Field>
        </div>

        {draft.video_engine !== "sections" && (
          <p className="text-sm text-muted">
            The tuning controls below configure the <code className="font-mono text-[13px]">sections</code> engine
            (<code className="font-mono text-[13px]">[options.video.sections]</code>) and take effect whenever{" "}
            <code className="font-mono text-[13px]">sections</code> is selected.
          </p>
        )}

        <div className="grid gap-4 rounded-md border border-line bg-surface p-4 md:grid-cols-2">
          <Field id={ids.minStretch} label="Minimum slide hold (seconds)">
            <input
              id={ids.minStretch}
              type="number"
              step="0.5"
              min="0.5"
              className={INPUT}
              value={draft.min_stretch_s}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, min_stretch_s: e.target.value });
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
                checked={draft.merge_builds}
                onChange={(e) => {
                  setSaid(null);
                  setDraft({ ...draft, merge_builds: e.target.checked });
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
              value={draft.timeline_fps}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, timeline_fps: e.target.value });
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
              value={draft.timeline_width}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, timeline_width: e.target.value });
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
              value={draft.min_subhold_s}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, min_subhold_s: e.target.value });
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
              value={draft.occlusion_bridge_s}
              onChange={(e) => {
                setSaid(null);
                setDraft({ ...draft, occlusion_bridge_s: e.target.value });
              }}
            />
            <span className="text-xs text-muted">Stitches the same slide across brief glitches.</span>
          </Field>
        </div>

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
