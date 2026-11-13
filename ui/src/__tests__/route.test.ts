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

test("search has its own view, and runs what the address says", () => {
  expect(parseRoute("#/search?q=launch")).toEqual({ view: "search", q: "launch" });
  expect(parseRoute("#/search?q=When%20does%20the%20launch%20move%3F")).toEqual({ view: "search", q: "When does the launch move?" });
  expect(parseRoute("#/search")).toEqual({ view: "search", q: null });
  expect(parseRoute("#/search?q=")).toEqual({ view: "search", q: null });
});

test("storage has its own view", () => {
  expect(parseRoute("#/storage")).toEqual({ view: "storage" });
});

test("the users page has its own view", () => {
  expect(parseRoute("#/users")).toEqual({ view: "users" });
});

test("settings has its own view", () => {
  expect(parseRoute("#/settings")).toEqual({ view: "settings" });
});
