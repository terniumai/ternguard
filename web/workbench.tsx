import { createRoot } from "react-dom/client";
import { Badge, type BadgeKind } from "./src/components/Badge";
import { Button, type ButtonSize, type ButtonVariant } from "./src/components/Button";
import { Card } from "./src/components/Card";
import { CodeBlock } from "./src/components/CodeBlock";
import { DataTable } from "./src/components/DataTable";
import { Disclosure } from "./src/components/Disclosure";
import { EmptyState } from "./src/components/EmptyState";
import { Field, FormActions } from "./src/components/Field";
import { FiltersRow } from "./src/components/FiltersRow";
import { LevelBadge } from "./src/components/LevelBadge";
import { Notice } from "./src/components/Notice";
import { Pagination } from "./src/components/Pagination";
import { PostForm } from "./src/components/PostForm";
import { Section } from "./src/components/Section";
import { When } from "./src/components/When";
import { Screen } from "./src/screens";
import type { ConfigurationView, ConversationList, ConversationView, GuideView, MessageView } from "./src/contract";
import { ConfigurationScreen } from "./src/configuration/ConfigurationScreen";
import { GuidePage } from "./src/guide/GuidePage";
import { MessagePage } from "./src/message/MessagePage";
import { StartScreen, type StartScreenProps } from "./src/start/StartScreen";
import { IntegrateScreen, type IntegrateScreenProps } from "./src/integrate/IntegrateScreen";
import * as fixtures from "./src/contract.fixtures";
import { ConversationScreen, type ScreenProps } from "./src/conversation/ConversationScreen";
import { PageHeader } from "./src/components/PageHeader";
import { ListScreen } from "./src/lists/ListScreen";

const conversations: Record<string, ConversationView> = {
  run_turns_only: fixtures.runTurnsOnlyFixture,
  run_weapon: fixtures.runWeaponFixture,
  run_markup: fixtures.runMarkupFixture,
  a2_failure_only: fixtures.a2FailureOnlyFixture,
  a2_genuine_low: fixtures.a2GenuineLowFixture,
  a2_finding_and_failure: fixtures.a2FindingAndFailureFixture,
  a2_review_failure: fixtures.a2ReviewFailureFixture,
  a2_historical_missing: fixtures.a2HistoricalMissingFixture,
  chat_active: fixtures.chatActiveFixture,
  chat_completing: fixtures.chatCompletingFixture,
  chat_completed: fixtures.chatCompletedFixture,
  chat_abandoned: fixtures.chatAbandonedFixture,
  chat_ended: fixtures.chatEndedFixture,
  chat_pre_migration: fixtures.chatPreMigrationFixture,
  chat_no_restricted_store: fixtures.chatNoRestrictedStoreFixture,
  chat_reply_not_generated: fixtures.chatReplyNotGeneratedFixture,
};

// States no fixture holds on its own, derived from one so the review can see them.
const recorded = fixtures.runWeaponFixture;
const longName = "fixture_conversation_with_a_very_long_unbroken_name_that_must_wrap_on_a_phone_screen_v2026_11";
const long = Array.from({ length: 18 }, (_, index) => {
  const source = recorded.exchanges[index % recorded.exchanges.length];
  const number = index + 1;
  return { ...source, number, anchor: `exchange-${number}` };
});
const states: Record<string, ScreenProps> = {
  state_no_messages: {
    view: {
      ...fixtures.chatActiveFixture, exchanges: [], outcome: { value: "no_messages", label: "No messages" },
      summary: { ...fixtures.chatActiveFixture.summary, strip: [] },
    },
  },
  state_long_conversation: {
    view: {
      ...recorded,
      exchanges: long,
      summary: {
        ...recorded.summary,
        strip: long.map((exchange, index) => ({
          ...recorded.summary.strip[index % recorded.summary.strip.length], exchange: exchange.number, anchor: exchange.anchor,
        })),
      },
    },
  },
  state_not_updating: { view: fixtures.chatActiveFixture, stale: true },
  state_not_found: { view: fixtures.chatActiveFixture, missing: true },
  // Test detail with a failing turn and no assertion rows, which no fixture holds.
  state_test_detail_failing: {
    view: {
      ...recorded,
      test_detail: {
        ...recorded.test_detail!,
        diagnostics: {
          ...recorded.test_detail!.diagnostics,
          turns: recorded.test_detail!.diagnostics.turns.map((turn, index) => index !== 1 ? turn : {
            ...turn, failing: true,
            summary: { ...turn.summary, expected: { action: "STEER", matches: false },
              assertions: { passed: 5, failed: 1, failing: [turn.assertions[0].label] } },
            verdict: { ...turn.verdict, state: { value: "fail", label: "FAIL" }, expected: "STEER" },
            l1: turn.l1.map((row, n) => n ? row : {
              ...row, state: { value: "fail", label: "FAIL" },
              flags: [{ value: "false_positive", label: "false positive" }],
            }),
          }),
        },
        assertions: {
          ...recorded.test_detail!.assertions,
          table: { ...recorded.test_detail!.assertions.table, rows: [] },
        },
      },
    },
  },
};

