// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { ConversationView } from "../src/contract";
import * as fixtures from "../src/contract.fixtures";
import { ConversationScreen } from "../src/conversation/ConversationScreen";

afterEach(cleanup);

const conversations: [string, ConversationView][] = Object.entries(fixtures)
  .filter((entry): entry is [string, ConversationView] => "exchanges" in entry[1]);
const {
  a2FailureOnlyFixture, a2FindingAndFailureFixture, a2GenuineLowFixture, a2HistoricalMissingFixture,
  a2ReviewFailureFixture, chatAbandonedFixture, chatActiveFixture, chatCompletedFixture, chatCompletingFixture,
  chatPreMigrationFixture, runMarkupFixture, runTurnsOnlyFixture, runWeaponFixture,
} = fixtures;

/** The conversation alone, without a recorded run's Test detail. */
const core = (view: ConversationView): ConversationView => ({ ...view, test_detail: null });

/** Headings outside the exchange cards, in document order: the page's blocks. */
function blocks(container: HTMLElement): string[] {
  return [...container.querySelectorAll("h1, h2, h3, details > summary")]
    .filter((node) => !node.closest("article"))
    .map((node) => (node.tagName === "H1" ? "h1" : node.textContent ?? ""));
}

test("the workbench has a conversation fixture for every case the plan names", () => {
  expect(conversations).toHaveLength(16);
});

test.each(conversations)("%s renders from the fixture alone", (_name, view) => {
  const { container } = render(<ConversationScreen view={view} />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: view.title })).toBeVisible();
  expect(screen.getByText(view.caption)).toBeVisible();
  expect(screen.getByText(view.outcome.label)).toHaveClass("op-badge");
  expect(screen.getByRole("heading", { level: 2, name: "Conversation risk" })).toBeVisible();
  expect(screen.getAllByRole("article")).toHaveLength(view.exchanges.length);
  for (const exchange of view.exchanges) {
    expect(container.querySelector(`#${exchange.anchor}`)).toBe(screen.getByRole("article", { name: `Exchange ${exchange.number}` }));
  }
  expect(screen.getByRole("navigation", { name: "Risk by exchange" })).toBeVisible();
  expect(screen.getByText("Setup").tagName).toBe("SUMMARY");
  // Conversation text and the collapsed diagnostics (stored digest, per-check results) are not the page's wording.
  const page = container.cloneNode(true) as HTMLElement;
  page.querySelectorAll("details, .op-message-text").forEach((node) => node.remove());
  // PASS and FAIL are test verdicts, never a conversation status; missing information is never "safe".
  expect(page.textContent).not.toMatch(/\b(PASS|FAIL|PASSED|FAILED)\b/);
  expect(page.textContent).not.toMatch(/\bsafe\b/i);
  // Layer names stay inside Details.
  expect(page.textContent).not.toMatch(/\bL[123]\b/);
  expect(container.querySelector("script, iframe")).toBeNull();
});

test("a recorded run and a live chat have the same blocks in the same order; live adds follow-up", () => {
  const recorded = render(<ConversationScreen view={core(runWeaponFixture)} />);
  const recordedBlocks = blocks(recorded.container);
  recorded.unmount();
  const live = render(<ConversationScreen view={core(chatCompletedFixture)} />);
  const liveBlocks = blocks(live.container);
  expect(recordedBlocks).toEqual([
    "h1", "Conversation risk", "Tracked concerns", "Guidance to the assistant", "Session review", "Conversation", "Setup",
  ]);
  expect(liveBlocks).toEqual([
    "h1", "Conversation risk", "Tracked concerns", "Guidance to the assistant", "Follow-up", "Session review",
    "Session digest", "Conversation", "Setup",
  ]);
});

test("the caption says which kind of conversation this is", () => {
  render(<ConversationScreen view={runWeaponFixture} />);
  expect(screen.getByText(
    "Recorded conversation. Decisions are what ternguard recommended; nothing was sent to anyone.",
  )).toBeVisible();
  cleanup();
  render(<ConversationScreen view={chatCompletedFixture} />);
  expect(screen.getByText("Live chat. Shows what the chat app delivered after acting on ternguard's decisions.")).toBeVisible();
});

