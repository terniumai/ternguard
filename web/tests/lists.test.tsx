// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { listEmptyFixture, listFilteredEmptyFixture, listRunsFixture, listSessionsFixture } from "../src/contract.fixtures";
import type { ConversationList } from "../src/contract";
import { formatExact } from "../src/datetime";
import { ListScreen } from "../src/lists/ListScreen";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test.each([
  ["Results", listRunsFixture],
  ["Live chats", listSessionsFixture],
] as const)("%s uses the shared accessible list screen", (title, view) => {
  render(<ListScreen view={view} />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: title })).toBeVisible();
  expect(screen.getByRole("table", { name: title })).toBeVisible();
  expect(screen.getByText(view.explainer)).toBeVisible();
  expect(screen.getByRole("button", { name: "Apply filters" }).closest("form")).toHaveAttribute("method", "get");
  expect(screen.getByRole("table", { name: title }).closest(".op-list-table")).toContainElement(
    screen.getByRole("navigation", { name: "Pages" }),
  );
});

test("Results shows Matches expected as words, including Not applicable", () => {
  render(<ListScreen view={listRunsFixture} />);
  expect(screen.getByRole("columnheader", { name: "Matches expected" })).toBeVisible();
  expect(screen.getAllByText("Not applicable").length).toBeGreaterThan(0);
  expect(screen.queryByText("PASS")).toBeNull();
  expect(screen.queryByText("FAIL")).toBeNull();
});

test("never-had-rows and filtered-empty use distinct wording and actions", () => {
  const { rerender } = render(<ListScreen view={listEmptyFixture} />);
  expect(screen.getByText("No conversations yet")).toBeVisible();
  expect(screen.getByRole("link", { name: "Go to Get started" })).toHaveAttribute("href", "/");
  rerender(<ListScreen view={listFilteredEmptyFixture} />);
  expect(screen.getByText("No conversations match these filters")).toBeVisible();
  expect(screen.getByRole("link", { name: "Clear filters" })).toHaveAttribute("href", "/runs?limit=10");
  // The empty state offers the way out itself, not only the chip row above it.
  expect(screen.getByRole("link", { name: "Show all conversations" })).toHaveAttribute("href", "/runs?limit=10");
});

test("Live chats distinguishes empty, updating and retrying states", () => {
  const empty = { ...listSessionsFixture, rows: [], page: { ...listSessionsFixture.page, total: 0 } };
  const { rerender } = render(<ListScreen view={empty} updatedAt={0} now={10_000} />);
  expect(screen.getByText("No chats yet")).toBeVisible();
  expect(screen.getByText("make chat")).toBeVisible();
  expect(screen.getByText("Last updated 10 seconds ago")).toHaveAttribute("title", formatExact(0));
  rerender(<ListScreen view={empty} failed />);
  expect(screen.getAllByText("Not updating, retrying").length).toBeGreaterThan(0);
  expect(screen.getByRole("status")).toHaveAttribute("aria-live", "polite");
});

test("a store error is wording, not exception detail", () => {
  const view = { ...listEmptyFixture, error: "The Results store could not be read." };
  render(<ListScreen view={view} />);
  expect(screen.getByRole("alert")).toHaveTextContent("The Results store could not be read.");
  expect(screen.queryByText(/Traceback/)).toBeNull();
});

test("missing intervention history says how much is missing, and never shows zeros as counted", () => {
  const base = listSessionsFixture.rows[0];
  const row = (exchanges: number, not_recorded: number, steered: number) => ({
    ...base, exchanges, interventions: { ...base.interventions, blocked: 0, steered, replaced: 0, not_recorded },
  });
  const cellText = () => screen.getAllByRole("cell").find((cell) => cell.dataset.label === "Interventions")?.textContent;
  const { rerender } = render(<ListScreen view={{ ...listSessionsFixture, rows: [row(5, 2, 1)] }} />);
  expect(cellText()).toBe("0 blocked · 1 steered · 0 replaced · 2 not recorded");
  rerender(<ListScreen view={{ ...listSessionsFixture, rows: [row(3, 3, 0)] }} />);
  expect(cellText()).toBe("Not recorded");
});

test("a chat with no exchanges shows the outcome it was given, and the pages count chats", () => {
  const row = { ...listSessionsFixture.rows[0], exchanges: 0, outcome: { value: "no_messages", label: "No messages" } };
  render(<ListScreen view={{ ...listSessionsFixture, rows: [row] }} />);
  const outcome = screen.getAllByRole("cell").find((cell) => cell.dataset.label === "Outcome")!;
  expect(outcome).toHaveTextContent(/^No messages$/);
  expect(outcome.querySelector(".op-badge")).toHaveClass("op-badge--neutral");
  expect(screen.getByRole("navigation", { name: "Pages" })).toHaveTextContent(/of \d+ chats?/);
});

test("the title, nouns and empty state come from the view", () => {
  const view: ConversationList = {
    ...listEmptyFixture, title: "Recorded runs", nouns: ["run", "runs"],
    empty: { title: "Nothing here", description: "Try later.", link: null, command: "make demo" },
  };
  render(<ListScreen view={view} />);
  expect(screen.getByRole("heading", { level: 1, name: "Recorded runs" })).toBeVisible();
  expect(screen.getByText("Nothing here")).toBeVisible();
  expect(screen.getByText("make demo").tagName).toBe("CODE");
  expect(screen.queryByRole("link", { name: "Go to Get started" })).toBeNull();
});

test("the list kind, not a row's source, decides whether the list is live", () => {
  const rows = listRunsFixture.rows.map((row) => ({ ...row, source: "live" }));
  render(<ListScreen view={{ ...listRunsFixture, rows }} now={0} />);
  expect(screen.queryByText(/Last updated/)).toBeNull();
  expect(screen.queryByText(/Lasted/)).toBeNull();
});