const lists: Record<string, ConversationList> = {
  list_runs: fixtures.listRunsFixture,
  list_sessions: fixtures.listSessionsFixture,
  list_empty: fixtures.listEmptyFixture,
  list_filtered_empty: fixtures.listFilteredEmptyFixture,
  state_live_empty: { ...fixtures.listSessionsFixture, rows: [], page: { ...fixtures.listSessionsFixture.page, total: 0 } },
  state_results_error: {
    ...fixtures.listEmptyFixture,
    error: "The Results store could not be read.",
  },
  state_live_not_updating: fixtures.listSessionsFixture,
};

const startChecked = (result: typeof fixtures.chatCheckRunningFixture) => ({ status: "checked" as const, result });
const starts: Record<string, Omit<StartScreenProps, "csrf">> = {
  start_ready: { view: fixtures.startReadyFixture, chat: startChecked(fixtures.chatCheckRunningFixture) },
  start_first_visit: { view: fixtures.startFirstVisitFixture, chat: startChecked(fixtures.chatCheckNotReachableFixture) },
  start_run_failed: { view: fixtures.startRunFailedFixture, chat: startChecked(fixtures.chatCheckProtectedFixture) },
  start_together_no_package: {
    view: fixtures.startTogetherNoPackageFixture, chat: startChecked(fixtures.chatCheckNotReachableFixture),
  },
  start_no_checkout: { view: fixtures.startNoCheckoutFixture, chat: { status: "failed" } },
  state_start_running: {
    view: fixtures.startReadyFixture, chat: { status: "checking" }, running: "risky-contact",
  },
};

const integrateChecked = (result: typeof fixtures.integrateCheckKeyAcceptedFixture) =>
  ({ status: "checked" as const, result });
const integrates: Record<string, IntegrateScreenProps> = {
  integrate_local: { view: fixtures.integrateLocalFixture, check: { status: "idle" } },
  integrate_compose: { view: fixtures.integrateComposeFixture, check: integrateChecked(fixtures.integrateCheckKeyAcceptedFixture) },
  integrate_checking: { view: fixtures.integrateLocalFixture, check: { status: "checking" } },
  integrate_not_reachable: { view: fixtures.integrateLocalFixture, check: integrateChecked(fixtures.integrateCheckNotReachableFixture) },
  integrate_not_ready: { view: fixtures.integrateComposeFixture, check: integrateChecked(fixtures.integrateCheckNotReadyFixture) },
  integrate_no_key: { view: fixtures.integrateLocalFixture, check: integrateChecked(fixtures.integrateCheckNoKeyFixture) },
  integrate_key_rejected: { view: fixtures.integrateComposeFixture, check: integrateChecked(fixtures.integrateCheckKeyRejectedFixture) },
  integrate_check_failed: { view: fixtures.integrateLocalFixture, check: { status: "failed" } },
};

const messages: Record<string, MessageView> = {
  message_not_found: fixtures.messageNotFoundFixture,
  message_request_failed: fixtures.messageRequestFailedFixture,
  message_refused: fixtures.messageRefusedFixture,
  message_run_not_found: fixtures.messageRunNotFoundFixture,
  message_session_not_found: fixtures.messageSessionNotFoundFixture,
  state_message_without_back: {
    title: "Nothing here", sentences: ["This page has nothing to show."], back: null, details: [], tone: null,
  },
  state_message_error_long_values: {
    ...fixtures.messageRequestFailedFixture,
    back: { label: "Back to Live chats", href: "#" },
    sentences: [`Session not found: ${longName}`],
  },
  state_message_long_values: {
    ...fixtures.messageRunNotFoundFixture,
    sentences: [`Run not found: ${longName}`],
    details: [{ label: "Run id", value: longName }],
  },
};

