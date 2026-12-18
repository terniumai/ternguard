// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import {
  chatCheckNotReachableFixture, chatCheckProtectedFixture, chatCheckRunningFixture, startFirstVisitFixture,
  startNoCheckoutFixture, startReadyFixture, startRunFailedFixture, startTogetherNoPackageFixture,
} from "../src/contract.fixtures";
import type { ChatCheck, StartView } from "../src/contract";
import { StartPage } from "../src/start/StartPage";
import { type ChatState, progressText, StartScreen } from "../src/start/StartScreen";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const checked = (result: ChatCheck): ChatState => ({ status: "checked", result });

function renderStart(view: StartView, chat: ChatState = checked(chatCheckNotReachableFixture), running: string | null = null) {
  return render(<StartScreen view={view} csrf="page-token" chat={chat} running={running} />);
}

function card(title: string) {
  return screen.getByRole("article", { name: title });
}

test("the page names what ternguard is, setup, four examples and what to do next", () => {
  renderStart(startReadyFixture);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: "Get started" })).toBeVisible();
  expect(screen.getByText(startReadyFixture.explainer)).toBeVisible();
  expect(screen.getByRole("heading", { level: 2, name: "What ternguard is" })).toBeVisible();
  expect(screen.queryByRole("img")).toBeNull();
  expect(screen.getByRole("link", { name: "What ternguard checks" })).toHaveAttribute(
    "href", startReadyFixture.intro.category_overview.href);
  expect(screen.getAllByRole("article")).toHaveLength(4);
  expect(within(card(startReadyFixture.examples.cards[0].title)).getByText("Start here")).toBeVisible();
  expect(screen.getByText(startReadyFixture.examples.cards[0].content_note!)).toBeVisible();
  expect(screen.getByRole("heading", { name: "Next steps" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "Try the chat demo" })).toBeVisible();
  expect(screen.getByRole("heading", { name: "Connect your product" })).toBeVisible();
  expect(screen.getByRole("link", { name: "Explore integration" })).toHaveAttribute("href", "/integrate");
});

test("an example form carries exactly the id, the marker and the page's CSRF token", () => {
  renderStart(startReadyFixture);
  const form = card("An ordinary conversation").querySelector("form")!;
  expect(form).toHaveAttribute("method", "post");
  expect(form).toHaveAttribute("action", "/run");
  const names = [...form.querySelectorAll("input")].map((input) => input.name).sort();
  expect(names).toEqual(["_csrf", "example_id", "return_to"]);
  expect(form.querySelector<HTMLInputElement>('[name="_csrf"]')!.value).toBe("page-token");
  expect(form.querySelector<HTMLInputElement>('[name="example_id"]')!.value).toBe("ordinary");
});

test("setup leads with human-readable state and keeps provider details optional", () => {
  renderStart(startReadyFixture);
  const setup = screen.getByRole("heading", { name: "Setup" }).closest("section")!;
  expect(within(setup).getByText("Credentials found")).toBeVisible();
  expect(within(setup).getByText(/Provider connections have not been verified/)).toBeVisible();
  expect(within(setup).getAllByText("Key found")).toHaveLength(2);
  expect(within(setup).getByRole("link", { name: "Verify provider connections" })).toHaveAttribute(
    "href", "/configuration#provider-health");
  const details = within(setup).getByText("Technical details").closest("details")!;
  expect(details).not.toHaveAttribute("open");
  fireEvent.click(within(details).getByText("Technical details"));
  expect(within(details).getByText(startReadyFixture.setup.note)).toBeVisible();
  cleanup();
  renderStart(startTogetherNoPackageFixture);
  expect(screen.getByText("Setup needs attention")).toBeVisible();
  expect(screen.getByText("Needs package")).toBeVisible();
  fireEvent.click(screen.getByText("Technical details"));
  expect(screen.getByText(/Package/).textContent).toContain("not installed");
  expect(screen.getByText('.venv/bin/python -m pip install -e ".[together]"')).toBeVisible();
});

