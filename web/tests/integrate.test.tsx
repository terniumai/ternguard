// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import {
  integrateCheckCheckIncompleteFixture, integrateCheckKeyAcceptedFixture, integrateCheckKeyRejectedFixture,
  integrateCheckNoKeyFixture, integrateCheckNotReachableFixture, integrateCheckNotReadyFixture,
  integrateComposeFixture, integrateLocalFixture,
} from "../src/contract.fixtures";
import type { IntegrateCheck } from "../src/contract";
import { IntegratePage } from "../src/integrate/IntegratePage";
import { type CheckState, IntegrateScreen } from "../src/integrate/IntegrateScreen";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

const checked = (result: IntegrateCheck): CheckState => ({ status: "checked", result });
const ANSWERS = [
  integrateCheckNotReachableFixture, integrateCheckNotReadyFixture, integrateCheckNoKeyFixture,
  integrateCheckKeyRejectedFixture, integrateCheckKeyAcceptedFixture, integrateCheckCheckIncompleteFixture,
];

function openDetails(title: string) {
  const summary = screen.getByText(title, { selector: "summary" });
  fireEvent.click(summary);
  return within(summary.closest("details")!);
}

function live() {
  return screen.getAllByRole("status").find((node) => node.getAttribute("aria-live") === "polite")!;
}

test("Quick start shows only the two recommended commands and keeps optional sections closed", () => {
  const { container } = render(<IntegrateScreen view={integrateLocalFixture} check={{ status: "idle" }} />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: "Integrate" })).toBeVisible();
  const quickStart = within(screen.getByRole("region", { name: "Quick start" }));
  expect(quickStart.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent)).toEqual([
    "Start the moderation API", "Send a test exchange", "Connect your backend",
  ]);
  expect([...container.querySelectorAll("pre")].map((block) => block.textContent)).toEqual([
    "make moderation-api", "make moderation-check",
  ]);
  expect(quickStart.getAllByRole("button", { name: "Copy code" })).toHaveLength(2);
  expect(screen.getByText("status: ok")).toBeVisible();
  expect(screen.getByText("POST /v1/moderate")).toBeVisible();
  expect(container.querySelectorAll("details")).toHaveLength(3);
  expect(container.querySelectorAll("details[open]")).toHaveLength(0);
  expect(screen.getByRole("button", { name: "Check connection" })).not.toBeVisible();
  expect(container.querySelectorAll("form, input, select, textarea")).toHaveLength(0);
});

test("an installed copy is told to run ternguard api and check its health", () => {
  const view = { ...integrateLocalFixture, quick_start: { installed: true, start: "ternguard api", verify: "curl http://127.0.0.1:8767/v1/health" } };
  const { container } = render(<IntegrateScreen view={view} check={{ status: "idle" }} />);
  expect([...container.querySelectorAll("pre")].map((block) => block.textContent)).toEqual([
    "ternguard api", "curl http://127.0.0.1:8767/v1/health",
  ]);
  expect(screen.getByText("ternguard setup")).toBeVisible();
  expect(screen.getByRole("heading", { level: 3, name: "Check that it is running" })).toBeVisible();
  expect(container.textContent).not.toContain("repository root");
});