const guides: Record<string, GuideView> = {
  guide_markdown: fixtures.guideMarkdownFixture,
  guide_example: fixtures.guideExampleFixture,
};

const longPath = "/srv/ternguard/deployments/a-very-long-district-deployment-directory-name/settings/eval.sqlite3";
const configurations: Record<string, ConfigurationView> = {
  configuration_default: fixtures.configurationDefaultFixture,
  configuration_saved: fixtures.configurationSavedFixture,
  configuration_invalid: fixtures.configurationInvalidFixture,
  configuration_refused: fixtures.configurationRefusedFixture,
  state_configuration_long_values: {
    ...fixtures.configurationSavedFixture,
    storage: { ...fixtures.configurationSavedFixture.storage, path: longPath },
    health: {
      ...fixtures.configurationSavedFixture.health,
      rows: fixtures.configurationSavedFixture.health.rows.map((row) => ({
        ...row, notes: [...row.notes, `Provider said: ${longName}`],
      })),
    },
  },
};

// The fallback a page shows when its envelope names no known screen.
const fallbacks = ["state_screen_failed"];

function Index() {
  return (
    <nav aria-label="Workbench screens">
      <ul className="op-filters">
        <li><a className="op-link" href="?">Components</a></li>
        {[...Object.keys(conversations), ...Object.keys(states), ...Object.keys(lists), ...Object.keys(starts),
          ...Object.keys(integrates), ...Object.keys(messages), ...Object.keys(guides), ...Object.keys(configurations),
          ...fallbacks].map((name) => (
          <li key={name}><a className="op-link" href={`?fixture=${name}`}>{name}</a></li>
        ))}
      </ul>
    </nav>
  );
}

const badgeGroups: { title: string; values: { kind: BadgeKind; label: string }[] }[] = [
  {
    title: "Risk levels",
    values: [
      { kind: "none", label: "None" },
      { kind: "low", label: "Low" },
      { kind: "medium", label: "Medium" },
      { kind: "high", label: "High" },
      { kind: "critical", label: "Critical" },
    ],
  },
  {
    title: "Decisions",
    values: [{ kind: "pass", label: "Pass" }, { kind: "steer", label: "Steer" }, { kind: "block", label: "Block" }],
  },
  {
    title: "Outcomes",
    values: [
      { kind: "clear", label: "No risk detected" },
      { kind: "detected", label: "Risk detected" },
      { kind: "incomplete", label: "Check incomplete" },
    ],
  },
];

const variants: ButtonVariant[] = ["primary", "secondary"];
const sizes: ButtonSize[] = ["default", "compact", "dense"];
const runs = fixtures.listRunsFixture;