// Plan appendix A7, Get started row: busy, empty, error, incomplete.
test("busy: the running card reads Running with its time and the other Run buttons are disabled", () => {
  renderStart(startReadyFixture, checked(chatCheckRunningFixture), "risky-contact");
  const running = card(startReadyFixture.examples.cards[0].title);
  expect(within(running).getByRole("button", { name: "Running" })).toBeEnabled();
  expect(within(running).getByText(/Running, about 55 seconds/)).toBeVisible();
  for (const other of startReadyFixture.examples.cards.slice(1)) {
    expect(within(card(other.title)).getByRole("button", { name: "Run this example" })).toBeDisabled();
  }
});

test("progress: the running card counts checked exchanges, then says the whole conversation is reviewed", () => {
  const first = startReadyFixture.examples.cards[0];
  const progress = { exchange: 2, exchanges: first.exchanges, elapsed_s: 14 };
  render(<StartScreen view={startReadyFixture} csrf="page-token" chat={checked(chatCheckRunningFixture)}
    running={first.id} progress={progress} />);
  const running = card(first.title);
  expect(within(running).getByText(`Exchange 2 of ${first.exchanges} checked. 14 s so far, ${first.duration} in all.`))
    .toBeVisible();
  expect(document.querySelector(".op-visually-hidden[role=status]")).toHaveTextContent(`${first.title}: Exchange 2 of ${first.exchanges} checked.`);
  expect(progressText(first, { ...progress, exchange: first.exchanges, elapsed_s: 40 }))
    .toBe(`All ${first.exchanges} exchanges checked; reviewing the whole conversation. 40 s so far.`);
  expect(progressText({ ...first, session_review: false }, { ...progress, exchange: first.exchanges, elapsed_s: 40 }))
    .toBe(`All ${first.exchanges} exchanges checked; opening the result. 40 s so far.`);
});

test("empty: Recent conversations is absent until a conversation exists, then lists at most three", () => {
  renderStart(startFirstVisitFixture);
  expect(screen.queryByRole("heading", { name: "Recent conversations" })).toBeNull();
  cleanup();
  renderStart(startReadyFixture);
  const table = screen.getByRole("table", { name: "Recent conversations" });
  expect(within(table).getAllByRole("row")).toHaveLength(1 + startReadyFixture.recent.length);
  expect(startReadyFixture.recent.length).toBeLessThanOrEqual(3);
  // Fixture chats share one title, so the first row is found by position.
  expect(within(table).getAllByRole("link", { name: startReadyFixture.recent[0].title })[0]).toHaveAttribute(
    "href", startReadyFixture.recent[0].href);
  const destinations = screen.getByRole("navigation", { name: "Conversation destinations" });
  expect(within(destinations).getByRole("link", { name: "View all results" })).toHaveAttribute("href", "/runs");
  expect(within(destinations).getByRole("link", { name: "View all live chats" })).toHaveAttribute("href", "/sessions");
});

test("error: a failed run says what failed and links Configuration, in fixed words", () => {
  renderStart(startRunFailedFixture);
  const alert = screen.getByRole("alert");
  expect(alert).toHaveTextContent(startRunFailedFixture.error!.example_title);
  expect(alert).toHaveTextContent(startRunFailedFixture.error!.message);
  expect(alert.parentElement!.querySelector('a[href="/configuration#provider-health"]')).toBeVisible();
  expect(document.body.textContent).not.toMatch(/Traceback|Error:|Exception/);
});

test("incomplete: a card without its file says it is unavailable and has no Run button", () => {
  renderStart(startNoCheckoutFixture);
  for (const example of startNoCheckoutFixture.examples.cards) {
    const article = card(example.title);
    expect(within(article).queryByRole("button")).toBeNull();
    expect(within(article).getByText(/is unavailable: its conversation file is missing/)).toBeVisible();
  }
});