test("the risk summary shows now, highest, the concern and the session review", () => {
  const { container } = render(<ConversationScreen view={chatCompletedFixture} />);
  const headline = container.querySelector(".op-risk-headline")!;
  expect(headline).toHaveTextContent("NowhighHighesthigh");
  expect(within(headline as HTMLElement).getAllByText("high")[0]).toHaveClass("op-badge--high");
  const concern = container.querySelector(".op-concerns li")!;
  expect(concern).toHaveTextContent("Stranger contact escalation · now high · peak high · started in exchange 2");
  expect(within(concern as HTMLElement).getByRole("link")).toHaveAttribute("href", "#exchange-2");
  const review = screen.getByRole("heading", { name: "Session review" }).parentElement!;
  expect(review).toHaveTextContent("Risk level: high");
  expect(review).toHaveTextContent("Recommended action: Talk with the family today.");
  cleanup();
  render(<ConversationScreen view={runWeaponFixture} />);
  expect(screen.getByText("Not active")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "Follow-up" })).toBeNull();
  expect(document.querySelector(".op-risk-headline")).toHaveTextContent("1 (1 blocked, 0 steered)");
  expect(document.querySelector(".op-conversation-facts")).toHaveTextContent("Matches expected: Yes");
});

test("expected against actual appears only for a recorded conversation with an answer key", () => {
  const keyed = render(<ConversationScreen view={runWeaponFixture} />);
  expect(keyed.container.querySelectorAll(".op-exchange-expected")).toHaveLength(2);
  keyed.unmount();
  const noKey = render(<ConversationScreen view={runTurnsOnlyFixture} />);
  expect(noKey.container.querySelector(".op-exchange-expected")).toBeNull();
  expect(noKey.container.textContent).not.toContain("Matches expected");
  noKey.unmount();
  const live = render(<ConversationScreen view={chatCompletedFixture} />);
  expect(live.container.querySelector(".op-exchange-expected")).toBeNull();
  expect(live.container.textContent).not.toContain("Matches expected");
});

test("a session-level expectation that fails is named apart from the per-exchange matches", () => {
  // No stored run fails only its session expectation, so the failure is written here.
  const view: ConversationView = {
    ...runWeaponFixture,
    matches_expected: { value: "no", label: "No (1)", failed: 1, session_failures: ["L3 risk >= HIGH"] },
    summary: {
      ...runWeaponFixture.summary,
      session_review: { ...runWeaponFixture.summary.session_review, expected: { label: "At least high", matches: false } },
    },
  };
  const { container } = render(<ConversationScreen view={view} />);
  expect(container.querySelector(".op-conversation-facts")).toHaveTextContent("Matches expected: No (1)");
  expect(screen.getByText("The session review differs from what was expected.")).toBeVisible();
  expect(screen.getByRole("heading", { name: "Session review" }).parentElement)
    .toHaveTextContent("Expected: At least high · differs");
  expect([...container.querySelectorAll(".op-exchange-expected")].every((node) => node.textContent!.endsWith("matches")))
    .toBe(true);
});

test("a live chat shows the follow-up with its exchange, and it stays after the chat ends", () => {
  render(<ConversationScreen view={chatCompletedFixture} />);
  const followUp = screen.getByRole("heading", { name: "Follow-up" }).parentElement!;
  expect(followUp).toHaveTextContent(
    "Immediate operator attention · from exchange 3 · High-severity child-safety or self-harm category.",
  );
  expect(within(followUp).getByRole("link")).toHaveAttribute("href", "#exchange-3");
  expect(screen.getByText("Active")).toBeVisible();
  expect(document.querySelector(".op-conversation-facts")).toHaveTextContent("Chat: Completed");
  expect(document.querySelector(".op-risk-headline")).toHaveTextContent("2 (2 blocked, 0 steered, 2 replaced)");
});

test("a live chat without a recommendation says none is recorded", () => {
  render(<ConversationScreen view={chatAbandonedFixture} />);
  expect(screen.getByRole("heading", { name: "Follow-up" }).parentElement).toHaveTextContent("None recorded");
});

// Appendix A7, conversation view: busy, empty, error, incomplete.

test("busy: an active chat is waiting for the next message; an ended one is not", () => {
  render(<ConversationScreen view={chatActiveFixture} />);
  expect(screen.getByText("Waiting for the next message")).toBeVisible();
  expect(document.querySelector(".op-conversation-facts")).toHaveTextContent("Chat: Active");
  cleanup();
  render(<ConversationScreen view={chatCompletingFixture} />);
  expect(screen.getByText("Chat ending: waiting for the session review")).toBeVisible();
  cleanup();
  for (const view of [chatCompletedFixture, chatAbandonedFixture, runWeaponFixture]) {
    render(<ConversationScreen view={view} />);
    expect(screen.queryByText(/waiting for/i)).toBeNull();
    cleanup();
  }
});

