import { Notice } from "../components/Notice";
import { VideoSettings } from "./settings/VideoSettings";

/** Application settings written directly to `ffdrive.toml` and applied immediately to new processing jobs. */
export function SettingsView() {
  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">
        Settings
      </h1>
      <Notice title="Changes here update ffdrive.toml and apply to newly queued recordings right away.">
        Recordings already in the library keep their existing packages unless processed again.
      </Notice>
      <VideoSettings />
    </div>
  );
}
