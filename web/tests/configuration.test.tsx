// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { ConfigurationScreen } from "../src/configuration/ConfigurationScreen";
import {
  configurationDefaultFixture, configurationInvalidFixture, configurationRefusedFixture, configurationSavedFixture,
} from "../src/contract.fixtures";
import { Screen } from "../src/screens";

afterEach(cleanup);

function posted(): [string, string][] {
  const form = document.querySelector<HTMLFormElement>("form[action='/configuration/save']");
  return [...new FormData(form!).entries()].map(([name, value]) => [name, String(value)]);
}

const model = () => screen.getByRole<HTMLSelectElement>("combobox", { name: /^Model/ });

test("a first visit posts the defaults in the legacy field order, unchecked boxes left out", () => {
  render(<ConfigurationScreen view={configurationDefaultFixture} csrf="token" />);
  expect(screen.getAllByRole("heading", { level: 1 })).toHaveLength(1);
  expect(screen.getByRole("heading", { level: 1, name: "Configuration" })).toBeVisible();
  expect(screen.getByText(configurationDefaultFixture.storage.path).tagName).toBe("CODE");
  expect(posted()).toEqual([
    ["_csrf", "token"], ["target_provider", "anthropic"], ["target_model", "claude-sonnet-5-5"],
    ["default_window_size", "10"], ["default_periodic_turns", "1"], ["restricted_retention_days", "30"],
    ["chat_idle_timeout_minutes", "15"],
    ["chat_retention_days", "30"], ["show_risk_indicator", "1"], ["regenerate_after_steer", "1"],
  ]);
  expect(screen.queryByText("Configuration saved.")).toBeNull();
  expect(screen.getByRole("spinbutton", { name: /L2 window/ })).toHaveAttribute("min", "1");
  expect(screen.getByRole("spinbutton", { name: /L2 window/ })).toBeRequired();
});

test("the model list follows the provider and clears a model the provider does not offer", () => {
  render(<ConfigurationScreen view={configurationDefaultFixture} csrf="token" />);
  const offered = () => [...model().options].filter((option) => !option.disabled).map((option) => option.value);
  expect(offered()).toEqual(["claude-sonnet-5-5", "claude-sonnet-5", "claude-opus-5", "claude-opus-4-8",
    "claude-opus-4-7"]);
  expect(within(model()).getByRole("group", { name: "Anthropic" })).toBeInTheDocument();
  fireEvent.change(screen.getByRole("combobox", { name: "Provider" }), { target: { value: "openai" } });
  expect(offered()).toEqual(["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-5", "gpt-5.1"]);
  expect(model()).toHaveValue("");
  expect(model()).toBeRequired();
  fireEvent.change(model(), { target: { value: "gpt-4.1" } });
  expect(posted()).toContainEqual(["target_model", "gpt-4.1"]);
  fireEvent.change(screen.getByRole("combobox", { name: "Provider" }), { target: { value: "anthropic" } });
  expect(model()).toHaveValue("claude-sonnet-5-5");
});

test("help text is text, with settings and paths as code, outside the label", () => {
  render(<ConfigurationScreen view={configurationDefaultFixture} csrf="token" />);
  const window = screen.getByRole("spinbutton", { name: /L2 window/ });
  expect(window).toHaveAccessibleName("L2 window (messages)(required)");
  expect(window).toHaveAccessibleDescription(/How many recent messages are analyzed together/);
  expect(screen.getByText("DEFAULT_WINDOW_SIZE").tagName).toBe("CODE");
  expect(screen.getAllByText("Why this matters")).toHaveLength(9);
  const layer3 = screen.getByRole("checkbox", { name: "Enable Layer 3 (L3)" });
  expect(layer3).not.toBeChecked();
  expect(layer3).toHaveAccessibleDescription("Runs the session review when a live chat or an example ends. Adds one model call each.");
  const judge = screen.getByRole("checkbox", { name: "Enable judge" });
  expect(judge).not.toBeChecked();
  expect(judge).toHaveAccessibleDescription("Scores each substituted reply. Adds one model call and latency.");
  expect(document.querySelectorAll("details[open]")).toHaveLength(0);
});

test("provider health and availability show status without any key", () => {
  render(<ConfigurationScreen view={configurationSavedFixture} csrf="token" />);
  expect(screen.getByText("Configuration saved.")).toBeVisible();
  expect(screen.getByText("Provider health checked.")).toBeVisible();
  const health = screen.getByRole("table", { name: "Provider health" });
  const openrouter = within(health).getAllByRole("row")[1];
  expect(openrouter).toHaveTextContent("Unavailable");
  expect(openrouter).toHaveTextContent("Billing · HTTP 402");
  expect(openrouter).toHaveTextContent("Provider said: Insufficient credits");
  expect(openrouter.querySelector("time")).not.toBeNull();
  expect(within(health).getAllByRole("row")[2]).toHaveTextContent("Never");
  const healthForm = document.querySelector("form[action='/configuration/provider-health']")!;
  expect([...new FormData(healthForm as HTMLFormElement).keys()]).toEqual(["_csrf"]);
  expect(within(healthForm as HTMLElement).getByRole("button", { name: "Run health check" })).toBeVisible();
  const availability = screen.getByRole("table", { name: "Provider availability" });
  expect(within(availability).getAllByRole("row")[2]).toHaveTextContent("App only");
  expect(screen.queryByText("Start chat server to report its status.")).toBeNull();
  expect(document.body.textContent).not.toContain("synthetic-not-a-key");
});

test("saved settings come back checked", () => {
  render(<ConfigurationScreen view={configurationSavedFixture} csrf="token" />);
  expect(screen.getByRole("combobox", { name: "Provider" })).toHaveValue("openai");
  expect(model()).toHaveValue("gpt-4.1");
  expect(screen.getByRole("checkbox", { name: "Enable judge" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "Regenerate reply after STEER" })).not.toBeChecked();
});

test("a refused save shows each field's error beside the operator's input", () => {
  render(<ConfigurationScreen view={configurationInvalidFixture} csrf="token" />);
  expect(screen.getByRole("alert")).toHaveTextContent("Correct the marked fields");
  const window = screen.getByRole("spinbutton", { name: /L2 window/ });
  expect(window).toHaveAttribute("aria-invalid", "true");
  expect(window).toHaveAccessibleDescription(/Enter 1 or more\./);
  expect(window).toHaveValue(0);
  expect(model()).toHaveAccessibleDescription("Choose a model offered by this provider.");
  expect(screen.getByRole("checkbox", { name: "Enable judge" })).toBeChecked();
  expect(screen.queryByText("Configuration saved.")).toBeNull();
});

test("a save refused as a whole says why at the top", () => {
  render(<ConfigurationScreen view={configurationRefusedFixture} csrf="token" />);
  expect(screen.getByRole("alert")).toHaveTextContent("Not saved");
  expect(screen.getByRole("alert")).toHaveTextContent("default_window_size must be at least 1");
  expect(document.querySelectorAll("[aria-invalid]")).toHaveLength(0);
});

test("the screen is in the registry", () => {
  render(<Screen page={{ screen: "configuration", view: configurationDefaultFixture, csrf: "token" }} />);
  expect(screen.getByRole("heading", { level: 1, name: "Configuration" })).toBeVisible();
});
