import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { CrashGuard } from "../components/CrashGuard";

function Broken(): never {
  throw new Error("a bug while drawing");
}

test("a crash shows a way out, not a blank page", () => {
  vi.spyOn(console, "error").mockImplementation(() => {}); // React reports the error; the test expects it
  render(<CrashGuard><Broken /></CrashGuard>);
  expect(screen.getByRole("alert")).toHaveTextContent("Something went wrong on this page.");
  expect(screen.getByRole("button", { name: "Reload the page" })).toBeInTheDocument();
  expect(screen.getByText("a bug while drawing")).toBeInTheDocument(); // in the details, for a bug report
});
