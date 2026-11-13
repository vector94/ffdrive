/** The buttons' looks, so every view's buttons match. */
const BASE = "inline-flex items-center justify-center gap-2 rounded-md font-semibold disabled:opacity-60";
export const PRIMARY = `${BASE} bg-cobalt px-5 py-2 text-[15px] text-white hover:bg-cobalt/90`;
export const SECONDARY = `${BASE} border border-line bg-surface px-4 py-1.5 text-sm text-ink hover:border-cobalt/60`;
export const DANGER = `${BASE} bg-bad px-4 py-1.5 text-sm text-white hover:bg-bad/90`;

/** The text fields' and choices' looks, so every form matches. */
export const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted";
