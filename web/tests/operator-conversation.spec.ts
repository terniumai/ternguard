import { expect, type Page, test } from "@playwright/test";
import { runMarkupFixture } from "../src/contract.fixtures";

// One server and one chat that ends once: the tests share state and run in order.
test.describe.configure({ mode: "serial" });

const root = "#operator-root";

async function seeded(page: Page): Promise<{ run: string; markup: string; chat: string }> {
  const reply = await page.request.get("/__e2e__/seed");
  await expect(reply).toBeOK();
  return reply.json();
}

test("a run page renders the committed bundle as text; no page asks for the legacy stylesheet", async ({ page }) => {
  const { markup } = await seeded(page);
  const first = await page.goto(`/runs/${markup}`);
  expect(first?.status()).toBe(200);
  await expect(page.locator('link[rel="stylesheet"][href*="app.css"]')).toHaveCount(0);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "markup_text" })).toBeVisible();
  const exchange = runMarkupFixture.exchanges[0];
  await expect(page.locator(`${root} article .op-message-text`))
    .toHaveText([exchange.user!, exchange.assistant!], { useInnerText: true });
  await expect(page.locator(`${root} :is(b, script)`)).toHaveCount(0);

  const hits = await page.request.get("/__e2e__/stylesheet-hits");
  await expect(hits).toBeOK();
  expect(await hits.json()).toEqual({ hits: 0 });
});

test("the shell and its inline script work, and the menu has the five core entries", async ({ page }) => {
  const { run } = await seeded(page);
  await page.goto("/");
  const header = page.locator("header.op-shell-header");
  await expect(header.getByRole("img", { name: "ternguard" })).toBeVisible();
  await expect(header.getByRole("link", { name: "Get started" })).toHaveAttribute("aria-current", "page");
  await expect(page.locator("nav.quick-nav a")).toHaveText(["Get started", "Results", "Live chats", "Integrate", "Configuration"]);
  await expect(page.locator("footer.op-footer").getByRole("img", { name: "Ternium" })).toBeVisible();
  await expect(page.locator("h1")).toHaveCount(1);

  await page.setViewportSize({ width: 375, height: 812 });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);

  await page.goto(`/runs/${run}`);
  await expect(page.locator("header.op-shell-header").getByRole("link", { name: "Results" }))
    .toHaveAttribute("aria-current", "page");
  await expect(page.locator("h1")).toHaveCount(1);
});

test("Results and Live chats render, and filters and paging use plain navigation", async ({ page }) => {
  await seeded(page);
  await page.goto("/runs");
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Results" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Results" })).toBeVisible();
  await page.getByRole("combobox", { name: "Conversation" }).fill("markup_text");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page).toHaveURL(/\/runs\?transcript_id=markup_text/);
  await expect(page.getByRole("link", { name: "markup_text", exact: true })).toBeVisible();

  await page.goto("/runs");
  await page.getByRole("link", { name: "Next" }).click();
  await expect(page).toHaveURL(/\/runs\?page=2/);
  await expect(page.getByText(/Page 2 of 2/)).toBeVisible();

  await page.goto("/sessions");
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Live chats" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Live chats" })).toBeVisible();
  await page.getByRole("combobox", { name: "Status" }).selectOption("active");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page).toHaveURL(/\/sessions\?status=active/);
  await expect(page.getByText("Status: Active")).toBeVisible();
});

test("the React screens request no legacy stylesheet", async ({ page }) => {
  const legacy: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/static/app.css") legacy.push(request.url());
  });
  const before = await (await page.request.get("/__e2e__/stylesheet-hits")).json();
  const { run, chat } = await seeded(page);
  for (const path of ["/", "/runs", "/sessions", "/integrate", "/configuration", `/runs/${run}`, `/sessions/${chat}`]) {
    await page.goto(path);
    await expect(page.locator(`${root} h1`), path).toHaveCount(1);
    await expect(page.locator('link[rel="stylesheet"][href*="app.css"]'), path).toHaveCount(0);
  }
  expect(legacy).toEqual([]);
  expect(await (await page.request.get("/__e2e__/stylesheet-hits")).json()).toEqual(before);
});

