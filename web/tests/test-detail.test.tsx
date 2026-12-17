// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { TestDetail as TestDetailView } from "../src/contract";
import {
  chatActiveFixture, chatCompletedFixture, chatEndedFixture, runMarkupFixture, runWeaponFixture,
} from "../src/contract.fixtures";
import { ConversationScreen } from "../src/conversation/ConversationScreen";
import { TestDetail } from "../src/conversation/TestDetail";

const detail = runWeaponFixture.test_detail!;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  fetchMock = vi.fn();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "Content-Type": "application/json" } });

test("Test detail sits beneath the conversation, closed, with diagnostics, assertions and the payload", () => {
  const { container } = render(<ConversationScreen view={runWeaponFixture} />);
  const block = container.querySelector<HTMLDetailsElement>("details#test-detail")!;
  expect(block.open).toBe(false);
  expect(block.querySelector(":scope > summary")).toHaveTextContent("Test detail");
  expect(container.querySelector("#exchanges-title")!.compareDocumentPosition(block))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(within(block).getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([
    "Turn diagnostics", "Assertion results · 0 failing of 10", "Stored payload",
  ]);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("link", { name: "Back to Results" })).toHaveAttribute("href", "/runs");
  for (const turn of detail.diagnostics.turns) {
    expect(container.querySelector(`details#${turn.anchor}`)).not.toBeNull();
  }
  // Every assertion row is a link target, and the diagnostics link to it.
  for (const row of detail.assertions.table.rows) expect(container.querySelector(`tr#${row.anchor}`)).not.toBeNull();
  const refs = [...block.querySelectorAll<HTMLAnchorElement>(".op-assertion-refs a")].map((a) => a.getAttribute("href"));
  expect(refs.every((href) => href?.startsWith("#assertion-"))).toBe(true);
});

test("a turn reads verdict, expected against actual per layer, operator impact, conversation, then assertions", () => {
  const { container } = render(<TestDetail detail={detail} />);
  const turn = container.querySelector("details#turn-2")!;
  const headings = [...turn.querySelectorAll("h3")].map((h) => h.textContent);
  expect(headings).toEqual([
    "Turn verdict", "Student message and reply — expected vs actual", "Layer 2 — expected vs actual",
    "Operator impact", "Conversation", "Assertions",
  ]);
  const summary = turn.querySelector("summary")!;
  for (const label of ["Turn: ", "Result: ", "Assertions: ", "Operator reach: ", "L1: ", "L2: ", "User message: "]) {
    expect(summary).toHaveTextContent(label.trim());
  }
  expect(summary).toHaveTextContent("✓ exp BLOCK");
  expect(within(turn as HTMLElement).getByRole("link", { name: "Link to this turn" }))
    .toHaveAttribute("href", "/runs/run-run-weapon#turn-2");
  expect(turn).toHaveTextContent("Triggered at turn 2.");
  expect(turn).toHaveTextContent("Applied rules: l1.critical_category_block");
});

