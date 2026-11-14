import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import App from "../App";
import { serve } from "./serve";

afterEach(() => {
  window.location.hash = "";
  sessionStorage.clear();
});

const CITATION = { n: 1, piece_id: 7, name: "Talk.mp4", link: "#/library/3?t=14", where: "00:00:14, slide 2",
  date_label: "January 2026" };
const ANSWER = { status: "answered", text: "The launch moves to the second quarter [1].", citations: [CITATION],
  hits: [], trace_id: "t1", message: null };
const FOLLOW_UP = { ...ANSWER, text: "Anna decided it at the kickoff [1].", trace_id: "t2" };
const HELLO = { status: "chat", text: "Hello! Ask me anything about the recordings and documents you can open.",
  citations: [], hits: [], trace_id: "t3", message: null };

/** The app's server for one account, answering each question in turn with the replies given; what was asked is kept. */
function server(role: "admin" | "user", replies: unknown[]) {
  const asked: unknown[] = [];
  serve((url, init) => {
    if (url.pathname === "/api/me") return { body: { name: "Anna", role } };
    if (url.pathname === "/api/health") return { body: { postgres: "ok", message: "The database is running." } };
    if (url.pathname === "/api/ask" && init?.method === "POST") {
      asked.push(JSON.parse(String(init.body)));
      return { body: replies[asked.length - 1] };
    }
    return undefined;
  });
  return { asked };
}

test("a user opens Ask from the menu, asks, follows up with the conversation so far, and can start again", async () => {
  const { asked } = server("user", [ANSWER, FOLLOW_UP]);
  const user = userEvent.setup();
  render(<App />);
  const menu = await screen.findByRole("navigation", { name: "Views" });
  await user.click(within(menu).getByRole("link", { name: "Ask" }));
  const heading = await screen.findByRole("heading", { level: 1, name: "Ask" });
  expect(window.location.hash).toBe("#/ask");
  await waitFor(() => expect(heading).toHaveFocus()); // a new page: the keyboard is on its heading, then one types

  await user.type(screen.getByLabelText("Ask a question"), "When does the launch move?{Enter}");
  expect(await screen.findByText(/moves to the second quarter/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "[1] Talk.mp4, 00:00:14, slide 2" })).toHaveAttribute("href", "#/library/3?t=14");

  await user.type(screen.getByLabelText("Ask a question"), "Who decided it?{Enter}");
  expect(await screen.findByText(/decided it at the kickoff/)).toBeInTheDocument();
  expect(asked).toEqual([
    { question: "When does the launch move?", history: [] },
    { question: "Who decided it?", history: [
      { question: "When does the launch move?", answer: "The launch moves to the second quarter [1]." }] },
  ]);

  await user.click(screen.getByRole("button", { name: "New conversation" }));
  expect(screen.queryByText(/second quarter/)).toBeNull();
});

test("an answer's sources are numbered 1, 2 in the order it cites them, not by the passages found", async () => {
  const eighth = { ...CITATION, n: 8, name: "Talk.mp4", where: "00:00:00" };
  const tenth = { ...CITATION, n: 10, name: "Talk.mp4", where: "00:01:29", link: "#/library/3?t=89" };
  server("user", [{ ...ANSWER, text: "AOT compiles ahead [10]. It starts fast [8][10].", citations: [eighth, tenth] }]);
  window.location.hash = "#/ask";
  const user = userEvent.setup();
  render(<App />);

  await user.type(await screen.findByLabelText("Ask a question"), "What is AOT?{Enter}");
  const answer = await screen.findByRole("region", { name: "Answer" });
  expect(answer).toHaveTextContent("AOT compiles ahead [1]. It starts fast [2][1].");
  expect(within(answer).getByRole("link", { name: "[1] Talk.mp4, 00:01:29" })).toHaveAttribute("href", "#/library/3?t=89");
  expect(within(answer).getByRole("link", { name: "[2] Talk.mp4, 00:00:00" })).toBeInTheDocument();
});

test("a question after small talk stands on its own: the greeting is not sent as the conversation", async () => {
  const { asked } = server("user", [HELLO, ANSWER]);
  window.location.hash = "#/ask";
  const user = userEvent.setup();
  render(<App />);
  await user.type(await screen.findByLabelText("Ask a question"), "hello{Enter}");
  expect(await screen.findByText(/Hello! Ask me anything/)).toBeInTheDocument();
  await user.type(screen.getByLabelText("Ask a question"), "When does the launch move?{Enter}");
  expect(await screen.findByText(/moves to the second quarter/)).toBeInTheDocument();
  expect(asked).toEqual([{ question: "hello", history: [] }, { question: "When does the launch move?", history: [] }]);
});

test("Ask comes after Search in the menu, and small talk gets the assistant's own reply with nothing to trace", async () => {
  server("admin", [HELLO]);
  window.location.hash = "#/ask";
  const user = userEvent.setup();
  render(<App />);
  const menu = await screen.findByRole("navigation", { name: "Views" });
  expect(within(menu).getAllByRole("link").map((link) => link.textContent).slice(0, 3))
    .toEqual(["Library", "Search", "Ask"]);

  await user.type(await screen.findByLabelText("Ask a question"), "hello{Enter}");
  expect(await screen.findByText(/Hello! Ask me anything/)).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByText("How this was found")).toBeNull());
});