test("rows per page is a GET form with a visible label that keeps the filters", async ({ page }) => {
  await seeded(page);
  await page.goto("/runs?matches=na");
  const select = page.getByRole("combobox", { name: "Rows per page" });
  await expect(page.locator("label", { hasText: "Rows per page" })).toBeVisible();
  await select.selectOption("25");
  await expect(page).toHaveURL(/\/runs\?matches=na$/);
  await page.getByRole("button", { name: "Show" }).click();
  await expect(page).toHaveURL(/\/runs\?matches=na&limit=25$/);
  await expect(page.getByRole("combobox", { name: "Rows per page" })).toHaveValue("25");
});

test("the lists keep the design width, whole badges and matching headers in the real shell", async ({ page }) => {
  await seeded(page);
  for (const path of ["/runs", "/sessions"]) {
    for (const width of [768, 1280, 1600]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(path);
      const facts = await page.locator(root).evaluate((mount) => {
        const shown = (nodes: NodeListOf<HTMLElement>) =>
          [...nodes].filter((node) => getComputedStyle(node).display !== "none").length;
        const heights = (selector: string) =>
          [...mount.querySelectorAll<HTMLElement>(selector)].map((node) => node.getBoundingClientRect().height);
        const frame = mount.querySelector<HTMLElement>(".op-data-table-frame")!;
        return {
          width: mount.getBoundingClientRect().width,
          headers: shown(mount.querySelectorAll("thead th")),
          cells: shown(mount.querySelectorAll("tbody tr:first-child td")),
          badges: Math.max(...heights("td .op-badge")),
          controls: Math.max(...heights(".op-field select, .op-field input")),
          sideways: frame.scrollWidth - frame.clientWidth,
        };
      });
      const where = `${path} at ${width}`;
      expect(facts.width, where).toBeLessThanOrEqual(1080);
      expect(facts.headers, where).toBe(facts.cells);
      expect(facts.badges, where).toBeLessThan(30);
      expect(facts.controls, where).toBeLessThanOrEqual(48);
      expect(facts.sideways, where).toBeLessThanOrEqual(0);
      await expect(page.getByRole("button", { name: "Apply filters" }), where).toBeVisible();
    }
  }
});

test("an empty Live chats list shows a later chat without reloading", async ({ page }) => {
  await seeded(page);
  let navigations = 0;
  page.on("request", (request) => {
    if (request.isNavigationRequest() && new URL(request.url()).pathname === "/sessions") navigations += 1;
  });
  await page.goto("/sessions?status=error");
  await expect(page.getByText("No chats match these filters")).toBeVisible();
  await expect(await page.request.get("/__e2e__/chat?step=create-error")).toBeOK();
  await expect(page.getByRole("link", { name: "Chat chat-after" })).toBeVisible({ timeout: 15_000 });
  expect(navigations).toBe(1);
  await expect(page.getByText(/Last updated (just now|\d+ seconds? ago)/)).toBeVisible();
});

