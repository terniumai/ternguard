// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, renderHook, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ConversationView } from "../src/contract";
import {
  chatAbandonedFixture, chatActiveFixture, chatCompletedFixture, chatCompletingFixture, listSessionsFixture,
  runWeaponFixture,
} from "../src/contract.fixtures";
import { ConversationPage } from "../src/conversation/ConversationPage";
import { REFRESH_INTERVAL_MS, useRefresh } from "../src/page-data";

const url = "http://dashboard.test/sessions/abc";
const statusOf = (view: ConversationView) => view.status?.value;
const json = (view: unknown, status = 200) =>
  new Response(JSON.stringify(view), { status, headers: { "Content-Type": "application/json; charset=utf-8" } });
const html = (status = 200) => new Response("<html>Sign in</html>", { status, headers: { "Content-Type": "text/html" } });

let fetchMock: ReturnType<typeof vi.fn>;
let hidden = false;

beforeEach(() => {
  vi.useFakeTimers();
  fetchMock = vi.fn();
  hidden = false;
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const tick = () => act(async () => { await vi.advanceTimersByTimeAsync(REFRESH_INTERVAL_MS); });
const start = (view: ConversationView) => renderHook(() => useRefresh(view, statusOf, { url }));

test("a recorded or ended conversation is never refreshed", async () => {
  start(runWeaponFixture);
  start(chatCompletedFixture);
  await tick();
  await tick();
  expect(fetchMock).not.toHaveBeenCalled();
});

test("continuous refresh polls an empty Live chats list and accepts its first row", async () => {
  const empty = { ...listSessionsFixture, rows: [], page: { ...listSessionsFixture.page, total: 0 } };
  fetchMock.mockResolvedValue(json(listSessionsFixture));
  const { result } = renderHook(() => useRefresh(empty, () => null, { url, continuous: true }));
  await tick();
  expect(result.current.view.rows.length).toBeGreaterThan(0);
  expect(result.current.updates).toBe(1);
  expect(result.current.failed).toBe(false);
  await tick();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

test("continuous refresh retries after failure and records its last success", async () => {
  fetchMock.mockResolvedValueOnce(html(500)).mockResolvedValueOnce(json(listSessionsFixture));
  const { result } = renderHook(() => useRefresh(listSessionsFixture, () => null, {
    url, continuous: true,
  }));
  const initial = result.current.lastSuccessfulAt;
  await tick();
  expect(result.current.failed).toBe(true);
  await tick();
  expect(result.current.failed).toBe(false);
  expect(result.current.lastSuccessfulAt).toBeGreaterThan(initial);
});

test("the refresh is a GET of the same URL that asks for JSON and sends nothing else", async () => {
  fetchMock.mockResolvedValue(json(chatActiveFixture));
  start(chatActiveFixture);
  await tick();
  expect(fetchMock).toHaveBeenCalledExactlyOnceWith(url, { headers: { Accept: "application/json" } });
});

test("without a URL option the page's own address is requested", async () => {
  fetchMock.mockResolvedValue(json(chatActiveFixture));
  renderHook(() => useRefresh(chatActiveFixture, statusOf));
  await tick();
  expect(fetchMock.mock.calls[0][0]).toBe(window.location.href);
});

test("a chat is followed through completing to completed, and then the refresh stops without a reload", async () => {
  fetchMock
    .mockResolvedValueOnce(json(chatActiveFixture))
    .mockResolvedValueOnce(json(chatCompletingFixture))
    .mockResolvedValueOnce(json(chatCompletingFixture))
    .mockResolvedValueOnce(json(chatCompletedFixture));
  const { result } = start(chatActiveFixture);
  await tick();
  expect(result.current.updates).toBe(0);
  await tick();
  expect(result.current.view.status?.value).toBe("completing");
  expect(result.current.updates).toBe(1);
  await tick();
  expect(result.current.updates).toBe(1);
  await tick();
  expect(result.current.view.status?.value).toBe("completed");
  expect(result.current.updates).toBe(2);
  await tick();
  await tick();
  expect(fetchMock).toHaveBeenCalledTimes(4);
});

test.each(["abandoned", "error"])("a chat that turns %s ends the refresh and shows its status", async (value) => {
  const ended = { ...chatAbandonedFixture, status: { ...chatAbandonedFixture.status!, value } };
  fetchMock.mockResolvedValue(json(ended));
  const { result } = start(chatActiveFixture);
  await tick();
  expect(result.current.view.status?.value).toBe(value);
  await tick();
  expect(fetchMock).toHaveBeenCalledOnce();
});

test.each([
  ["401", () => Promise.resolve(html(401))],
  ["a JSON 500", () => Promise.resolve(json({ error: "boom" }, 500))],
  ["an HTML answer", () => Promise.resolve(html())],
  ["a network error", () => Promise.reject(new TypeError("offline"))],
  ["a body that is not JSON", () => Promise.resolve(new Response("<", { headers: { "Content-Type": "application/json" } }))],
])("%s is a failed refresh that is retried", async (_name, answer) => {
  fetchMock.mockImplementationOnce(answer).mockResolvedValue(json(chatCompletingFixture));
  const { result } = start(chatActiveFixture);
  await tick();
  expect(result.current.failed).toBe(true);
  expect(result.current.view).toBe(chatActiveFixture);
  await tick();
  expect(result.current.failed).toBe(false);
  expect(result.current.view.status?.value).toBe("completing");
});

test("a conversation that is gone stops the refresh", async () => {
  fetchMock.mockResolvedValue(json({ error: "Session not found." }, 404));
  const { result } = start(chatActiveFixture);
  await tick();
  expect(result.current.missing).toBe(true);
  await tick();
  expect(fetchMock).toHaveBeenCalledOnce();
});

test("the refresh pauses while the tab is hidden and resumes at once when it is shown", async () => {
  fetchMock.mockResolvedValue(json(chatActiveFixture));
  start(chatActiveFixture);
  hidden = true;
  document.dispatchEvent(new Event("visibilitychange"));
  await tick();
  await tick();
  expect(fetchMock).not.toHaveBeenCalled();
  hidden = false;
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(fetchMock).toHaveBeenCalledOnce();
  await tick();
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

test("unmounting stops the refresh", async () => {
  fetchMock.mockResolvedValue(json(chatActiveFixture));
  const { unmount } = start(chatActiveFixture);
  unmount();
  await tick();
  expect(fetchMock).not.toHaveBeenCalled();
});

test("the page says when it stops updating and announces a change politely", async () => {
  fetchMock
    .mockResolvedValueOnce(html(401))
    .mockResolvedValueOnce(json(chatCompletingFixture));
  render(<ConversationPage view={chatActiveFixture} refresh={{ url }} />);
  const [region] = screen.getAllByRole("status");
  expect(region).toHaveAttribute("aria-live", "polite");
  expect(region).toBeEmptyDOMElement();
  expect(screen.queryByText("Not updating, retrying")).toBeNull();
  await tick();
  expect(screen.getByText("Not updating, retrying")).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(chatActiveFixture.exchanges.length);
  await tick();
  expect(screen.queryByText("Not updating, retrying")).toBeNull();
  expect(screen.getAllByRole("article")).toHaveLength(chatCompletingFixture.exchanges.length);
  expect(screen.getAllByRole("status")[0]).toHaveTextContent("Conversation updated: 4 exchanges, chat ending");
});

test("a conversation deleted while the page is open reads as not found, with a way back", async () => {
  fetchMock.mockResolvedValue(json({ error: "Session not found." }, 404));
  render(<ConversationPage view={chatActiveFixture} refresh={{ url }} />);
  await tick();
  expect(screen.getByRole("heading", { level: 1, name: "Conversation not found" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Back to Live chats" })).toHaveAttribute("href", "/sessions");
});