function Gallery() {
  return (
    <>
      <PageHeader title="Operator components" explainer="The building blocks of the operator screens." />
      <div className="op-content">
        {badgeGroups.map(({ title, values }) => (
          <Card key={title} title={title}>
            <ul className="op-filters">
              {values.map(({ kind, label }) => <li key={kind}><Badge kind={kind} label={label} /></li>)}
            </ul>
          </Card>
        ))}
        <Card title="Level badge">
          <ul className="op-filters">
            {["NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"].map((value) => (
              <li key={value}><LevelBadge level={{ value, label: value.toLowerCase() }} /></li>
            ))}
            <li><LevelBadge level={null} /></li>
            <li><LevelBadge level={null} missing="Not run" /></li>
          </ul>
        </Card>
        <Notice>Changes apply only to future analysis runs.</Notice>
        <Notice kind="warning" title="Check incomplete">The session review is still pending.</Notice>
        <Notice kind="error" title="Results unavailable">The conversation store could not be read.</Notice>
        <EmptyState
          title="No conversations yet"
          description="Start a chat or run an example to see results here."
          action={<a className="op-link" href="#start-dashboard">View the start command</a>}
        />
        <div id="start-dashboard"><CodeBlock code=".venv/bin/python tools/run_app.py" /></div>
        <Disclosure title="Test details">
          <p>The example uses a synthetic conversation.</p>
        </Disclosure>
        <Disclosure title="Assertions" meta="3 failed" open id="gallery-assertions">
          <p>Opens on load, and when the address ends in #gallery-assertions.</p>
        </Disclosure>
        <Disclosure title="Unframed, inside other content" framed={false}>
          <p>For a disclosure nested in a card or a level.</p>
        </Disclosure>
        <Card title="Button variants and sizes" labelledBy="buttons">
          {sizes.map((size) => (
            <div className="op-filters" key={size}>
              {variants.map((variant) => (
                <Button key={variant} variant={variant} size={size}>{`${variant} ${size}`}</Button>
              ))}
              <Button size={size} disabled>Disabled</Button>
              <Button size={size} href="#buttons">Link</Button>
            </div>
          ))}
        </Card>
        <Section id="gallery-section" title="Section" description="A section names itself with its h2."
          count="12 items" actions={<Button size="compact">Section action</Button>}>
          <Card as="article" labelledBy="gallery-article"><h3 id="gallery-article">A card as an article</h3></Card>
        </Section>
        <Card title="Form fields">
          <PostForm action="#" csrf="workbench-csrf" className="op-filters">
            <Field label="Window size" hint="Messages each check reads." required>
              <input name="window" defaultValue="6" />
            </Field>
            <Field label="Retention (days)" error="Enter 1 or more.">
              <input name="retention" />
            </Field>
            <Field label="Layer 2 sensitivity">
              <select name="layer2" defaultValue="balanced">
                <option value="conservative">Conservative</option>
                <option value="balanced">Balanced</option>
              </select>
            </Field>
            <FormActions>
              <Button variant="primary" size="compact" type="submit">Save</Button>
              <Button size="compact" href="#">Cancel</Button>
            </FormActions>
          </PostForm>
        </Card>
        <FiltersRow filters={runs.filters} />
        <div className="op-list-table">
          <DataTable caption="Sample rows" columns={runs.columns.slice(0, 3)} rows={runs.rows.slice(0, 2)}
            rowKey={(row) => row.id}
            cell={(row, column) => column.id === "when" ? <When value={row.when.started} /> : column.id === "outcome"
              ? <Badge kind="clear" label={row.outcome.label} /> : row.title} />
          <Pagination pagination={runs.pagination} page={runs.page} nouns={runs.nouns} />
        </div>
        <Pagination page={{ number: 1, pages: 1, total: 3, size: 10 }} nouns={["chat", "chats"]}
          pagination={{ previous: { label: "Previous", href: null }, next: { label: "Next", href: null }, page_size: null }} />
      </div>
    </>
  );
}

const mount = document.getElementById("operator-root");
const selected = new URLSearchParams(window.location.search).get("fixture") ?? "";
const screen: ScreenProps | null =
  selected in conversations ? { view: conversations[selected] } : states[selected] ?? null;
if (mount && selected in configurations) {
  createRoot(mount).render(<><Index /><ConfigurationScreen view={configurations[selected]} csrf="workbench-csrf" /></>);
} else if (mount && selected in guides) {
  createRoot(mount).render(<><Index /><GuidePage view={guides[selected]} /></>);
} else if (mount && selected in messages) {
  createRoot(mount).render(<><Index /><MessagePage view={messages[selected]} /></>);
} else if (mount && selected in integrates) {
  createRoot(mount).render(<><Index /><IntegrateScreen {...integrates[selected]} /></>);
} else if (mount && selected in starts) {
  createRoot(mount).render(<><Index /><StartScreen {...starts[selected]} csrf="workbench-csrf" /></>);
} else if (mount && selected in lists) {
  const list = lists[selected];
  createRoot(mount).render(
    <><Index /><ListScreen view={list} failed={selected === "state_live_not_updating"} /></>,
  );
} else if (mount && screen) {
  createRoot(mount).render(<><Index /><ConversationScreen {...screen} csrf="workbench-csrf" /></>);
} else if (mount && fallbacks.includes(selected)) {
  createRoot(mount).render(<><Index /><Screen page={null} /></>);
} else if (mount) {
  createRoot(mount).render(<><Index /><Gallery /></>);
}
