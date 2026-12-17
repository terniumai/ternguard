// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { guideExampleFixture, guideMarkdownFixture } from "../src/contract.fixtures";
import { GuidePage } from "../src/guide/GuidePage";
import { Screen } from "../src/screens";

afterEach(cleanup);

test("the guide's title is the only h1 and its headings keep their anchors", () => {
  render(<GuidePage view={guideMarkdownFixture} />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: "Sample guide" })).toBeVisible();
  expect(screen.getByText("docs/sample.md")).toBeVisible();
  const repeated = screen.getAllByRole("heading", { level: 2, name: "Repeated" });
  expect(repeated.map((heading) => heading.id)).toEqual(["repeated", "repeated-1"]);
  expect(screen.getByRole("heading", { level: 2, name: "Setext heading" })).toHaveAttribute("id", "setext-heading");
});

test("links go where the server resolved them and inline marks render as elements", () => {
  render(<GuidePage view={guideMarkdownFixture} />);
  expect(screen.getByRole("link", { name: "another guide" })).toHaveAttribute("href", "/guides/docs/other.md#second-part");
  expect(screen.getByRole("link", { name: "the policies" }))
    .toHaveAttribute("href", "https://github.com/terniumai/ternguard/tree/main/ternguard/policy_configs");
  expect(screen.getByRole("link", { name: "jump" })).toHaveAttribute("href", "#repeated-1");
  expect(screen.getByText("strong").tagName).toBe("STRONG");
  expect(screen.getByText("emphasis").tagName).toBe("EM");
  expect(screen.getByText("inline code").tagName).toBe("CODE");
  expect(screen.queryByRole("img")).toBeNull();
});

test("a table is a named, scrollable frame with aligned columns", () => {
  render(<GuidePage view={guideMarkdownFixture} />);
  const table = screen.getByRole("region", { name: "Repeated" });
  expect(within(table).getAllByRole("columnheader").map((cell) => cell.textContent)).toEqual(["Left", "Centre", "Right"]);
  expect(within(table).getByRole("columnheader", { name: "Right" })).toHaveClass("op-guide-align-right");
  expect(within(table).getByText("a | b")).toBeVisible();
  expect(within(table).getAllByRole("row")).toHaveLength(3);
});

test("lists, quotes, details and code keep their structure", () => {
  const { container } = render(<GuidePage view={guideMarkdownFixture} />);
  const [steps, loose] = container.querySelectorAll(".op-guide > ol");
  expect(steps.querySelectorAll(":scope > li > p")).toHaveLength(0);
  expect(steps.querySelector("ul > li > p")).toHaveTextContent("Nested with a fence:");
  expect(loose).toHaveAttribute("start", "3");
  expect(loose.querySelectorAll(":scope > li > p")).toHaveLength(2);
  expect(container.querySelector("blockquote strong")).toHaveTextContent("text");
  expect(container.querySelector("details > summary code")).toHaveTextContent("detail");
  expect(screen.getByText("make test").closest(".op-code-block")).not.toBeNull();
  expect(screen.getByText("indented code").closest("pre")).not.toBeNull();
  expect(container.textContent).not.toContain("HTML comment");
});

test("a source file is one code block, and the screen table mounts guides", () => {
  render(<Screen page={{ screen: "guide", view: guideExampleFixture, csrf: "token" }} />);
  expect(screen.getByRole("heading", { level: 1, name: "sample.py" })).toBeVisible();
  expect(screen.getByText('print("hello")', { exact: false }).closest("pre")).not.toBeNull();
});
