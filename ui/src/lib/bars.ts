/** Widths, in percent, for two bars drawn to one scale: the longer one is full, and neither is below `least`, so a
 * tiny one still shows. After can be longer than before, when Slimstore's own data outweighs what clean-up frees. */
export function barWidths(a: number, b: number, least = 1): [number, number] {
  const most = Math.max(a, b);
  if (most <= 0) return [least, least];
  return [Math.max(least, (a / most) * 100), Math.max(least, (b / most) * 100)];
}
