// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import {
  messageNotFoundFixture, messageRefusedFixture, messageRequestFailedFixture, messageRunNotFoundFixture,
  messageSessionNotFoundFixture,
} from "../src/contract.fixtures";
import { MessagePage } from "../src/message/MessagePage";
import { Screen } from "../src/screens";

afterEach(cleanup);

const messages = [
  messageNotFoundFixture, messageRequestFailedFixture, messageRefusedFixture, messageRunNotFoundFixture,
  messageSessionNotFoundFixture,
];

test("every message has one heading, its sentences and a way back, Get started when nothing else is known", () => {
  for (const view of messages) {
    render(<MessagePage view={view} />);
    expect(screen.getAllByRole("heading")).toHaveLength(1);
    expect(screen.getByRole("heading", { level: 1, name: view.title })).toBeVisible();
    for (const sentence of view.sentences) expect(screen.getByText(sentence)).toBeVisible();
    const back = view.back ?? { label: "Back to Get started", href: "/" };
    expect(screen.getByRole("link", { name: back.label })).toHaveAttribute("href", back.href);
    cleanup();
  }
});

test("a failed request reads 'Request failed' in an error notice under the heading; other messages have none", () => {
  for (const view of [messageRequestFailedFixture, messageRefusedFixture]) {
    render(<MessagePage view={view} />);
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Request failed");
    expect(alert).toHaveTextContent(view.sentences[0]);
    expect(screen.getByRole("heading", { level: 1, name: view.title }).compareDocumentPosition(alert))
      .toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    cleanup();
  }
  for (const view of [messageNotFoundFixture, messageRunNotFoundFixture, messageSessionNotFoundFixture]) {
    render(<MessagePage view={view} />);
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByText("Request failed")).toBeNull();
    cleanup();
  }
});

test("an unknown run shows the id it was asked for as code", () => {
  render(<MessagePage view={messageRunNotFoundFixture} />);
  const id = screen.getByText("no-such-run");
  expect(id.tagName).toBe("CODE");
  expect(screen.getByText("Run id")).toBeVisible();
  expect(screen.getByRole("link", { name: "Back to Results" })).toHaveAttribute("href", "/runs?status=FAIL");
});

test("stored text in a message stays text", () => {
  const markup = "<b>bold?</b> </script><script>alert(1)</script>";
  render(<MessagePage view={{ ...messageRequestFailedFixture, sentences: [markup], details: [{ label: "Id", value: markup }] }} />);
  expect(screen.getAllByText(markup)).toHaveLength(2);
  expect(document.querySelector("b, script")).toBeNull();
});

test("the message screen is in the registry", () => {
  render(<Screen page={{ screen: "message", view: messageNotFoundFixture, csrf: "token" }} />);
  expect(screen.getByRole("heading", { level: 1, name: "Not Found" })).toBeVisible();
});