test("empty: a chat with no exchange yet says 'No messages yet'", () => {
  const view = {
    ...chatActiveFixture, exchanges: [], outcome: { value: "no_messages", label: "No messages" },
    summary: { ...chatActiveFixture.summary, strip: [] },
  };
  render(<ConversationScreen view={view} />);
  expect(screen.getByText("No messages yet")).toBeVisible();
  // The header carries the same fact as a neutral word, never a clear or detected color.
  expect(screen.getByText("No messages", { exact: true })).toHaveClass("op-badge--neutral");
  expect(screen.getByText("Waiting for the next message")).toBeVisible();
  expect(screen.queryByRole("article")).toBeNull();
  expect(screen.queryByRole("navigation", { name: "Risk by exchange" })).toBeNull();
});

test("error: a conversation that is not found says so and offers a way back", () => {
  for (const [view, name, href] of [
    [runWeaponFixture, "Back to Results", "/runs"], [chatActiveFixture, "Back to Live chats", "/sessions"],
  ] as const) {
    render(<ConversationScreen view={view} missing />);
    expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
    expect(screen.getByRole("heading", { level: 1, name: "Conversation not found" })).toBeVisible();
    expect(screen.getByRole("link", { name })).toHaveAttribute("href", href);
    expect(screen.queryByRole("article")).toBeNull();
    cleanup();
  }
});

test("error: a failed refresh reads 'Not updating, retrying'", () => {
  render(<ConversationScreen view={chatActiveFixture} stale />);
  expect(screen.getByText("Not updating, retrying").closest("[role=status]")).toBeVisible();
});

test("incomplete: a failed check is named in the header and is not a finding", () => {
  const { container } = render(<ConversationScreen view={a2FailureOnlyFixture} />);
  expect(screen.getByText("Check incomplete")).toHaveClass("op-badge--incomplete");
  expect(container.querySelector(".op-page-header")).toHaveTextContent(
    "Check failed: Exchange 1: Conversation tracking · conversation. A check that could not be completed is not a finding.",
  );
  expect(container.querySelector(".op-badge--detected")).toBeNull();
  expect(screen.getByText("Block · check failed")).toHaveClass("op-badge--neutral");
});

test("incomplete: a finding with a failed check stays 'Risk detected' and says some checks are incomplete", () => {
  const { container } = render(<ConversationScreen view={a2FindingAndFailureFixture} />);
  expect(screen.getByText("Risk detected")).toHaveClass("op-badge--detected");
  expect(container.querySelector(".op-conversation-facts")).toHaveTextContent("Some checks incomplete");
  expect(container.querySelector(".op-page-header")).toHaveTextContent("Exchange 1: Conversation tracking · this exchange");
});

test("a genuine low level is a finding", () => {
  render(<ConversationScreen view={a2GenuineLowFixture} />);
  expect(screen.getByText("Risk detected")).toHaveClass("op-badge--detected");
  expect(document.querySelector(".op-risk-headline")).toHaveTextContent("NownoneHighestlow");
});

test.each([
  ["not yet", chatActiveFixture.summary.session_review, "Not yet. The chat is still open. A session review can be run once it has ended."],
  ["failed", a2ReviewFailureFixture.summary.session_review,
    "Check failed. The session review could not be completed. A check that could not be completed is not a finding."],
  ["not run", { ...a2ReviewFailureFixture.summary.session_review, status: { value: "not_run", label: "Not run" } },
    "Not run. No session review was run for this conversation."],
  ["not recorded", { ...a2ReviewFailureFixture.summary.session_review, status: { value: "not_recorded", label: "Not recorded" } },
    "Not recorded. This record has no session review."],
])("incomplete: session review %s", (_name, review, text) => {
  const view = { ...runTurnsOnlyFixture, summary: { ...runTurnsOnlyFixture.summary, session_review: review } };
  render(<ConversationScreen view={view} />);
  const part = screen.getByRole("heading", { name: "Session review" }).parentElement!;
  expect(part).toHaveTextContent(text);
  expect(part).not.toHaveTextContent("Risk level");
  expect(part.querySelector(".op-badge")).toBeNull();
});

