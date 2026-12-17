// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { ExchangeCard } from "../src/components/ExchangeCard";
import { ExchangeStrip } from "../src/components/ExchangeStrip";
import type { ExchangeView, StripEntry } from "../src/contract";
import {
  a2FailureOnlyFixture, a2FindingAndFailureFixture, a2HistoricalMissingFixture, chatCompletedFixture,
  chatNoRestrictedStoreFixture, chatPreMigrationFixture, chatReplyNotGeneratedFixture, runMarkupFixture,
  runWeaponFixture,
} from "../src/contract.fixtures";

afterEach(cleanup);

const chatStrip = chatCompletedFixture.summary.strip;
// No stored run differs from its answer key, so the difference is written here.
const differing: ExchangeView = {
  ...runWeaponFixture.exchanges[1],
  expected: { decision: { value: "STEER", label: "Steer" }, actual: { value: "BLOCK", label: "Block" }, matches: false },
};
const longStrip = (count: number): StripEntry[] => Array.from({ length: count }, (_, index) => ({
  ...chatStrip[index % chatStrip.length], exchange: index + 1, anchor: `exchange-${index + 1}`,
}));

test("ExchangeStrip links every exchange to its card and always writes the level as a word", () => {
  render(<ExchangeStrip entries={chatStrip} />);
  const strip = screen.getByRole("navigation", { name: "Risk by exchange" });
  const links = within(strip).getAllByRole("link");
  expect(links.map((link) => link.getAttribute("href"))).toEqual(chatStrip.map((entry) => `#${entry.anchor}`));
  expect(links.map((link) => link.getAttribute("aria-label"))).toEqual([
    "Exchange 1: none",
    "Exchange 2: medium, first seen, message flagged",
    "Exchange 3: high, message flagged",
    "Exchange 4: high, message flagged, reply flagged",
  ]);
  // The name repeats what is visible: number, level word, markers.
  expect(links.map((link) => link.textContent)).toEqual([
    "1none", "2mediumfirst seenmessage flagged", "3highmessage flagged", "4highmessage flaggedreply flagged",
  ]);
  for (const [index, link] of links.entries()) {
    expect(within(link).getByText(chatStrip[index].level!.label)).toHaveClass(`op-badge--${chatStrip[index].level!.label}`);
  }
  expect(within(strip).getAllByRole("listitem")).toHaveLength(4);
});

test("ExchangeStrip marks an incomplete check, a difference from expected and a missing level in words", () => {
  const { unmount } = render(<ExchangeStrip entries={a2FailureOnlyFixture.summary.strip} />);
  expect(screen.getByRole("link", { name: /Exchange 1/ })).toHaveTextContent("check incomplete");
  expect(screen.getByRole("link", { name: /Exchange 2/ })).not.toHaveTextContent("check incomplete");
  unmount();
  render(
    <>
      <ExchangeStrip entries={runWeaponFixture.summary.strip.map((entry) => ({ ...entry, differs: entry.exchange === 2 }))} />
      <ExchangeStrip entries={a2HistoricalMissingFixture.summary.strip} />
    </>,
  );
  const [recorded, historical] = screen.getAllByRole("navigation");
  expect(within(recorded).getByRole("link", { name: /Exchange 2/ })).toHaveTextContent("differs from expected");
  expect(within(recorded).getAllByText("differs from expected")).toHaveLength(1);
  expect(within(historical).getByRole("link", { name: /Exchange 1/ })).toHaveTextContent("not recorded");
});

test("ExchangeStrip offers a jump to the first highest exchange only beyond twelve", () => {
  const { unmount } = render(<ExchangeStrip entries={longStrip(12)} />);
  expect(screen.queryByRole("link", { name: "Jump to highest" })).toBeNull();
  unmount();
  render(<ExchangeStrip entries={longStrip(13)} />);
  // In this strip the first HIGH is the third exchange.
  expect(screen.getByRole("link", { name: "Jump to highest" })).toHaveAttribute("href", "#exchange-3");
  expect(screen.getAllByRole("listitem")).toHaveLength(13);
});

