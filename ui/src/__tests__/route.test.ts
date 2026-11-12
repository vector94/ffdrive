import { expect, test } from "vitest";
import { parseRoute } from "../lib/route";

test("the library is the default view", () => {
  expect(parseRoute("")).toEqual({ view: "library" });
  expect(parseRoute("#/library")).toEqual({ view: "library" });
  expect(parseRoute("#/nowhere")).toEqual({ view: "library" });
});

test("a file in the library opens at the start, or at a time", () => {
  expect(parseRoute("#/library/12")).toEqual({ view: "item", id: 12, t: null });
  expect(parseRoute("#/library/12?t=40.5")).toEqual({ view: "item", id: 12, t: 40.5 });
  expect(parseRoute("#/library/12?t=soon")).toEqual({ view: "item", id: 12, t: null });
});

test("storage has its own view", () => {
  expect(parseRoute("#/storage")).toEqual({ view: "storage" });
});