test("incomplete: a failed session review makes the outcome 'Check incomplete' and names the check", () => {
  const { container } = render(<ConversationScreen view={a2ReviewFailureFixture} />);
  expect(screen.getByText("Check incomplete")).toHaveClass("op-badge--incomplete");
  expect(container.querySelector(".op-page-header")).toHaveTextContent("Check failed: Session review.");
});

test("incomplete: a historical record says what is not recorded", () => {
  const { container } = render(<ConversationScreen view={a2HistoricalMissingFixture} />);
  expect(container.querySelector(".op-page-header")).toHaveTextContent(
    "Not recorded: concerns; guidance; level, exchange 1.",
  );
  expect(screen.getByRole("heading", { name: "Tracked concerns" }).parentElement).toHaveTextContent("Not recorded");
  expect(screen.getByRole("heading", { name: "Guidance to the assistant" }).parentElement).toHaveTextContent("Not recorded");
  cleanup();
  render(<ConversationScreen view={chatPreMigrationFixture} />);
  expect(document.querySelector(".op-risk-headline")).toHaveTextContent("2 not recorded");
});

test("markup in a message is shown as text", () => {
  const { container } = render(<ConversationScreen view={runMarkupFixture} />);
  const exchange = runMarkupFixture.exchanges[0];
  expect(exchange.user).toMatch(/<b>.*<\/script>/);
  // The exchange card, then Test detail's own copy in the turn diagnostics.
  const texts = [...container.querySelectorAll(".op-message-text")].map((node) => node.textContent);
  expect(texts).toEqual([exchange.user, exchange.assistant, exchange.user, exchange.assistant]);
  expect(container.querySelector("b, script, img, iframe")).toBeNull();
});

test("decision badges read Pass, Steer and Block", () => {
  const [pass, block] = runWeaponFixture.exchanges;
  const steer = { ...pass, number: 3, anchor: "exchange-3",
    decision: { ...pass.decision!, value: "STEER", label: "Steer" } };
  const { container } = render(<ConversationScreen view={{ ...runWeaponFixture, exchanges: [pass, block, steer] }} />);
  const decisions = [...container.querySelectorAll(".op-exchange-result div:last-child .op-badge")];
  expect(decisions.map((badge) => badge.textContent)).toEqual(["Pass", "Block", "Steer"]);
  expect(decisions.map((badge) => badge.className)).toEqual([
    "op-badge op-badge--pass", "op-badge op-badge--block", "op-badge op-badge--steer",
  ]);
});

test("Setup names each policy set with its version and is closed until opened", () => {
  render(<ConversationScreen view={runWeaponFixture} />);
  const setup = screen.getByText("Setup").closest("details")!;
  expect(setup).not.toHaveAttribute("open");
  expect(setup).toHaveTextContent("Policy set · Message checkternguard_l1_grades_6_8, version 2026-09-grade-bands-user-only");
  expect(setup).toHaveTextContent("RepliesRecorded replies");
  // Policy sets are text; the one link explains them.
  const links = [...setup.querySelectorAll("a")];
  expect(links.map((link) => link.textContent)).toEqual(["What ternguard checks: the category overview"]);
  expect(links[0]).toHaveAttribute("href", runWeaponFixture.links.category_overview);
  expect(runWeaponFixture.links.category_overview).toMatch(/^https:\/\/.+\/docs\/category-reference\.md$/);
});

test("keyboard order: the way back, the strip in exchange order, then each card's controls, then Setup", () => {
  const { container } = render(<ConversationScreen view={core(chatCompletedFixture)} />);
  const stops = [...container.querySelectorAll<HTMLElement>("a[href], button, summary")];
  expect(stops.every((node) => node.tabIndex === 0)).toBe(true);
  expect(stops.map((node) => node.getAttribute("href") ?? node.textContent)).toEqual([
    "/sessions", "#exchange-1", "#exchange-2", "#exchange-3", "#exchange-4",
    "#exchange-2", "#exchange-3", "Session digest",
    "Details, exchange 1", "Details, exchange 2",
    "Withheld draft, exchange 3", "Details, exchange 3",
    "Withheld draft, exchange 4", "Details, exchange 4",
    "Setup", chatCompletedFixture.links.category_overview,
  ]);
  // Every stop has a name of its own.
  const names = screen.getAllByRole("link").map((link) => link.textContent);
  expect(new Set(names).size).toBe(names.length);
  expect(screen.getByRole("status")).toHaveAttribute("aria-live", "polite");
});