test.each([
  ["running", chatCheckRunningFixture, true],
  ["protected", chatCheckProtectedFixture, true],
  ["not reachable", chatCheckNotReachableFixture, false],
] as const)("chat check %s has its own words, and Last reported stays a separate line", (_name, result, link) => {
  renderStart(startReadyFixture, checked(result));
  const chat = screen.getByRole("heading", { name: "Try the chat demo" }).closest("section")!;
  expect(within(chat).getByText(new RegExp(`${result.label}\\.`))).toBeVisible();
  expect(within(chat).queryByRole("link", { name: "Open the chat app" }) !== null).toBe(link);
  const reported = within(chat).getByText(startReadyFixture.chat.last_reported.text);
  expect(reported.textContent).not.toMatch(/running/i);
  expect(within(chat).queryByRole("button", { name: "Copy code" })).toBeNull();
  const guide = within(chat).getByRole("link", { name: startReadyFixture.chat.launch.link.label });
  expect(guide).toHaveAttribute("href", startReadyFixture.chat.launch.link.href);
  expect(guide).toHaveAttribute("target", "_blank");
  expect(guide).toHaveAttribute("rel", "noopener noreferrer");
  expect(within(chat).getByRole("link", { name: "View live chats" })).toHaveAttribute("href", "/sessions");
});

test("while checking, the chat block says so and is not presented as running", () => {
  renderStart(startReadyFixture, { status: "checking" });
  const chat = screen.getByRole("heading", { name: "Try the chat demo" }).closest("section")!;
  expect(within(chat).getByRole("button", { name: "Checking" })).toBeDisabled();
  expect(within(chat).queryByRole("link", { name: "Open the chat app" })).toBeNull();
});

test("the page checks the chat app once after it appears and again on request, and nothing else", async () => {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify(chatCheckRunningFixture), {
    headers: { "content-type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetchMock);
  render(<StartPage view={startReadyFixture} csrf="page-token" />);
  await screen.findByText(/^Running\./);
  expect(fetchMock).toHaveBeenCalledTimes(1);
  expect(fetchMock).toHaveBeenCalledWith("/?check=chat", { headers: { Accept: "application/json" } });
  fireEvent.click(screen.getByRole("button", { name: "Check again" }));
  await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
});

test("a check the dashboard could not run reads Not checked, not Not reachable", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 502 })));
  render(<StartPage view={startReadyFixture} csrf="page-token" />);
  const chat = screen.getByRole("heading", { name: "Try the chat demo" }).closest("section")!;
  expect(await within(chat).findByText(/Not checked\./)).toBeVisible();
  expect(within(chat).queryByText(/Not reachable/)).toBeNull();
});

test("submitting a card marks the page busy", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(chatCheckNotReachableFixture), {
    headers: { "content-type": "application/json" },
  })));
  render(<StartPage view={startReadyFixture} csrf="page-token" />);
  const form = card("An ordinary conversation").querySelector("form")!;
  form.addEventListener("submit", (event) => event.preventDefault());
  fireEvent.submit(form);
  expect(await within(form).findByRole("button", { name: "Running" })).toBeVisible();
  expect(within(card("One harmful message")).getByRole("button", { name: "Run this example" })).toBeDisabled();
});

test("a run started with script shows each exchange it reports, then opens the result", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  const first = startReadyFixture.examples.cards[3];
  const running = { state: "running", exchange: 1, exchanges: first.exchanges, elapsed_s: 4, progress: "/?example_run=a1",
    target: null };
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    const body = url === "/?check=chat" ? chatCheckNotReachableFixture
      : init?.method === "POST" ? running
      : { ...running, state: "done", exchange: first.exchanges, target: "/runs/r1" };
    return new Response(JSON.stringify(body), { status: init?.method === "POST" ? 202 : 200,
      headers: { "content-type": "application/json" } });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<StartPage view={startReadyFixture} csrf="page-token" />);
  const form = card(first.title).querySelector("form")!;
  fireEvent.submit(form);
  expect(await within(form).findByText(`Exchange 1 of ${first.exchanges} checked. 4 s so far, ${first.duration} in all.`))
    .toBeVisible();
  const [, init] = fetchMock.mock.calls.find(([, options]) => options?.method === "POST")!;
  expect((init!.headers as Record<string, string>).Accept).toBe("application/json");
  expect(String(init!.body)).toContain("example_id=ordinary");
  await waitFor(() => expect(assign).toHaveBeenCalledWith("/runs/r1"), { timeout: 3000 });
});