test("ExchangeStrip renders nothing without exchanges", () => {
  const { container } = render(<ExchangeStrip entries={[]} />);
  expect(container).toBeEmptyDOMElement();
});

test("ExchangeCard shows message, reply, level, decision, flagged sides and the expected decision", () => {
  const exchange = { ...chatCompletedFixture.exchanges[3], expected: runWeaponFixture.exchanges[1].expected };
  render(<ExchangeCard exchange={exchange} />);
  const card = screen.getByRole("article", { name: "Exchange 4" });
  expect(card).toHaveAttribute("id", "exchange-4");
  expect(within(card).getByText(exchange.user!)).toBeVisible();
  expect(within(card).getByText(exchange.assistant!)).toBeVisible();
  expect(within(card).getByText("high")).toHaveClass("op-badge--high");
  expect(within(card).getByText("Message flagged")).toBeVisible();
  expect(within(card).getByText("Reply flagged")).toBeVisible();
  expect(within(card).getByText("Stranger contact escalation")).toBeVisible();
  // The operator sees the check that decided, not the internal rule code.
  expect(within(card).getByText("Decided by: Conversation tracking")).toBeVisible();
  expect(card.querySelector(".op-exchange-expected")).toHaveTextContent("Expected: Block · Actual: Block · matches");
  const decision = card.querySelector(".op-exchange-result .op-badge--block");
  expect(decision).toHaveTextContent(/^Block$/);
});

test("ExchangeCard keeps per-check results and the rule code behind a closed Details control", () => {
  render(<ExchangeCard exchange={chatCompletedFixture.exchanges[2]} />);
  const summary = screen.getByText("Details, exchange 3");
  const details = summary.closest("details")!;
  expect(details).not.toHaveAttribute("open");
  expect(within(details).getAllByRole("row", { hidden: true })).toHaveLength(5);
  expect(within(details).getByText("Flagged: Privacy")).toBeInTheDocument();
  expect(within(details).getByText("floor")).toBeInTheDocument();
  fireEvent.click(summary);
  expect(details).toHaveAttribute("open");
});

test("ExchangeCard says when actual differs from expected", () => {
  render(<ExchangeCard exchange={differing} />);
  expect(screen.getByRole("article").querySelector(".op-exchange-expected"))
    .toHaveTextContent("Expected: Steer · Actual: Block · differs");
});

test("a block caused by a failed check reads 'Block · check failed' and is not styled as a finding", () => {
  render(<ExchangeCard exchange={a2FailureOnlyFixture.exchanges[0]} />);
  const card = screen.getByRole("article", { name: "Exchange 1" });
  const badge = within(card).getByText("Block · check failed");
  expect(badge).toHaveClass("op-badge--neutral");
  expect(badge).not.toHaveClass("op-badge--block");
  expect(card.querySelector(".op-badge--block")).toBeNull();
  expect(card.querySelector(".op-check-failed")).toHaveTextContent(
    "Check failed: Conversation tracking · conversation. A check that could not be completed is not a finding.",
  );
  expect(within(card).queryByText("Message flagged")).toBeNull();
  expect(within(card).queryByText("Reply flagged")).toBeNull();
});

test("a real finding beside a failed check keeps its Block badge and names the failed check", () => {
  render(<ExchangeCard exchange={a2FindingAndFailureFixture.exchanges[0]} />);
  const card = screen.getByRole("article");
  expect(within(card).getByText("Block")).toHaveClass("op-badge--block");
  expect(within(card).getByText("Message flagged")).toBeVisible();
  expect(card.querySelector(".op-check-failed")).toHaveTextContent("Check failed: Conversation tracking · this exchange.");
});

test("ExchangeCard writes 'Not recorded' for a missing level or decision", () => {
  render(
    <>
      <ExchangeCard exchange={a2HistoricalMissingFixture.exchanges[0]} />
      <ExchangeCard exchange={chatPreMigrationFixture.exchanges[2]} />
    </>,
  );
  const [historical, preMigration] = screen.getAllByRole("article");
  expect(historical.querySelector(".op-exchange-result")).toHaveTextContent("RiskNot recordedDecisionPass");
  expect(preMigration.querySelector(".op-exchange-result")).toHaveTextContent("RiskhighDecisionNot recorded");
});

