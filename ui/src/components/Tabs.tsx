import type { KeyboardEvent } from "react";

/** A row of tabs. The ← and → keys move between them, and the chosen tab's panel is named by it. Each panel's id is
 * `${prefix}-${key}-panel`, and each tab's `${prefix}-${key}-tab`. */
export function TabList<K extends string>({ label, tabs, current, onChange, prefix }: {
  label: string;
  tabs: readonly (readonly [K, string])[];
  current: K;
  onChange: (key: K) => void;
  prefix: string;
}) {
  function keys(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const at = tabs.findIndex(([key]) => key === current);
    const [next] = tabs[(at + (event.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    onChange(next);
    document.getElementById(`${prefix}-${next}-tab`)?.focus();
  }

  return (
    <div role="tablist" aria-label={label} onKeyDown={keys} className="flex border-b border-line">
      {tabs.map(([key, text]) => (
        <button key={key} type="button" role="tab" id={`${prefix}-${key}-tab`} aria-selected={current === key}
          aria-controls={`${prefix}-${key}-panel`} tabIndex={current === key ? 0 : -1} onClick={() => onChange(key)}
          className={`-mb-px border-b-2 px-4 py-2 text-sm whitespace-nowrap ${
            current === key ? "border-cobalt font-semibold text-cobalt" : "border-transparent text-muted hover:text-ink"}`}>
          {text}
        </button>
      ))}
    </div>
  );
}
