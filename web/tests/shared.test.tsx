// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Button } from "../src/components/Button";
import { Card } from "../src/components/Card";
import { Disclosure } from "../src/components/Disclosure";
import { Field, FormActions } from "../src/components/Field";
import { LevelBadge } from "../src/components/LevelBadge";
import { PageHeader } from "../src/components/PageHeader";
import { PostForm } from "../src/components/PostForm";
import { Section } from "../src/components/Section";
import type { PageEnvelope } from "../src/contract";
import { listRunsFixture } from "../src/contract.fixtures";
import { fetchJson, FetchJsonError } from "../src/page-data";
import { Screen, ScreenBoundary } from "../src/screens";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

test("PostForm posts the CSRF token and hidden fields", () => {
  const onSubmit = vi.fn();
  const { container } = render(
    <PostForm action="/sessions/review" csrf="csrf-value" fields={[{ name: "session_id", value: "s1" }]}
      onSubmit={onSubmit}>
      <Button type="submit">Review</Button>
    </PostForm>,
  );
  const form = container.querySelector("form")!;
  expect(form).toHaveAttribute("method", "post");
  expect(form).toHaveAttribute("action", "/sessions/review");
  expect([...new FormData(form).entries()]).toEqual([["_csrf", "csrf-value"], ["session_id", "s1"]]);
  fireEvent.submit(form);
  expect(onSubmit).toHaveBeenCalledOnce();
});

test("Field labels one control and describes it with its hint and error", () => {
  render(
    <Field label="Policy name" hint="Letters and underscores" error="A name is required." required>
      <input name="name" />
    </Field>,
  );
  const input = screen.getByRole("textbox", { name: /Policy name/ });
  expect(input).toBeRequired();
  expect(input).toHaveAttribute("aria-invalid", "true");
  expect(input).toHaveAccessibleDescription("Letters and underscores A name is required.");
  expect(screen.getByText("*")).toHaveAttribute("aria-hidden", "true");
});

test("Field leaves a control's own state alone when it has no hint, error or required mark", () => {
  render(<Field label="Layer 2"><select name="l2" required aria-describedby="elsewhere"><option>a</option></select></Field>);
  const select = screen.getByRole("combobox", { name: "Layer 2" });
  expect(select).toBeRequired();
  expect(select).not.toHaveAttribute("aria-invalid");
  expect(select).toHaveAttribute("aria-describedby", "elsewhere");
});

test("FormActions groups the form's buttons", () => {
  const { container } = render(<FormActions><Button type="submit">Save</Button></FormActions>);
  expect(container.firstChild).toHaveClass("op-form-actions");
});

test("PageHeader puts the way back above the one h1, and Field takes an extra class", () => {
  const { container } = render(
    <>
      <PageHeader title="Synthetic chat" back={{ label: "Back to Live chats", href: "/sessions?status=active" }} />
      <Field label="Body" className="op-field--wide"><textarea name="body" /></Field>
    </>,
  );
  const back = screen.getByRole("link", { name: "Back to Live chats" });
  expect(back).toHaveAttribute("href", "/sessions?status=active");
  expect(back.compareDocumentPosition(screen.getByRole("heading", { level: 1 })))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(container.querySelector(".op-field")).toHaveClass("op-field--wide");
});

