// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { AppShell } from "../src/AppShell";
import type { ShellView } from "../src/contract";

afterEach(cleanup);

const picture = (alt: string) => ({
  sources: [{ media: "(prefers-color-scheme: dark)", src: `/static/${alt}-dark.svg`, width: 10, height: 10 }],
  img: { src: `/static/${alt}-light.svg`, alt, width: 10, height: 10 },
});

const shell: ShellView = {
  home: "/",
  logo: picture("ternguard"),
  menu: [{ href: "/", label: "Get started", current: false }, { href: "/runs", label: "Results", current: true }],
  footer: { href: "https://example.invalid", logo: picture("Ternium"), version: "ternguard 1.0",
    guides: [{ label: "Run guide", href: "/guides/docs/run-guide.md" },
      { label: "API reference", href: "/guides/docs/api-contract.md" }] },
};

test("skip link, a focusable main landmark, the menu with its current page, and the footer", () => {
  render(<AppShell shell={shell}><h1>Results</h1></AppShell>);
  expect(screen.getByRole("link", { name: "Skip to content" })).toHaveAttribute("href", "#main-content");
  const main = screen.getByRole("main");
  expect(main).toHaveAttribute("id", "main-content");
  expect(main).toHaveAttribute("tabindex", "-1");
  expect(within(main).getByRole("heading", { level: 1 })).toHaveTextContent("Results");
  const menu = screen.getByRole("navigation", { name: "Application sections" });
  expect(within(menu).getByRole("link", { name: "Results" })).toHaveAttribute("aria-current", "page");
  expect(within(menu).getByRole("link", { name: "Get started" })).not.toHaveAttribute("aria-current");
  expect(screen.getByRole("link", { name: "ternguard" })).toHaveAttribute("href", "/");
  const footer = screen.getByRole("contentinfo");
  expect(within(footer).getByText("ternguard 1.0")).toBeVisible();
  const guides = within(footer).getByRole("navigation", { name: "Guides" });
  expect(within(guides).getByRole("link", { name: "Run guide" })).toHaveAttribute("href", "/guides/docs/run-guide.md");
  expect(within(guides).getByRole("link", { name: "API reference" })).toHaveAttribute("href", "/guides/docs/api-contract.md");
  expect(screen.getAllByRole("img").map((image) => image.getAttribute("alt"))).toEqual(["ternguard", "Ternium"]);
});

test("without shell data the screen renders alone", () => {
  render(<AppShell shell={null}><p>Screen</p></AppShell>);
  expect(screen.queryByRole("main")).not.toBeInTheDocument();
  expect(screen.getByText("Screen")).toBeVisible();
});
