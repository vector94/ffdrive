import { act, render } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { usePolling } from "../lib/usePolling";

function hide(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}

afterEach(() => {
  Reflect.deleteProperty(document, "hidden");
});

test("polling waits while the page is hidden, and asks again as soon as it shows", async () => {
  vi.useFakeTimers();
  const load = vi.fn(async () => 1);
  function Probe() {
    usePolling(load, 1_000);
    return null;
  }
  hide(true);
  render(<Probe />);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(10_000);
  });
  expect(load).toHaveBeenCalledTimes(1); // the first answer, then nothing while no one can see it
  await act(async () => {
    hide(false);
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(load).toHaveBeenCalledTimes(2);
  await act(async () => {
    await vi.advanceTimersByTimeAsync(1_000);
  });
  expect(load).toHaveBeenCalledTimes(3);
});
