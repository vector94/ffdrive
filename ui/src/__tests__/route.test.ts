import { expect, test } from "vitest";
import { parseRoute } from "../lib/route";

test("the library is the default view", () => {
  expect(parseRoute("")).toEqual({ view: "library" });
  expect(parseRoute("#/library")).toEqual({ view: "library" });
  expect(parseRoute("#/nowhere")).toEqual({ view: "library" });
});

test("a file in the library opens at the start, or at a time", () => {
  expect(parseRoute("#/library/12")).toEqual({ view: "item", id: 12, t: null, page: null, compare: null });
  expect(parseRoute("#/library/12?t=40.5")).toEqual({ view: "item", id: 12, t: 40.5, page: null, compare: null });
  expect(parseRoute("#/library/12?t=soon")).toEqual({ view: "item", id: 12, t: null, page: null, compare: null });
});

test("a document opens at a page, or compared with another version", () => {
  expect(parseRoute("#/library/3?page=2")).toEqual({ view: "item", id: 3, t: null, page: 2, compare: null });
  expect(parseRoute("#/library/3?compare=4")).toEqual({ view: "item", id: 3, t: null, page: null, compare: 4 });
  expect(parseRoute("#/library/3?page=0&compare=x")).toEqual({ view: "item", id: 3, t: null, page: null, compare: null });
});

test("storage has its own view", () => {
  expect(parseRoute("#/storage")).toEqual({ view: "storage" });
});