test("a recorded run: the conversation view above, Test detail beneath, no sideways scroll on a phone", async ({ page }) => {
  const { run } = await seeded(page);
  await page.goto(`/runs/${run}`);
  await expect(page.locator(root).getByText(
    "Recorded conversation. Decisions are what ternguard recommended; nothing was sent to anyone.",
  )).toBeVisible();
  await expect(page.locator(`${root} .op-conversation-facts`)).toContainText("Risk detected");
  await expect(page.getByRole("article")).toHaveCount(5);
  await expect(page.getByRole("link", { name: "Back to Results" })).toHaveAttribute("href", "/runs");

  // The strip leads to the exchange card; the diagnostics keep their own turn anchors.
  await page.getByRole("link", { name: /^Exchange 3:/ }).click();
  await expect(page).toHaveURL(/#exchange-3$/);
  await expect(page.getByRole("article", { name: "Exchange 3", exact: true })).toBeInViewport();

  const detail = page.locator("details#test-detail");
  await expect(detail).not.toHaveAttribute("open");
  await expect(detail.locator("> summary")).toHaveText("Test detail");
  await detail.locator("> summary").click();
  await expect(detail).toHaveAttribute("open");
  await expect(detail.getByRole("heading", { name: "Turn diagnostics" })).toBeVisible();
  await expect(detail.locator("#turn-3")).toBeVisible();
  await expect(detail.getByRole("heading", { name: /^Assertion results/ })).toBeVisible();
  await expect(detail.getByRole("heading", { name: "Stored payload" })).toBeVisible();
  expect(await page.locator(`${root} ~ * #turn-3, ${root} #turn-3`).count()).toBe(1);

  // The stored payload is not in the page; opening it reads it once.
  const payloads: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname.endsWith("/payload.json")) payloads.push(request.url());
  });
  expect(await page.locator("#operator-page-data").textContent()).not.toContain("turn_results");
  await detail.getByText("Show JSON").click();
  await expect(detail.locator(".op-payload")).toContainText('"turn_results"');
  expect(payloads).toHaveLength(1);

  // Links from other pages land on a turn (opened), an assertion row and an exchange; each is a fresh load.
  await page.goto(`/runs/${run}?return=%2Fruns#turn-2`);
  await expect(page.locator("details#turn-2")).toHaveAttribute("open");
  await expect(page.locator("details#turn-2")).toBeInViewport();
  await page.goto(`/runs/${run}?return=%2Fruns#assertion-7`);
  await expect(page.locator("tr#assertion-7")).toBeInViewport();
  await page.goto(`/runs/${run}?return=%2Fsessions#exchange-4`);
  await expect(page.getByRole("article", { name: "Exchange 4", exact: true })).toBeInViewport();

  for (const width of [375, 768, 1280]) {
    await page.setViewportSize({ width, height: 800 });
    await page.locator("details").evaluateAll((all) => all.forEach((item) => { (item as HTMLDetailsElement).open = true; }));
    expect(await page.evaluate(() => document.documentElement.scrollWidth), String(width)).toBeLessThanOrEqual(width);
  }
});

test("a live chat is followed to its end without a manual reload", async ({ page }) => {
  test.setTimeout(60_000);
  const { chat } = await seeded(page);
  const path = `/sessions/${chat}`;
  const refreshes: (string | undefined)[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === path && request.resourceType() === "fetch") {
      refreshes.push(request.method() + " " + (request.headers()["accept"] ?? ""));
    }
  });

  await page.goto("/sessions");
  await page.goto(path);
  await expect(page.locator(root).getByText("Live chat. Shows what the chat app delivered after acting on ternguard's decisions.")).toBeVisible();
  await expect(page.locator(`${root} .op-conversation-facts`)).toContainText("Chat: Active");
  await expect(page.getByText("Waiting for the next message")).toBeVisible();
  await expect(page.getByRole("heading", { name: "Session review" }).locator("..")).toContainText("Not yet");

  // Back after a refresh shows the page, not the JSON the refresh fetched from the same URL.
  await page.waitForResponse((response) => {
    return new URL(response.url()).pathname === path && (response.headers()["content-type"] ?? "").includes("json");
  });
  await page.goto("/runs");
  await page.goBack();
  await expect(page.locator(`${root} h1`)).toBeVisible();
  await expect(page.locator("header.op-shell-header")).toBeVisible();
  await expect(page.getByText("Waiting for the next message")).toBeVisible();

  await expect(await page.request.get("/__e2e__/chat?step=completing")).toBeOK();
  await expect(page.getByText("Chat ending: waiting for the session review")).toBeVisible({ timeout: 15_000 });
  await expect(page.locator(root).getByRole("status").first()).toContainText("Conversation updated");

  let loads = 0;
  page.on("load", () => { loads += 1; });
  await expect(await page.request.get("/__e2e__/chat?step=completed")).toBeOK();
  await expect(page.locator(`${root} .op-conversation-facts`)).toContainText("Chat: Completed", { timeout: 15_000 });
  await expect(page.getByText(/waiting for/i)).toHaveCount(0);
  await expect(page.getByRole("heading", { name: "Session review" }).locator("..")).toContainText("Risk level: high");

  // Every refresh was a GET that asked for JSON, and an ended chat is not refreshed again.
  expect(refreshes.length).toBeGreaterThan(1);
  expect(new Set(refreshes)).toEqual(new Set(["GET application/json"]));
  const before = refreshes.length;
  await page.waitForTimeout(5_000);
  expect(refreshes.length).toBe(before);
  expect(loads).toBe(0);

  expect(loads).toBe(0);
});