test("Field puts a checkbox before its label and shows extra content under the hint", () => {
  const { container } = render(
    <Field label="Enable judge" hint="Adds one model call." check after={<p>More</p>}>
      <input type="checkbox" name="judge_enabled" value="1" />
    </Field>,
  );
  const box = screen.getByRole("checkbox", { name: "Enable judge" });
  expect(box).toHaveAccessibleDescription("Adds one model call.");
  expect(container.querySelector(".op-field")).toHaveClass("op-field--check");
  expect(box.compareDocumentPosition(screen.getByText("Enable judge"))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  expect(screen.getByText("Adds one model call.").compareDocumentPosition(screen.getByText("More")))
    .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
});

test("Section names itself with its h2 and shows the count and actions beside it", () => {
  render(
    <Section id="chat-list" title="Recent chats" description="Every chat." count="5 chats"
      actions={<Button href="/sessions">Open</Button>}>
      <p>Content</p>
    </Section>,
  );
  const section = screen.getByRole("region", { name: "Recent chats" });
  expect(section).toContainElement(screen.getByRole("heading", { level: 2, name: "Recent chats" }));
  expect(section).toHaveTextContent("5 chats");
  expect(screen.getByRole("link", { name: "Open" })).toHaveAttribute("href", "/sessions");
});

test("LevelBadge shows a level as a badge and a missing one as words", () => {
  const { container, rerender } = render(<LevelBadge level={{ value: "HIGH", label: "high" }} />);
  expect(container.querySelector(".op-badge")).toHaveClass("op-badge--high");
  rerender(<LevelBadge level={null} />);
  expect(container).toHaveTextContent(/^Not recorded$/);
  rerender(<LevelBadge level={null} missing="Not run" />);
  expect(container).toHaveTextContent(/^Not run$/);
});

test("Button renders a link for an href, and every variant and size as a class", () => {
  render(
    <>
      <Button href="/sessions" variant="primary" size="compact">Open chats</Button>
      <Button size="dense">Cancel</Button>
      <Button><span>Show</span> all</Button>
    </>,
  );
  const link = screen.getByRole("link", { name: "Open chats" });
  expect(link).toHaveAttribute("href", "/sessions");
  expect(link).toHaveClass("op-button", "op-button--primary", "op-button--compact");
  expect(screen.getByRole("button", { name: "Cancel" })).toHaveClass("op-button", "op-button--dense");
  expect(screen.getByRole("button", { name: "Show all" })).toHaveAttribute("class", "op-button");
});

test("Card can be labelled by its own title or by a heading inside it", () => {
  render(
    <>
      <Card title="Quick start" labelledBy="quick-start" className="op-start-intro"><p>Steps</p></Card>
      <Card as="article" labelledBy="example-one"><h3 id="example-one">Example one</h3></Card>
    </>,
  );
  expect(screen.getByRole("region", { name: "Quick start" })).toHaveClass("op-card", "op-start-intro");
  expect(screen.getByRole("article", { name: "Example one" })).toHaveClass("op-card");
});

test("Disclosure can start open, shows meta text, and opens when the address targets it", () => {
  const { container } = render(
    <>
      <Disclosure title="Open" open meta="3 items">Shown</Disclosure>
      <Disclosure title="Linked" id="test-detail">Detail</Disclosure>
      <Disclosure title="Bare" framed={false} className="op-filter-more">Plain</Disclosure>
    </>,
  );
  const [open, linked, bare] = container.querySelectorAll("details");
  expect(open).toHaveAttribute("open");
  expect(open.querySelector("summary")).toHaveTextContent("Open3 items");
  expect(linked).not.toHaveAttribute("open");
  expect(bare).toHaveClass("op-filter-more");
  expect(bare).not.toHaveClass("op-disclosure");
  act(() => {
    window.location.hash = "#test-detail";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(linked).toHaveAttribute("open");
});

test("Disclosure opens on first render when the page loads with its hash", () => {
  window.location.hash = "#setup";
  const { container } = render(<Disclosure title="Setup" id="setup">Policy sets</Disclosure>);
  expect(container.querySelector("details")).toHaveAttribute("open");
});

test("Disclosure opens when the page loads with the hash of something inside it", () => {
  window.location.hash = "#turn-2";
  const { container } = render(
    <Disclosure title="Test detail" id="test-detail"><p id="turn-2">Turn 2</p></Disclosure>,
  );
  expect(container.querySelector("details")).toHaveAttribute("open");
});

test("fetchJson asks for JSON and refuses an HTML answer or an error status", async () => {
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response('{"ok":true}', { headers: { "content-type": "application/json" } }))
    .mockResolvedValueOnce(new Response("<html>sign in</html>", { headers: { "content-type": "text/html" } }))
    .mockResolvedValueOnce(new Response('{"error":"gone"}', { status: 404, headers: { "content-type": "application/json" } }));
  vi.stubGlobal("fetch", fetch);
  await expect(fetchJson("/check")).resolves.toEqual({ ok: true });
  expect(fetch).toHaveBeenCalledWith("/check", { headers: { Accept: "application/json" } });
  await expect(fetchJson("/check")).rejects.toMatchObject({ status: 200, json: false });
  const missing = await fetchJson("/check").catch((error) => error);
  expect(missing).toBeInstanceOf(FetchJsonError);
  expect(missing).toMatchObject({ status: 404, json: true });
});

test("Screen renders the screen the envelope names", () => {
  render(<Screen page={{ screen: "list", view: listRunsFixture, csrf: "t" }} />);
  expect(screen.getByRole("heading", { level: 1, name: "Results" })).toBeVisible();
});

test("an unknown screen or a missing envelope shows an error notice, not a blank page", () => {
  const { rerender } = render(<Screen page={{ screen: "future", view: {}, csrf: "t" } as unknown as PageEnvelope} />);
  expect(screen.getByRole("alert")).toHaveTextContent("This page could not be shown");
  rerender(<Screen page={null} />);
  expect(screen.getByRole("alert")).toHaveTextContent("This page could not be shown");
});

test("a screen that throws while rendering is replaced by the error notice", () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  function Broken(): never {
    throw new Error("broken view");
  }
  render(<ScreenBoundary><Broken /></ScreenBoundary>);
  expect(screen.getByRole("alert")).toHaveTextContent("This page could not be shown");
  expect(screen.queryByText("broken view")).toBeNull();
});
