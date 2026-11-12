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