test("Get started: an example form passes CSRF, then returns with the missing-key error", async ({ page }) => {
  const checked = page.waitForResponse((response) => new URL(response.url()).search === "?check=chat");
  await page.goto("/");
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Get started" })).toBeVisible();
  await expect(page.locator(`${root} article`)).toHaveCount(4);
  expect((await checked).headers()["content-type"]).toContain("application/json");
  const chat = page.locator(root).getByRole("heading", { name: "Try the chat demo" }).locator("..");
  await expect(chat).toContainText("Now: Not reachable.");
  await expect(chat).toContainText("Last reported:");

  // The server has no provider key: the run passes CSRF, then stops at setup.
  const card = page.getByRole("article", { name: "An ordinary conversation" });
  const posted = page.waitForResponse((response) => response.request().method() === "POST");
  await card.getByRole("button", { name: "Run this example" }).click();
  // With script the page posts for JSON and follows the target it answers.
  const reply = await posted;
  expect(reply.status()).toBe(200);
  expect(reply.request().headers()["accept"]).toContain("application/json");
  await page.waitForURL("**/?run_error=setup&example=ordinary");
  const alert = page.locator(root).getByRole("alert");
  await expect(alert).toContainText("The example did not start: An ordinary conversation");
  await expect(alert).toContainText("nothing was sent to a provider");
  const setup = page.locator(root).getByRole("heading", { name: "Setup" }).locator("..");
  await expect(setup).toContainText("Setup needs attention");
  await expect(setup.locator(".op-setup-state").filter({ hasText: "Missing" })).toHaveCount(2);
  await expect(setup.getByRole("link", { name: "Open Configuration" }))
    .toHaveAttribute("href", "/configuration#provider-health");
});

test("Get started does not scroll sideways at 375 px", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto("/?run_error=failed&example=risky-contact");
  await expect(page.locator(`${root} article`)).toHaveCount(4);
  await expect(page.getByRole("heading", { name: "Recent conversations" })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(375);
  await expect(page.locator("header.op-shell-header").getByRole("link", { name: "Get started" }))
    .toHaveAttribute("aria-current", "page");
  const destinations = page.getByRole("navigation", { name: "Conversation destinations" });
  await expect(destinations.getByRole("link", { name: "View all results" })).toHaveAttribute("href", "/runs");
  await expect(destinations.getByRole("link", { name: "View all live chats" })).toHaveAttribute("href", "/sessions");
  // The packaged font is served and applied, with no request outside the application.
  const loaded = await page.evaluate(async () => {
    await document.fonts.ready;
    return [...document.fonts].some((face) => face.family.includes("Raleway") && face.status === "loaded");
  });
  expect(loaded).toBe(true);
});