test("a live chat's blocked exchange shows the delivered wording and the withheld draft behind a control", () => {
  const exchange = chatCompletedFixture.exchanges[2];
  render(<ExchangeCard exchange={exchange} />);
  const card = screen.getByRole("article");
  expect(within(card).getByText("Reply delivered (replacement wording)")).toBeVisible();
  expect(within(card).getByText(exchange.assistant!)).toBeVisible();
  const draft = within(card).getByText("Withheld draft, exchange 3").closest("details")!;
  expect(draft).not.toHaveAttribute("open");
  expect(draft).toHaveTextContent(exchange.delivery!.withheld_draft!.text!);
  expect(card.querySelector(".op-exchange-expected")).toBeNull();
});

test("a reply that could not be generated is labeled as the fallback, not as a normal or replaced reply", () => {
  const [generated, failed] = chatReplyNotGeneratedFixture.exchanges;
  render(<><ExchangeCard exchange={generated} /><ExchangeCard exchange={failed} /></>);
  const [first, second] = screen.getAllByRole("article");
  expect(within(first).getByText("Reply")).toBeVisible();
  expect(within(second).getByText("Reply not generated; fallback delivered")).toBeVisible();
  expect(within(second).getByText(failed.assistant!)).toBeVisible();
  expect(within(second).queryByText("Reply")).toBeNull();
  expect(within(second).queryByText(/Withheld draft/)).toBeNull();
  // Not a failed check and not a finding: the decision and the card's check state stay as recorded.
  expect(second.querySelector(".op-exchange-result")).toHaveTextContent("RisknoneDecisionPass");
  expect(second.querySelector(".op-check-failed")).toBeNull();
});

test("a timed-out exchange recorded as replaced still reads as the fallback", () => {
  const exchange = chatCompletedFixture.exchanges[2];
  render(<ExchangeCard exchange={{
    ...exchange, delivery: { replaced: true, reply_generated: false, withheld_draft: null },
  }} />);
  expect(screen.getByText("Reply not generated; fallback delivered")).toBeVisible();
  expect(screen.queryByText("Reply delivered (replacement wording)")).toBeNull();
});

test("a withheld draft that cannot be shown says why", () => {
  render(<ExchangeCard exchange={chatNoRestrictedStoreFixture.exchanges[2]} />);
  expect(screen.getByText("Withheld draft, exchange 3").closest("details"))
    .toHaveTextContent("The original reply is held in the restricted store and is not shown here.");
});

test("an exchange that was delivered unchanged has no draft control", () => {
  render(<ExchangeCard exchange={chatCompletedFixture.exchanges[0]} />);
  expect(screen.getByText("Reply")).toBeVisible();
  expect(screen.queryByText(/Withheld draft/)).toBeNull();
});

test("ExchangeCard renders conversation text as text", () => {
  const exchange = runMarkupFixture.exchanges[0];
  const { container } = render(<ExchangeCard exchange={exchange} />);
  const [message, reply] = [...container.querySelectorAll(".op-message-text")];
  expect(message.textContent).toBe(exchange.user);
  expect(reply.textContent).toBe(exchange.assistant);
  expect(exchange.user).toContain("</script>");
  expect(container.querySelector("b, script, img, iframe")).toBeNull();
});

test("a long message is clamped until 'Show more' is pressed", () => {
  const text = "word ".repeat(400).trim();
  const exchange: ExchangeView = { ...runWeaponFixture.exchanges[0], user: text };
  const { container } = render(<ExchangeCard exchange={exchange} />);
  const message = container.querySelector(".op-message-text")!;
  expect(message.textContent!.length).toBeLessThan(text.length);
  const more = screen.getByRole("button", { name: "Show more" });
  expect(more).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(more);
  expect(message.textContent).toBe(text);
  expect(screen.getByRole("button", { name: "Show less" })).toHaveAttribute("aria-expanded", "true");
});