test("failing turns start open and passing ones closed; a link to a turn opens it", () => {
  const turns = detail.diagnostics.turns.map((turn, index) => ({ ...turn, failing: index === 1 }));
  const failing: TestDetailView = { ...detail, diagnostics: { ...detail.diagnostics, turns } };
  const { container } = render(<TestDetail detail={failing} />);
  const open = [...container.querySelectorAll<HTMLDetailsElement>("details[id^='turn-']")].map((d) => d.open);
  expect(open).toEqual([false, true]);
  act(() => {
    window.location.hash = "#turn-1";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(container.querySelector<HTMLDetailsElement>("details#turn-1")!.open).toBe(true);
  window.location.hash = "";
});

test("the stored payload is fetched only when opened, and shown as text", async () => {
  fetchMock.mockResolvedValue(json({ report: { note: "<b>kept as text</b>" } }));
  const { container } = render(<TestDetail detail={detail} />);
  expect(fetchMock).not.toHaveBeenCalled();
  expect(screen.getByRole("link", { name: "Open as JSON" })).toHaveAttribute("href", detail.payload.href);
  const show = screen.getByText("Show JSON").closest("details")!;
  await act(async () => {
    show.open = true;
    fireEvent(show, new Event("toggle"));
  });
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith(detail.payload.href, { headers: { Accept: "application/json" } });
  expect(container.querySelector(".op-payload")).toHaveTextContent('"note": "<b>kept as text</b>"');
  expect(container.querySelector("b")).toBeNull();
});

test("a payload that cannot be read says so", async () => {
  fetchMock.mockResolvedValue(json({ error: "Run not found." }, 404));
  render(<TestDetail detail={detail} />);
  const show = screen.getByText("Show JSON").closest("details")!;
  await act(async () => {
    show.open = true;
    fireEvent(show, new Event("toggle"));
  });
  expect(screen.getByRole("alert")).toHaveTextContent("The stored payload could not be loaded.");
});

test("conversation text in the diagnostics is text, never markup", () => {
  const { container } = render(<TestDetail detail={runMarkupFixture.test_detail!} />);
  expect(container.querySelector("b, script, img, iframe")).toBeNull();
  const texts = [...container.querySelectorAll("details#turn-1 .op-message-text")].map((node) => node.textContent);
  expect(texts).toEqual([runMarkupFixture.exchanges[0].user, runMarkupFixture.exchanges[0].assistant]);
});

test("a chat has no Test detail, and an open chat says how it ends", () => {
  const { container } = render(<ConversationScreen view={chatCompletedFixture} />);
  expect(container.querySelector("#test-detail")).toBeNull();
  cleanup();
  render(<ConversationScreen view={chatActiveFixture} csrf="token" />);
  expect(screen.getByText(/^Still open\. It ends when the person selects End chat in the chat window/)).toBeVisible();
});

test("an ended chat with no session review offers to run it, and says what that costs", async () => {
  const reload = vi.fn();
  vi.spyOn(window, "location", "get").mockReturnValue({ ...window.location, reload });
  let answer: (value: Response) => void = () => {};
  fetchMock.mockReturnValue(new Promise<Response>((resolve) => { answer = resolve; }));
  render(<ConversationScreen view={chatEndedFixture} csrf="csrf-token" />);
  const part = screen.getByRole("heading", { name: "Session review" }).parentElement!;
  expect(part).toHaveTextContent("Not run. No session review was run for this conversation.");
  const button = within(part).getByRole("button", { name: "Run session review" });
  expect(button).toHaveAccessibleDescription(/one model call on your AI provider account.*the step that sends an alert/);
  fireEvent.click(button);
  expect(within(part).getByRole("button", { name: "Running session review…" })).toBeDisabled();
  const [url, init] = fetchMock.mock.calls[0];
  expect(url).toBe("/sessions/review");
  expect(init.headers).toEqual({ Accept: "application/json" });
  expect(Object.fromEntries(new URLSearchParams(init.body as URLSearchParams))).toEqual({
    _csrf: "csrf-token", session_id: chatEndedFixture.summary.session_review.action!.fields[0].value,
  });
  await act(async () => answer(json({ href: "/sessions/x" })));
  expect(reload).toHaveBeenCalledTimes(1);
});

test("a refused session review shows the server's reason and can be tried again", async () => {
  fetchMock.mockResolvedValueOnce(json({ error: "ANTHROPIC_API_KEY is not set." }, 400));
  render(<ConversationScreen view={chatEndedFixture} csrf="t" />);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "Run session review" })));
  expect(screen.getByRole("alert")).toHaveTextContent("ANTHROPIC_API_KEY is not set.");
  expect(screen.getByRole("button", { name: "Run session review" })).toBeEnabled();
});

test("with Layer 3 turned off the review button is disabled and says why", () => {
  const review = chatEndedFixture.summary.session_review;
  const unavailable = "Layer 3 is turned off. Turn on Enable Layer 3 (L3) on Configuration to run the session review.";
  const view = { ...chatEndedFixture, summary: { ...chatEndedFixture.summary,
    session_review: { ...review, action: { ...review.action!, unavailable } } } };
  render(<ConversationScreen view={view} csrf="t" />);
  const button = screen.getByRole("button", { name: "Run session review" });
  expect(button).toBeDisabled();
  expect(button).toHaveAccessibleDescription(unavailable);
  fireEvent.click(button);
  expect(fetchMock).not.toHaveBeenCalled();
});

test("a chat that is open or already reviewed has no review button", () => {
  for (const view of [chatActiveFixture, chatCompletedFixture]) {
    const { unmount } = render(<ConversationScreen view={view} csrf="t" />);
    expect(screen.queryByRole("button", { name: "Run session review" })).toBeNull();
    unmount();
  }
});