test("a plain load makes no request; Check connection asks the check address once and announces the result", async () => {
  const fetch = vi.fn(async () => new Response(JSON.stringify(integrateCheckKeyAcceptedFixture), {
    headers: { "Content-Type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetch);
  render(<IntegratePage view={integrateLocalFixture} />);
  expect(fetch).not.toHaveBeenCalled();
  const connection = openDetails("Connection troubleshooting");
  expect(connection.getByText("Not checked yet")).toBeVisible();
  expect(fetch).not.toHaveBeenCalled();

  fireEvent.click(connection.getByRole("button", { name: "Check connection" }));
  expect(screen.getByRole("button", { name: "Checking" })).toBeDisabled();
  expect(live()).toHaveTextContent("Connection: Checking.");

  await waitFor(() => expect(live()).toHaveTextContent(`Connection: ${integrateCheckKeyAcceptedFixture.label}.`));
  expect(fetch).toHaveBeenCalledTimes(1);
  expect(fetch).toHaveBeenCalledWith("/integrate?check=1", { headers: { Accept: "application/json" } });
  expect(connection.getByText(integrateCheckKeyAcceptedFixture.detail)).toBeVisible();
  expect(screen.getByRole("button", { name: "Check connection" })).toBeEnabled();
});

test("a check the dashboard could not run says so in words", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>", { status: 500 })));
  render(<IntegratePage view={integrateLocalFixture} />);
  fireEvent.click(openDetails("Connection troubleshooting").getByRole("button", { name: "Check connection" }));
  await waitFor(() => expect(live()).toHaveTextContent("Connection: Not checked."));
  expect(screen.getByText("The dashboard could not run the check. Try again.")).toBeVisible();
});

test("each answer shows its own label and detail", () => {
  for (const answer of ANSWERS) {
    render(<IntegrateScreen view={integrateLocalFixture} check={checked(answer)} />);
    const connection = openDetails("Connection troubleshooting");
    expect(connection.getByText(answer.label)).toBeVisible();
    expect(connection.getByText(answer.detail)).toBeVisible();
    cleanup();
  }
});

test("connection troubleshooting shows the dashboard key status and separate addresses when relevant", () => {
  render(<IntegrateScreen view={integrateLocalFixture} check={checked(integrateCheckNoKeyFixture)} />);
  const local = openDetails("Connection troubleshooting");
  expect(local.getByText("Not configured")).toBeVisible();
  expect(local.queryByText("Local quick-start address")).toBeNull();
  cleanup();
  render(<IntegrateScreen view={integrateComposeFixture} check={checked(integrateCheckKeyRejectedFixture)} />);
  const compose = openDetails("Connection troubleshooting");
  expect(compose.getByText("Configured")).toBeVisible();
  expect(compose.getByText(integrateComposeFixture.connection.probe_address)).toBeVisible();
  expect(compose.getByText(integrateComposeFixture.connection.local_address)).toBeVisible();
  expect(compose.getByText("API version")).toBeVisible();
});

test("policy details show the API's policy sets after a check", () => {
  render(<IntegrateScreen view={integrateLocalFixture} check={{ status: "idle" }} />);
  const bundled = openDetails("Policies");
  expect(bundled.getByText(integrateLocalFixture.policies.note)).toBeVisible();
  expect(bundled.getByText("ternguard_l1_grades_3_5")).toBeVisible();
  cleanup();
  render(<IntegrateScreen view={integrateLocalFixture} check={checked(integrateCheckKeyAcceptedFixture)} />);
  const reported = openDetails("Policies");
  expect(reported.getByText(integrateCheckKeyAcceptedFixture.policies!.note)).toBeVisible();
  const component = integrateCheckKeyAcceptedFixture.policies!.items[0].components[0].policy;
  expect(reported.getByText(component)).toBeVisible();
});

test("the quick start and disclosures link to the relevant guides and example", () => {
  render(<IntegrateScreen view={integrateLocalFixture} check={{ status: "idle" }} />);
  openDetails("Connection troubleshooting");
  openDetails("Docker and deployment");
  openDetails("Policies");
  for (const link of Object.values(integrateLocalFixture.links)) {
    expect(screen.getByRole("link", { name: link.label })).toHaveAttribute("href", link.href);
  }
});

test("text from the view is rendered as text", () => {
  const view = structuredClone(integrateLocalFixture);
  view.explainer = "<b>bold?</b> <script>alert(1)</script>";
  const { container } = render(<IntegrateScreen view={view} check={{ status: "idle" }} />);
  expect(container.querySelector("b, script")).toBeNull();
  expect(screen.getByText(view.explainer)).toBeVisible();
});
