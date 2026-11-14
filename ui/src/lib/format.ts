/** A size in powers of 1000 with one decimal, as on the command line: 1.0 GB. */
export function size(bytes: number): string {
  if (bytes < 0) return `-${size(-bytes)}`;
  const units = ["B", "KB", "MB", "GB", "TB"];
  let n = bytes;
  let unit = 0;
  while (n >= 1000 && unit < units.length - 1) {
    n /= 1000;
    unit += 1;
  }
  return `${n.toFixed(1)} ${units[unit]}`;
}

/** The app's own place: files added in the app, by upload or path, which are not part of scanned storage. */
export const APP_PLACE = "Added in the app";

/** Where a file is, in plain words: the scanned places it is in; "Added in the app" only for a file in none of them.
 * A file added in the app that is also in a scanned place is named by that place, where it really is. */
export function placesText(places: string[]): string {
  const scanned = places.filter((place) => place !== APP_PLACE);
  return scanned.length ? scanned.join(", ") : places.includes(APP_PLACE) ? APP_PLACE : "";
}

/** Where a passage's file is, for a line under its name: "in" its scanned places, or "Added in the app". */
export function whereText(places: string[]): string {
  const where = placesText(places);
  return where && where !== APP_PLACE ? `in ${where}` : where;
}

/** A time as mm:ss, or h:mm:ss from one hour. */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const mm = String(Math.floor((s % 3600) / 60)).padStart(2, "0");
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}

/** A share, such as 0.967, as a percentage with one decimal: 96.7%. */
export function percent(share: number): string {
  return `${(share * 100).toFixed(1)}%`;
}

const COUNT = new Intl.NumberFormat("en");

/** A count with thousands separators: 1,204. */
export function count(n: number): string {
  return COUNT.format(n);
}

const DAY = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });

/** A date as a day, such as "15 Mar 2026". */
export function day(iso: string): string {
  return DAY.format(new Date(iso));
}

/** How many pages a file read page by page has, or slides a PowerPoint deck has, such as "1 page" or "12 slides". */
export function pagesText(kind: "pdf" | "pptx" | "document" | "image", n: number): string {
  const one = kind === "pptx" ? "slide" : "page";
  return `${count(n)} ${n === 1 ? one : `${one}s`}`;
}

/** The folder a file is in: its path without the name. */
export function folderOf(path: string): string {
  const cut = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
  return cut > 0 ? path.slice(0, cut) : path;
}

/** A path as seen from inside a folder, such as a place's root; the whole path when it is not inside it. */
export function within(root: string | undefined, path: string): string {
  if (!root) return path;
  const base = root.replace(/[\\/]+$/, "");
  return path.startsWith(`${base}/`) || path.startsWith(`${base}\\`) ? path.slice(base.length + 1) : path;
}
