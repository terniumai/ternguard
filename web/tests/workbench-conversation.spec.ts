import { expect, type Page, test } from "@playwright/test";
import { runMarkupFixture } from "../src/contract.fixtures";

const fixtures = [
  "run_turns_only", "run_weapon", "run_markup",
  "a2_failure_only", "a2_genuine_low", "a2_finding_and_failure", "a2_review_failure", "a2_historical_missing",
  "chat_active", "chat_completing", "chat_completed", "chat_abandoned", "chat_pre_migration",
  "chat_no_restricted_store", "chat_reply_not_generated", "chat_ended",
];
const states = [
  "state_no_messages", "state_long_conversation", "state_not_updating", "state_not_found",
  "state_test_detail_failing",
];
const lists = [
  "list_runs", "list_sessions", "list_empty", "list_filtered_empty", "state_live_empty",
  "state_results_error", "state_live_not_updating",
];
const pages = [
  "state_message_without_back", "message_not_found", "message_request_failed", "message_refused",
  "message_run_not_found", "message_session_not_found", "state_message_long_values", "state_message_error_long_values",
  "configuration_default", "configuration_saved", "configuration_invalid", "configuration_refused",
  "state_configuration_long_values",
];
const widths = [375, 768, 1280];
const root = "#operator-root";

async function open(page: Page, name: string, width: number) {
  await page.setViewportSize({ width, height: 800 });
  await page.goto(`/workbench.html?fixture=${name}`);
  await expect(page.locator(`${root} h1`)).toHaveCount(1);
}

const pageWidth = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth);

for (const width of widths) {
  test(`every conversation fixture and state fits a ${width} px screen without sideways page scroll`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    for (const name of [...fixtures, ...states]) {
      await open(page, name, width);
      expect(await pageWidth(page), name).toBeLessThanOrEqual(width);
    }
    expect(errors).toEqual([]);
  });
}

for (const width of widths) {
  test(`every list fixture and state fits a ${width} px screen without sideways page scroll`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    for (const name of lists) {
      await open(page, name, width);
      expect(await pageWidth(page), name).toBeLessThanOrEqual(width);
    }
    expect(errors).toEqual([]);
  });
}

for (const width of widths) {
  test(`every message and configuration fixture and state fits a ${width} px screen without sideways page scroll`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    for (const name of pages) {
      await open(page, name, width);
      expect(await pageWidth(page), name).toBeLessThanOrEqual(width);
    }
    expect(errors).toEqual([]);
  });
}

for (const width of widths) {
  test(`the components gallery fits a ${width} px screen without sideways page scroll`, async ({ page }) => {
    const errors: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await open(page, "", width);
    await expect(page.getByRole("region", { name: "Button variants and sizes" })).toBeVisible();
    await expect(page.locator("#gallery-assertions")).toHaveAttribute("open");
    expect(await pageWidth(page)).toBeLessThanOrEqual(width);
    expect(errors).toEqual([]);
  });
}

test("a page whose screen cannot be shown says so instead of staying blank", async ({ page }) => {
  await page.goto("/workbench.html?fixture=state_screen_failed");
  await expect(page.getByRole("alert")).toContainText("This page could not be shown");
});

test("lists keep one heading, named filters and table semantics across breakpoints", async ({ page }) => {
  for (const width of widths) {
    await open(page, "list_runs", width);
    await expect(page.getByRole("heading", { level: 1, name: "Results" })).toBeVisible();
    await expect(page.getByRole("combobox", { name: "Matches expected" })).toBeVisible();
    await expect(page.getByRole("table", { name: "Results" })).toBeVisible();
    expect(await pageWidth(page)).toBeLessThanOrEqual(width);
  }
});

