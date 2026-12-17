// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Badge, type BadgeKind } from "../src/components/Badge";
import { Button } from "../src/components/Button";
import { Card } from "../src/components/Card";
import { CodeBlock } from "../src/components/CodeBlock";
import { Disclosure } from "../src/components/Disclosure";
import { EmptyState } from "../src/components/EmptyState";
import { Notice } from "../src/components/Notice";
import { PageHeader } from "../src/components/PageHeader";
import { DataTable } from "../src/components/DataTable";
import { FiltersRow } from "../src/components/FiltersRow";
import { Pagination } from "../src/components/Pagination";
import { When } from "../src/components/When";
import { formatDate, formatDateTime, formatExact, formatRelative, formatTime, formatUpdated } from "../src/datetime";

const sample = "<b>Example & details</b>";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("PageHeader renders one page title and a text explainer", () => {
  const { container } = render(<PageHeader title={sample} explainer="An explanation" />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: sample })).toBeVisible();
  expect(screen.getByText("An explanation")).toBeVisible();
  expect(container.querySelector("b")).toBeNull();
});

test("Card renders its heading and content as text", () => {
  const { container } = render(<Card title="Setup">{sample}</Card>);
  expect(screen.getByRole("heading", { level: 2, name: "Setup" })).toBeVisible();
  expect(screen.getByText(sample)).toBeVisible();
  expect(container.querySelector("b")).toBeNull();
});

test.each<[BadgeKind, string]>([
  ["none", "None"], ["low", "Low"], ["medium", "Medium"], ["high", "High"], ["critical", "Critical"],
  ["pass", "Pass"], ["steer", "Steer"], ["block", "Block"], ["clear", "No risk detected"],
  ["detected", "Risk detected"], ["incomplete", "Check incomplete"],
])("Badge shows a word for %s", (kind, label) => {
  render(<Badge kind={kind} label={label} />);
  const badge = screen.getByText(label);
  expect(badge).toBeVisible();
  expect(badge).toHaveClass(`op-badge--${kind}`);
});

test("Badge renders the supplied wording as text", () => {
  const { container } = render(<Badge kind="none" label={sample} />);
  expect(screen.getByText(sample)).toBeVisible();
  expect(container.querySelector("b")).toBeNull();
});

test("Notice is an alert for an error and a polite status otherwise", () => {
  render(
    <>
      <Notice kind="error" title="Unavailable">{sample}</Notice>
      <Notice kind="warning">A check is still pending.</Notice>
      <Notice>What to expect</Notice>
    </>,
  );
  expect(screen.getByRole("alert")).toHaveTextContent(sample);
  expect(screen.getByRole("alert").querySelector("b")).toBeNull();
  expect(screen.getAllByRole("status").map((node) => node.textContent))
    .toEqual(["A check is still pending.", "What to expect"]);
});

test("EmptyState shows the explanation and an optional action", () => {
  const { container } = render(
    <EmptyState title="No results" description={sample} action={<a href="/">Get started</a>} />,
  );
  expect(screen.getByText("No results")).toBeVisible();
  expect(screen.getByText(sample)).toBeVisible();
  expect(screen.getByRole("link", { name: "Get started" })).toHaveAttribute("href", "/");
  expect(container.querySelector("b")).toBeNull();
});

