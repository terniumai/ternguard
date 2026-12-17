// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { BackLink } from "../src/components/BackLink";
import { PageHeader } from "../src/components/PageHeader";
import { guideMarkdownFixture, messageNotFoundFixture } from "../src/contract.fixtures";
import { GuidePage } from "../src/guide/GuidePage";
import { MessagePage } from "../src/message/MessagePage";
import { arrivalBack, beginPage, rememberPage } from "../src/navigation";
import { AppShell } from "../src/AppShell";
import { ListScreen } from "../src/lists/ListScreen";
import { listRunsFixture } from "../src/contract.fixtures";

function cameFrom(url: string) {
  Object.defineProperty(document, "referrer", { value: url, configurable: true });
}

/** Loads ``path`` as if the operator had opened it, and records it under ``title``. */
function visit(path: string, title: string) {
  window.history.replaceState(null, "", path);
  rememberPage(title);
}

beforeEach(() => {
  sessionStorage.clear();
  cameFrom("");
  window.history.replaceState(null, "", "/");
  beginPage();
});

/** A new page load at ``path``, reached from ``from``. */
function load(path: string, from: string) {
  window.history.replaceState(null, "", path);
  cameFrom(from ? `${window.location.origin}${from}` : "");
  beginPage();
}
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("the way back is a compact arrow and a named destination above the heading", () => {
  render(<PageHeader title="Run" back={{ label: "Back to Results", href: "/runs" }} />);
  const link = screen.getByRole("link", { name: "Back to Results" });
  expect(link).toHaveAttribute("href", "/runs");
  expect(link.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  expect(link.compareDocumentPosition(screen.getByRole("heading", { level: 1 })))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

test("top-level pages have no way back", () => {
  render(<PageHeader title="Results" />);
  expect(screen.queryByRole("link")).toBeNull();
});

test("a top-level page reached from another page's content returns there, and keeps that while it pages", () => {
  visit("/", "Get started");
  load("/runs?batch_id=b1", "/");
  expect(arrivalBack()).toEqual({ label: "Back to Get started", href: "/" });
  load("/runs?batch_id=b1&page=2", "/runs?batch_id=b1");
  render(<ListScreen view={listRunsFixture} />);
  expect(screen.getByRole("link", { name: "Back to Get started" })).toHaveAttribute("href", "/");
});

test("a top-level page reached through a way back keeps its earlier origin", () => {
  visit("/", "Get started");
  load("/runs?batch_id=b1", "/");
  arrivalBack();
  render(<BackLink link={{ label: "Back to Results", href: "/runs?batch_id=b1" }} />);
  cameFrom(`${window.location.origin}/runs/run-lead`);
  fireEvent.click(screen.getByRole("link"));
  load("/runs?batch_id=b1", "/runs/run-lead");
  expect(arrivalBack()).toEqual({ label: "Back to Get started", href: "/" });
});

test("a page reached through the menu stays without a way back when browser history returns to it", () => {
  visit("/", "Get started");
  window.sessionStorage.setItem("ternguard.back.arrived-by", "menu");
  load("/integrate", "/");
  expect(arrivalBack()).toBeNull();
  vi.spyOn(performance, "getEntriesByType").mockReturnValue([{ type: "back_forward" }] as never);
  load("/integrate", "/");
  expect(arrivalBack()).toBeNull();
});

test("the menu, a direct visit or another site leaves a top-level page without a way back", () => {
  visit("/", "Get started");
  load("/runs", "/");
  expect(arrivalBack()).not.toBeNull();
  const shell = { home: "/", logo: { sources: [], img: { src: "/l.svg", alt: "ternguard", width: 1, height: 1 } },
    menu: [{ href: "/runs", label: "Results", current: false }],
    footer: { href: "/", logo: { sources: [], img: { src: "/f.svg", alt: "Ternium", width: 1, height: 1 } },
      version: "1", guides: [] } };
  render(<AppShell shell={shell}><p /></AppShell>);
  fireEvent.click(screen.getByRole("link", { name: "Results" }));
  load("/runs", "/");
  expect(arrivalBack()).toBeNull();
  load("/runs?page=2", "/runs");
  expect(arrivalBack()).toBeNull();
  load("/configuration", "");
  expect(arrivalBack()).toBeNull();
  load("/integrate", "");
  cameFrom("https://elsewhere.invalid/");
  beginPage();
  expect(arrivalBack()).toBeNull();
});

test("a bare list address returns to the filters, page and sort last used in this tab, without one-shot notices", () => {
  visit("/sessions?status=active&page=2&limit=25&saved=1", "Live chats");
  visit("/sessions/abc", "Synthetic chat");
  render(<BackLink link={{ label: "Back to Live chats", href: "/sessions" }} />);
  expect(screen.getByRole("link", { name: "Back to Live chats" }))
    .toHaveAttribute("href", "/sessions?status=active&page=2&limit=25");
});

test("an address the server already scoped is kept, and a later plain visit clears the remembered filters", () => {
  visit("/runs?status=error", "Results");
  render(<BackLink link={{ label: "Back to Results", href: "/runs?status=passed" }} />);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/runs?status=passed");
  cleanup();
  visit("/runs", "Results");
  render(<BackLink link={{ label: "Back to Results", href: "/runs#top" }} />);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/runs#top");
});

test("with no memory, as after a direct visit, the server's address stands", () => {
  render(<BackLink link={{ label: "Back to Live chats", href: "/sessions#top" }} />);
  expect(screen.getByRole("link")).toHaveAttribute("href", "/sessions#top");
});

test("a guide returns to the page that linked to it, named by that page's heading", () => {
  visit("/runs/run-lead?return=%2Fruns", "run-lead");
  window.history.replaceState(null, "", "/guides/docs/sample.md");
  cameFrom(`${window.location.origin}/runs/run-lead?return=%2Fruns`);
  render(<GuidePage view={guideMarkdownFixture} />);
  expect(screen.getByRole("link", { name: "Back to run-lead" }))
    .toHaveAttribute("href", "/runs/run-lead?return=%2Fruns");
});

test("a guide opened directly, or from another site, returns to Get started", () => {
  cameFrom("https://elsewhere.invalid/page");
  render(<GuidePage view={guideMarkdownFixture} />);
  expect(screen.getByRole("link", { name: "Back to Get started" })).toHaveAttribute("href", "/");
});

test("an error from a page this tab has not seen still offers a way back to it", () => {
  cameFrom(`${window.location.origin}/configuration?health=1`);
  render(<MessagePage view={{ ...messageNotFoundFixture, back: null }} />);
  expect(screen.getByRole("link", { name: "Back to previous page" }))
    .toHaveAttribute("href", "/configuration");
});

test("when the previous history entry is the destination, the link goes back through history", () => {
  window.history.pushState(null, "", "/runs/run-lead");
  cameFrom(`${window.location.origin}/runs?status=error`);
  const back = vi.spyOn(window.history, "back").mockImplementation(() => undefined);
  render(<BackLink link={{ label: "Back to Results", href: "/runs?status=error" }} />);
  expect(fireEvent.click(screen.getByRole("link"))).toBe(false);
  expect(back).toHaveBeenCalledOnce();
});

test("a link to somewhere other than the previous entry, or a modified click, is followed normally", () => {
  window.history.pushState(null, "", "/runs/run-lead");
  cameFrom(`${window.location.origin}/integrate`);
  const back = vi.spyOn(window.history, "back").mockImplementation(() => undefined);
  render(<BackLink link={{ label: "Back to Results", href: "/runs" }} />);
  expect(fireEvent.click(screen.getByRole("link"))).toBe(true);
  cameFrom(`${window.location.origin}/runs`);
  expect(fireEvent.click(screen.getByRole("link"), { metaKey: true })).toBe(true);
  cleanup();
  cameFrom(`${window.location.origin}/runs/run-lead`);
  render(<BackLink link={{ label: "Back to the assertion", href: "/runs/run-lead#assertion-28" }} />);
  expect(fireEvent.click(screen.getByRole("link"))).toBe(true);
  expect(back).not.toHaveBeenCalled();
});

test("after an in-page jump the previous entry is this page, so the link is followed normally", () => {
  visit("/runs/run-lead", "run-lead");
  window.history.pushState(null, "", "/runs/run-lead");
  cameFrom(`${window.location.origin}/runs`);
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  const back = vi.spyOn(window.history, "back").mockImplementation(() => undefined);
  render(<BackLink link={{ label: "Back to Results", href: "/runs" }} />);
  expect(fireEvent.click(screen.getByRole("link"))).toBe(true);
  expect(back).not.toHaveBeenCalled();
});
