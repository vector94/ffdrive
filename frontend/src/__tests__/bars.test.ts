import { expect, test } from "vitest";
import { barWidths } from "../lib/bars";

test("two bars share one scale, the longer one full", () => {
  expect(barWidths(1000, 220)).toEqual([100, 22]);
  expect(barWidths(1500, 1800)).toEqual([(1500 / 1800) * 100, 100]); // after can be larger than before
});

test("a tiny bar still shows", () => {
  expect(barWidths(100_000, 1, 6)).toEqual([100, 6]);
  expect(barWidths(0, 0)).toEqual([1, 1]);
});
