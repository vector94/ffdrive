import { expect, test, vi } from "vitest";
import { scrollIntoContainer } from "../lib/scroll";

function box(top: number, bottom: number, left = 0, right = 100) {
  return { top, bottom, left, right, width: right - left, height: bottom - top, x: left, y: top, toJSON: () => ({}) };
}

test("only the list scrolls to its current item, never the page", () => {
  const list = document.createElement("ol");
  const item = document.createElement("li");
  item.setAttribute("aria-current", "true");
  list.append(item);
  document.body.append(list);
  list.getBoundingClientRect = () => box(0, 100);
  item.getBoundingClientRect = () => box(150, 180);
  const page = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  scrollIntoContainer(list);
  expect(list.scrollTop).toBe(80); // the item's bottom now meets the list's
  expect(page).not.toHaveBeenCalled();
  list.remove();
});
