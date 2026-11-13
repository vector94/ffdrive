import { Pause, Play } from "lucide-react";
import { useState, type RefObject } from "react";
import { clock } from "../../lib/format";
import { SECONDARY } from "../../lib/styles";

const SPEEDS = [1, 1.25, 1.5, 2];

/** Watch mode: the recording's speech, kept as sound in its smaller version, played alongside its slides. While
 * "Follow slides" is on, the slide on screen follows the sound; choosing a slide or a sentence moves the sound there. */
export function AudioBar({ audio, src, duration, follow, onFollowChange, onTime }: {
  audio: RefObject<HTMLAudioElement | null>;
  src: string;
  duration: number; // the recording's length, until the sound's own is known
  follow: boolean;
  onFollowChange: (follow: boolean) => void;
  onTime: (seconds: number) => void; // the sound has moved on
}) {
  const [playing, setPlaying] = useState(false);
  const [time, setTime] = useState(0);
  const [length, setLength] = useState(duration);
  const [speed, setSpeed] = useState(1);
  const [failed, setFailed] = useState(false); // the sound could not be loaded or played

  function toggle() {
    const element = audio.current;
    if (!element) return;
    if (playing) {
      element.pause();
      setPlaying(false);
    } else {
      void Promise.resolve(element.play()).then(() => setPlaying(true), (error: unknown) => {
        setPlaying(false);
        // a play cut short by a pause, such as a quick second click, is no failure
        if (!(error instanceof DOMException && error.name === "AbortError")) setFailed(true);
      });
    }
  }

  function seek(seconds: number) {
    if (audio.current) audio.current.currentTime = seconds;
    setTime(seconds);
  }

  function changeSpeed(rate: number) {
    setSpeed(rate);
    if (audio.current) audio.current.playbackRate = rate;
  }

  return (
    <section aria-label="Watch with sound"
      className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-md border border-line bg-surface px-3 py-2">
      <audio ref={audio} src={src} preload="metadata"
        onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)} onEnded={() => setPlaying(false)}
        onError={() => {
          setPlaying(false);
          setFailed(true);
        }}
        onLoadedMetadata={(event) => {
          const own = event.currentTarget.duration;
          if (Number.isFinite(own) && own > 0) setLength(own);
        }}
        onTimeUpdate={(event) => {
          const now = event.currentTarget.currentTime;
          setTime(now);
          onTime(now);
        }} />
      <button type="button" onClick={toggle} aria-label={playing ? "Pause" : "Play"} disabled={failed}
        className={`${SECONDARY} px-2.5`}>
        {playing ? <Pause aria-hidden="true" className="size-4" /> : <Play aria-hidden="true" className="size-4" />}
      </button>
      <div className="flex min-w-48 flex-1 items-center gap-2 text-sm tabular-nums">
        <span>{clock(time)}</span>
        <input type="range" aria-label="Position" min={0} max={Math.max(1, Math.round(length))} step={1}
          value={Math.min(Math.round(time), Math.round(length))} aria-valuetext={`${clock(time)} of ${clock(length)}`}
          onChange={(event) => seek(Number(event.target.value))} className="min-w-0 flex-1 accent-cobalt" />
        <span className="text-muted">{clock(length)}</span>
      </div>
      <label className="flex items-center gap-1.5 text-sm">
        <span aria-hidden="true">Speed</span>
        <select aria-label="Speed" value={speed} onChange={(event) => changeSpeed(Number(event.target.value))}
          className="rounded border border-line bg-surface px-1.5 py-1 text-sm">
          {SPEEDS.map((rate) => <option key={rate} value={rate}>{`${rate}×`}</option>)}
        </select>
      </label>
      <label className="flex items-center gap-1.5 text-sm">
        <input type="checkbox" checked={follow} onChange={(event) => onFollowChange(event.target.checked)}
          className="accent-cobalt" />
        Follow slides
      </label>
      {failed && (
        <p role="alert" className="w-full text-sm text-bad">
          The sound could not be played. Reload the page; if it still fails, add the recording again with its speech
          kept as sound.
        </p>
      )}
    </section>
  );
}