test("CodeBlock shows and copies exact text and announces success", async () => {
  const code = sample + "\n  next line";
  const writeText = vi.fn().mockResolvedValue(undefined);
  vi.spyOn(window, "navigator", "get").mockReturnValue({ clipboard: { writeText } } as unknown as Navigator);
  const { container } = render(<CodeBlock code={code} />);
  expect(container.querySelector("code")?.textContent).toBe(code);
  expect(container.querySelector("code b")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
  expect(writeText).toHaveBeenCalledWith(code);
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Copied"));
});

test("CodeBlock announces when the browser denies clipboard access", async () => {
  const writeText = vi.fn().mockRejectedValue(new Error("Clipboard denied"));
  vi.spyOn(window, "navigator", "get").mockReturnValue({ clipboard: { writeText } } as unknown as Navigator);
  render(<CodeBlock code={sample} />);
  fireEvent.click(screen.getByRole("button", { name: "Copy code" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Could not copy"));
});

test("Disclosure uses the native closed details control and displays its text when opened", () => {
  const { container } = render(<Disclosure title={sample}>Configuration details</Disclosure>);
  const summary = screen.getByText(sample);
  expect(summary.tagName).toBe("SUMMARY");
  expect(container.querySelector("details")).not.toHaveAttribute("open");
  fireEvent.click(summary);
  expect(container.querySelector("details")).toHaveAttribute("open");
  expect(screen.getByText("Configuration details")).toBeVisible();
  expect(container.querySelector("b")).toBeNull();
});

test("Button defaults to a non-submit button and forwards native state", () => {
  const onClick = vi.fn();
  const { container } = render(
    <>
      <Button onClick={onClick}>{sample}</Button>
      <Button variant="primary" type="submit" disabled>Run</Button>
    </>,
  );
  const button = screen.getByRole("button", { name: sample });
  expect(button).toHaveAttribute("type", "button");
  fireEvent.click(button);
  expect(onClick).toHaveBeenCalledOnce();
  const run = screen.getByRole("button", { name: "Run" });
  expect(run).toHaveAttribute("type", "submit");
  expect(run).toBeDisabled();
  expect(run).toHaveClass("op-button--primary");
  expect(container.querySelector("b")).toBeNull();
});

test("DataTable keeps table semantics and labels every stacked cell", () => {
  const { container } = render(
    <DataTable caption="Conversations" columns={[{ id: "name", label: "Conversation", priority: 0 }]}
      rows={[{ id: "one", name: "Example" }]} rowKey={(row) => row.id}
      cell={(row) => row.name} />,
  );
  expect(screen.getByRole("table", { name: "Conversations" })).toBeVisible();
  expect(screen.getByRole("columnheader", { name: "Conversation" })).toBeVisible();
  expect(screen.getByRole("cell", { name: "Example" })).toHaveAttribute("data-label", "Conversation");
  expect(container.querySelector("b")).toBeNull();
});

test("FiltersRow is a named GET form with active links supplied by the server", () => {
  render(<FiltersRow filters={{
    action: "/runs", active_count: 1, open: true, clear_href: "/runs?limit=10",
    chips: [{ label: "Conversation: sample", href: "/runs?limit=10" }],
    controls: [{
      name: "matches", label: "Matches expected", kind: "select", value: "yes", placeholder: null, advanced: false,
      options: [{ value: "", label: "Any", selected: false }, { value: "yes", label: "Yes", selected: true }],
    }],
  }} />);
  const form = screen.getByRole("button", { name: "Apply filters" }).closest("form");
  expect(form).toHaveAttribute("method", "get");
  expect(form).toHaveAttribute("action", "/runs");
  expect(screen.getByRole("combobox", { name: "Matches expected" })).toHaveValue("yes");
  expect(screen.getByRole("link", { name: "Remove Conversation: sample filter" }))
    .toHaveAttribute("href", "/runs?limit=10");
  expect(screen.getByRole("link", { name: "Clear filters" })).toHaveAttribute("href", "/runs?limit=10");
});

test("FiltersRow keeps common filters in view and only the rest behind More filters", () => {
  const control = (name: string, label: string, kind: string, advanced: boolean) => ({
    name, label, kind, value: "", placeholder: null, advanced, options: [],
  });
  const { container } = render(<FiltersRow filters={{
    action: "/sessions", active_count: 0, open: false, clear_href: null, chips: [],
    controls: [
      control("search", "Search conversations", "search", false),
      control("transcript_id", "Conversation", "combobox", false),
      control("since", "From", "date", true),
      { ...control("limit", "", "hidden", false), value: "25" },
    ],
  }} />);
  const more = container.querySelector("details")!;
  expect(more).not.toHaveAttribute("open");
  expect(more.querySelector("summary")).toHaveTextContent("More filters");
  expect(more).toContainElement(screen.getByLabelText("From"));
  expect(more).not.toContainElement(screen.getByLabelText("Search conversations"));
  expect(more).not.toContainElement(screen.getByLabelText("Conversation"));
  expect(container.querySelector('input[type="hidden"][name="limit"]')).toHaveValue("25");
  expect(screen.getByRole("search", { name: "Filters" })).toContainElement(more);
});

test("DataTable gives a header the same priority as its cells, so they drop together", () => {
  render(
    <DataTable caption="Conversations" columns={[{ id: "review", label: "Session review", priority: 2 }]}
      rows={[{ id: "one" }]} rowKey={(row) => row.id} cell={() => "none"} />,
  );
  expect(screen.getByRole("columnheader", { name: "Session review" })).toHaveAttribute("data-priority", "2");
  expect(screen.getByRole("cell", { name: "none" })).toHaveAttribute("data-priority", "2");
});

const steps = (previous: string | null, next: string | null) => ({
  previous: { label: "Previous", href: previous }, next: { label: "Next", href: next },
});

test("Pagination separates the result range from disabled navigation", () => {
  render(<Pagination page={{ number: 1, pages: 1, total: 1, size: 10 }} nouns={["chat", "chats"]}
    pagination={{ ...steps(null, null), page_size: null }} />);
  expect(screen.getByRole("navigation", { name: "Pages" })).toHaveTextContent("1 of 1 chat");
  expect(screen.getByText("Page 1 of 1")).toHaveClass("op-visually-hidden");
  for (const name of ["Previous", "Next"]) {
    expect(screen.getByRole("button", { name })).toBeDisabled();
  }
});

test("Pagination takes the disabled labels from the view", () => {
  render(<Pagination page={{ number: 1, pages: 1, total: 3, size: 10 }} nouns={["chat", "chats"]}
    pagination={{ previous: { label: "Earlier", href: null }, next: { label: "Later", href: null }, page_size: null }} />);
  expect(screen.getByRole("button", { name: "Earlier" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Later" })).toBeDisabled();
});

test("Pagination uses server-built navigation and a page-size GET form with a visible label", () => {
  render(<Pagination page={{ number: 2, pages: 3, total: 21, size: 10 }} nouns={["conversation", "conversations"]}
    pagination={{
      ...steps("/runs?page=1", "/runs?page=3"),
      page_size: {
        action: "/runs", name: "limit", fields: [{ name: "matches", value: "yes" }],
        options: [{ value: "10", label: "10", selected: true }, { value: "25", label: "25", selected: false }],
      },
    }} />);
  expect(screen.getByRole("navigation", { name: "Pages" })).toHaveTextContent("11–20 of 21 conversations");
  const select = screen.getByRole("combobox", { name: "Rows per page" });
  expect(select).toHaveValue("10");
  expect(screen.getByText("Rows per page").tagName).toBe("LABEL");
  const form = select.closest("form")!;
  expect(form).toHaveAttribute("method", "get");
  expect(form).toHaveAttribute("action", "/runs");
  // The kept filters come first, so the address is the one the old size links used.
  expect([...new FormData(form).entries()]).toEqual([["matches", "yes"], ["limit", "10"]]);
  expect(screen.getByRole("button", { name: "Show" })).toHaveAttribute("type", "submit");
  fireEvent.change(select, { target: { value: "25" } });
  expect(window.location.pathname).toBe("/");
  expect(screen.getByRole("link", { name: "Previous" })).toHaveAttribute("href", "/runs?page=1");
  expect(screen.getByRole("link", { name: "Next" })).toHaveAttribute("href", "/runs?page=3");
});

test("timestamps share one format, follow the viewer's zone and never show a broken value", () => {
  const sarajevo = { timeZone: "Europe/Sarajevo" };
  expect(formatDateTime("2026-11-30T16:45:00Z", sarajevo)).toBe("30 Nov 2026, 17:45");
  expect(formatDateTime("2026-07-30T16:45:00Z", sarajevo)).toBe("30 Jul 2026, 18:45");
  expect(formatDateTime("2026-11-30T16:45:00Z", { ...sarajevo, zone: true })).toBe("30 Nov 2026, 17:45 CET");
  // Clocks went back at 03:00 CEST: one UTC hour apart, the same wall time twice.
  expect(formatTime("2026-10-25T00:30:00Z", { ...sarajevo, zone: true })).toBe("02:30 CEST");
  expect(formatTime("2026-10-25T01:30:00Z", { ...sarajevo, zone: true })).toBe("02:30 CET");
  expect(formatDateTime("2026-11-30T23:30:00", { timeZone: "Asia/Tokyo" })).toBe("1 Dec 2026, 08:30");
  expect(formatDate("2026-11-30", { timeZone: "America/Los_Angeles" })).toBe("30 Nov 2026");
  expect(formatDate("1969-07-20T20:17:00Z", { timeZone: "UTC" })).toBe("20 Jul 1969");
  expect(formatExact("2026-09-03T08:05:09+02:00", { timeZone: "UTC" })).toBe("3 Sep 2026, 06:05:09 UTC");
  for (const broken of [null, undefined, "", "not a date", "2026-13-45"]) {
    expect(formatDateTime(broken)).toBeNull();
    expect(formatRelative(broken)).toBeNull();
  }
  const now = Date.parse("2026-11-30T12:00:00Z");
  const ago = (seconds: number) => formatRelative(now - seconds * 1000, { now });
  expect([ago(10), ago(5 * 60), ago(2 * 3600), ago(3 * 86400), ago(-3600)])
    .toEqual(["Just now", "5 minutes ago", "2 hours ago", "3 days ago", "in 1 hour"]);
  expect(formatRelative("2026-11-01T12:00:00Z", { now, timeZone: "UTC" })).toBe("1 Nov 2026");
  expect([formatUpdated(now - 2000, { now }), formatUpdated(now - 10_000, { now }), formatUpdated(now - 120_000, { now })])
    .toEqual(["Last updated just now", "Last updated 10 seconds ago", "Last updated 2 minutes ago"]);

  const { container, rerender } = render(<When value="2026-11-30T12:00:00Z" style="relative" now={now + 3600_000} />);
  const time = container.querySelector("time");
  expect(time).toHaveTextContent("1 hour ago");
  expect(time).toHaveAttribute("datetime", "2026-11-30T12:00:00.000Z");
  expect(time?.getAttribute("title")).toMatch(/^30 Nov 2026, \d{2}:00:00 \S+$/);
  rerender(<When value="garbage" />);
  expect(container).toHaveTextContent(/^Not recorded$/);
});