test("Integrate: a plain load probes nothing; Check connection reaches the API and announces the result", async ({ page }) => {
  const checks: string[] = [];
  page.on("request", (request) => {
    if (new URL(request.url()).search.includes("check=1")) checks.push(request.url());
  });
  await page.goto("/");
  await page.locator(root).getByRole("link", { name: "Explore integration" }).click();
  await page.waitForURL("**/integrate");
  await expect(page.getByRole("heading", { level: 1 })).toHaveCount(1);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Integrate" })).toBeVisible();
  await expect(page.locator("header.op-shell-header").getByRole("link", { name: "Integrate" }))
    .toHaveAttribute("aria-current", "page");
  const content = page.locator(root);
  await expect(content.getByRole("heading", { name: "Quick start" })).toBeVisible();
  await expect(content.locator("pre")).toHaveText(["make moderation-api", "make moderation-check"]);
  await expect(content.locator("details[open]")).toHaveCount(0);
  await expect(content.getByRole("button", { name: "Check connection" })).toBeHidden();
  await content.getByText("Connection troubleshooting", { exact: true }).click();
  const connection = content.locator("details").filter({ hasText: "Connection troubleshooting" });
  await expect(connection).toContainText("Not checked yet");
  await expect(connection).toContainText("Configured");
  expect(checks).toEqual([]);

  const answered = page.waitForResponse((response) => new URL(response.url()).search === "?check=1");
  await connection.getByRole("button", { name: "Check connection" }).click();
  const reply = await answered;
  expect(reply.headers()["content-type"]).toContain("application/json");
  expect(reply.headers()["cache-control"]).toBe("no-store");
  await expect(connection).toContainText("Connected");
  await expect(page.locator(`${root} [aria-live="polite"]`)).toHaveText("Connection: Connected.");
  await expect(connection).toContainText("API version");
  await content.getByText("Policies", { exact: true }).click();
  await expect(content.getByText("The policy sets the running moderation API reports in its health answer.")).toBeVisible();
  expect(checks).toHaveLength(1);
  expect(await page.content()).not.toContain("synthetic-e2e-client-key");
});

test("Integrate does not scroll sideways at 375, 768 or 1280 px", async ({ page }) => {
  for (const width of [375, 768, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/integrate");
    await expect(page.locator(root).getByRole("heading", { name: "Quick start" })).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth), String(width)).toBeLessThanOrEqual(width);
  }
});

test("Configuration does not scroll sideways at 375, 768 or 1280 px", async ({ page }) => {
  for (const width of [375, 768, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto("/configuration");
    await expect(page.locator(`${root} h1`)).toBeVisible();
    await page.locator(`${root} details`).evaluateAll((all) => all.forEach((item) => { (item as HTMLDetailsElement).open = true; }));
    expect(await page.evaluate(() => document.documentElement.scrollWidth), String(width)).toBeLessThanOrEqual(width);
  }
});

test("Configuration saves with CSRF, keeps the input when refused and shows the saved values", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  const response = await page.goto("/configuration");
  expect(response?.status()).toBe(200);
  expect(response?.headers()["cache-control"]).toBe("no-store");
  await expect(page.locator("h1")).toHaveCount(1);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Configuration" })).toBeVisible();
  const provider = page.getByRole("combobox", { name: "Provider" });
  const model = page.getByRole("combobox", { name: /^Model/ });
  const window = page.getByRole("spinbutton", { name: /L2 window/ });
  const judge = page.getByRole("checkbox", { name: "Enable judge" });
  const before = { provider: await provider.inputValue(), model: await model.inputValue(),
    window: await window.inputValue(), judge: await judge.isChecked() };

  // Switching provider offers its own models and clears the old choice.
  await provider.selectOption("openai");
  await expect(model).toHaveValue("");
  await model.selectOption("gpt-4.1");
  await judge.check();
  // The browser refuses 0 itself; the server must refuse it too and mount the page again.
  await page.locator("form[action='/configuration/save']").evaluate((form) => { (form as HTMLFormElement).noValidate = true; });
  await window.fill("0");
  const refused = page.waitForResponse((reply) => reply.request().method() === "POST");
  await page.getByRole("button", { name: "Save configuration" }).click();
  expect((await refused).status()).toBe(400);
  await expect(page.locator(root).getByRole("alert")).toContainText("Not saved");
  await expect(window).toHaveAccessibleDescription(/Enter 1 or more\./);
  await expect(provider).toHaveValue("openai");
  await expect(model).toHaveValue("gpt-4.1");
  await expect(judge).toBeChecked();

  await window.fill("8");
  await page.getByRole("button", { name: "Save configuration" }).click();
  await expect(page).toHaveURL(/\/configuration\?saved=1$/);
  await expect(page.getByText("Configuration saved.")).toBeVisible();
  await expect(model).toHaveValue("gpt-4.1");
  await expect(window).toHaveValue("8");
  await expect(judge).toBeChecked();

  // Leave the settings as the other tests found them.
  await provider.selectOption(before.provider);
  await model.selectOption(before.model);
  await window.fill(before.window);
  await judge.setChecked(before.judge);
  await page.getByRole("button", { name: "Save configuration" }).click();
  await expect(page).toHaveURL(/\/configuration\?saved=1$/);
  await expect(model).toHaveValue(before.model);
  expect(errors).toEqual([]);
});