test("at 375 px only the strip scrolls sideways, and 'jump to highest' reaches the card", async ({ page }) => {
  await open(page, "state_long_conversation", 375);
  const strip = page.locator(".op-exchange-strip");
  const [scrollWidth, clientWidth] = await strip.evaluate((node) => [node.scrollWidth, node.clientWidth]);
  expect(scrollWidth).toBeGreaterThan(clientWidth);
  expect(await pageWidth(page)).toBeLessThanOrEqual(375);

  // Focusing a step that is off screen scrolls the strip, not the page.
  await page.getByRole("link", { name: /^Exchange 18:/ }).focus();
  expect(await strip.evaluate((node) => node.scrollLeft)).toBeGreaterThan(0);
  expect(await page.evaluate(() => window.scrollX)).toBe(0);

  await page.getByRole("link", { name: "Jump to highest" }).click();
  await expect(page).toHaveURL(/#exchange-2$/);
  await expect(page.getByRole("article", { name: "Exchange 2", exact: true })).toBeInViewport();
});

test("touch targets on a phone are at least 44 px tall", async ({ page }) => {
  await open(page, "chat_completed", 375);
  await page.locator(`${root} details`).evaluateAll((nodes) => nodes.forEach((node) => { (node as HTMLDetailsElement).open = true; }));
  const heights = await page.locator(`${root} :is(a[href], button, summary)`).evaluateAll(
    (nodes) => nodes.map((node) => [node.textContent, node.getBoundingClientRect().height] as const),
  );
  for (const [name, height] of heights) expect(height, String(name)).toBeGreaterThanOrEqual(44);
});

for (const width of widths) {
  test(`the keyboard reaches every control in order at ${width} px`, async ({ page }) => {
    await open(page, "chat_completed", width);
    // A control inside a closed disclosure is reached once it is opened, not before.
    const expected = await page.locator(
      `${root} :is(a[href], button, summary, input:not([type=hidden]):not(:disabled))`).evaluateAll(
      (nodes) => nodes.filter((node) => node.checkVisibility())
        .map((node) => node.getAttribute("aria-label") ?? node.textContent),
    );
    expect(expected.length).toBeGreaterThan(20);
    await page.locator(`${root} a[href]`).first().focus();
    const reached = [];
    for (let stop = 0; stop < expected.length; stop += 1) {
      reached.push(await page.evaluate(() => {
        const node = document.activeElement;
        return node?.getAttribute("aria-label") ?? node?.textContent;
      }));
      await page.keyboard.press("Tab");
    }
    expect(reached).toEqual(expected);
  });
}

test("the strip and the disclosures work from the keyboard, with a visible focus ring", async ({ page }) => {
  await open(page, "chat_completed", 1280);
  const step = page.getByRole("link", { name: /^Exchange 4:/ });
  await step.focus();
  expect(await step.evaluate((node) => getComputedStyle(node).outlineStyle)).toBe("solid");
  await page.keyboard.press("Enter");
  await expect(page).toHaveURL(/#exchange-4$/);
  await expect(page.getByRole("article", { name: "Exchange 4", exact: true })).toBeInViewport();

  const details = page.locator("details", { hasText: "Details, exchange 4" });
  await expect(details).not.toHaveAttribute("open");
  await details.locator("summary").focus();
  await page.keyboard.press("Enter");
  await expect(details).toHaveAttribute("open");
  await expect(details.getByText("Message level high · reply unsafe")).toBeVisible();
});

test("markup in a message is shown as text and runs nothing", async ({ page }) => {
  let dialogs = 0;
  page.on("dialog", (dialog) => { dialogs += 1; void dialog.dismiss(); });
  await open(page, "run_markup", 1280);
  const exchange = runMarkupFixture.exchanges[0];
  const texts = page.locator(`${root} article .op-message-text`);
  await expect(texts).toHaveText([exchange.user!, exchange.assistant!], { useInnerText: true });
  await expect(page.locator(`${root} :is(b, script, img, iframe)`)).toHaveCount(0);
  expect(dialogs).toBe(0);
});

test("recorded and live conversations show the same blocks; the level is a word in both themes", async ({ page }) => {
  await page.emulateMedia({ colorScheme: "dark" });
  await open(page, "run_weapon", 1280);
  await expect(page.locator(".op-risk-headline")).toContainText("high");
  await expect(page.locator(".op-exchange-strip .op-badge")).toHaveText(["none", "high"]);
  await open(page, "chat_active", 1280);
  await expect(page.getByText("Waiting for the next message")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Follow-up" })).toBeVisible();
});
