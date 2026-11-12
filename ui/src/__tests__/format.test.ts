import { expect, test } from "vitest";
import { clock, count, percent, size } from "../lib/format";

test("sizes are in powers of 1000 with one decimal, as on the command line", () => {
  expect(size(1_044_000_000)).toBe("1.0 GB");
  expect(size(999)).toBe("999.0 B");
  expect(size(34_000_000)).toBe("34.0 MB");
  expect(size(2_500_000_000_000)).toBe("2.5 TB");
});

test("times are mm:ss, or h:mm:ss from one hour", () => {
  expect(clock(2530)).toBe("42:10");
  expect(clock(3725)).toBe("1:02:05");
  expect(clock(65.9)).toBe("01:05");
});

test("a share is a percentage with one decimal", () => {
  expect(percent(0.967)).toBe("96.7%");
});

test("counts have thousands separators", () => {
  expect(count(1204)).toBe("1,204");
  expect(count(7)).toBe("7");
});

test("a size below zero keeps its sign and its unit", () => {
  expect(size(-251_313)).toBe("-251.3 KB");
});