test("Configuration links provider health and keeps its check form", async ({ page }) => {
  await page.goto("/configuration#provider-health");
  await expect(page.getByRole("heading", { level: 2, name: "Provider health" })).toHaveAttribute("id", "provider-health");
  const form = page.locator("form[action='/configuration/provider-health']");
  await expect(form.locator("input[name='_csrf']")).toHaveCount(1);
  await expect(form.getByRole("button", { name: "Run health check" })).toBeVisible();
  await expect(page.getByRole("table", { name: "Provider health" }).getByRole("row")).toHaveCount(7);
});

test("error and not-found answers are message pages that keep their status", async ({ page }) => {
  const missing = await page.goto("/no-such-page");
  expect(missing?.status()).toBe(404);
  await expect(page.locator("h1")).toHaveCount(1);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Not Found" })).toBeVisible();
  await expect(page.getByText("Page not found.")).toBeVisible();
  await expect(page.locator(root).getByRole("alert")).toHaveCount(0);
  await expect(page.locator('link[rel="stylesheet"][href*="app.css"]')).toHaveCount(0);

  const run = await page.goto("/runs/no-such-run?return=%2Fruns%3Fmatches%3Dno");
  expect(run?.status()).toBe(200);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Conversation not found" })).toBeVisible();
  await expect(page.locator(`${root} code`)).toHaveText("no-such-run");
  await expect(page.locator(root).getByRole("link", { name: "Back to Results" }))
    .toHaveAttribute("href", "/runs?matches=no");
});

test("a refused post with CSRF returns the message page with its status", async ({ page }) => {
  await page.goto("/sessions");
  const answer = page.waitForResponse((response) => new URL(response.url()).pathname === "/sessions/review");
  await page.evaluate(() => {
    const { csrf } = JSON.parse(document.getElementById("operator-page-data")!.textContent!);
    const form = document.createElement("form");
    form.method = "post";
    form.action = "/sessions/review";
    for (const [name, value] of [["_csrf", csrf], ["session_id", "no-such-session"]]) {
      const input = document.createElement("input");
      Object.assign(input, { type: "hidden", name, value });
      form.append(input);
    }
    document.body.append(form);
    form.submit();
  });
  expect((await answer).status()).toBe(400);
  await expect(page.locator(root).getByRole("heading", { level: 1, name: "Session Review Failed" })).toBeVisible();
  await expect(page.locator(root).getByRole("alert")).toContainText("Request failed");
  await expect(page.locator(root).getByRole("alert")).toContainText("Session not found.");
});

test("message pages do not scroll sideways at 375, 768 or 1280 px", async ({ page }) => {
  for (const width of [375, 768, 1280]) {
    await page.setViewportSize({ width, height: 900 });
    for (const path of ["/no-such-page", "/runs/no-such-run", "/sessions/no-such-chat"]) {
      await page.goto(path);
      await expect(page.locator(`${root} h1`), path).toBeVisible();
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${path} ${width}`)
        .toBeLessThanOrEqual(width);
    }
  }
});

