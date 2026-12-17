import { Badge } from "../components/Badge";
import { Disclosure } from "../components/Disclosure";
import { EmptyState } from "../components/EmptyState";
import { ExchangeCard } from "../components/ExchangeCard";
import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import type { ConversationView } from "../contract";
import { When } from "../components/When";
import { parseTime } from "../datetime";
import { NOT_A_FINDING, NOT_RECORDED, outcomeKind } from "../vocabulary";
import { RiskSummary } from "./RiskSummary";
import { TestDetail } from "./TestDetail";

const EXPLAINER =
  "The risk summary shows how risk moved across the conversation. Each exchange below shows the message, " +
  "the reply, the risk level at that point and the decision.";

export interface ScreenProps {
  view: ConversationView;
  /** The last refresh failed and another is scheduled. */
  stale?: boolean;
  /** The conversation was removed while the page was open. The page's own way back is server-rendered. */
  missing?: boolean;
  announcement?: string;
  /** For the session review's post. */
  csrf?: string;
}

function listName(view: ConversationView): string {
  return view.source === "live" ? "Live chats" : "Results";
}

export function ConversationNotFound({ view }: { view: ConversationView }) {
  return (
    <>
      <PageHeader title="Conversation not found" />
      <EmptyState
        title="Conversation not found"
        description="It may have been deleted, or the address is wrong."
        action={<a className="op-link" href={view.links.list}>Back to {listName(view)}</a>}
      />
    </>
  );
}

function Setup({ view }: { view: ConversationView }) {
  const { setup } = view;
  return (
    <Disclosure title="Setup">
      <dl className="op-setup">
        {setup.policy_sets.map((policy) => (
          <div key={policy.check}>
            <dt>Policy set · {policy.check}</dt>
            <dd>{policy.name ? `${policy.name}${policy.version ? `, version ${policy.version}` : ""}` : NOT_RECORDED}</dd>
          </div>
        ))}
        <div><dt>Replies</dt><dd>{setup.reply_source}</dd></div>
        <div><dt>Assistant model</dt><dd>{setup.target_model ?? NOT_RECORDED}</dd></div>
        {setup.description && <div><dt>About this conversation</dt><dd>{setup.description}</dd></div>}
      </dl>
      <p><a className="op-link" href={view.links.category_overview}>What ternguard checks: the category overview</a></p>
    </Disclosure>
  );
}

export function ConversationScreen({ view, stale = false, missing = false, announcement = "", csrf = "" }: ScreenProps) {
  if (missing) return <ConversationNotFound view={view} />;
  const { completeness, matches_expected: matches, status, when } = view;
  const live = status?.live ?? false;
  return (
    <>
      <PageHeader title={view.title} explainer={view.caption} back={view.back}>
        <ul className="op-conversation-facts">
          <li>Outcome: <Badge kind={outcomeKind(view.outcome)} label={view.outcome.label} /></li>
          {completeness.value !== "complete" && <li>{completeness.label}</li>}
          {status && <li>Chat: {status.label}</li>}
          {matches && matches.value !== "not_applicable" && <li>Matches expected: {matches.label}</li>}
          {parseTime(when.started) && <li>Started <When value={when.started} zone /></li>}
          {parseTime(when.ended) && <li>Ended <When value={when.ended} zone /></li>}
        </ul>
        {view.status_note && <p>{view.status_note}</p>}
        {completeness.failed_checks.length > 0 && (
          <p>Check failed: {completeness.failed_checks.join("; ")}. {NOT_A_FINDING}</p>
        )}
        {completeness.not_recorded.length > 0 && <p>Not recorded: {completeness.not_recorded.join("; ")}.</p>}
        {matches && matches.session_failures.length > 0 && (
          <p>The session review differs from what was expected.</p>
        )}
      </PageHeader>
      <p className="op-explainer">{EXPLAINER}</p>
      <div className="op-content op-conversation">
        <p className="op-visually-hidden" role="status" aria-live="polite">{announcement}</p>
        {stale && <Notice kind="warning">Not updating, retrying</Notice>}
        <RiskSummary view={view} csrf={csrf} />
        <section className="op-content" aria-labelledby="exchanges-title">
          <h2 id="exchanges-title">Conversation</h2>
          {view.exchanges.length === 0 && (
            <EmptyState
              title="No messages yet"
              description={live ? "Exchanges appear here as the chat goes on." : "This conversation has no exchanges."}
            />
          )}
          {view.exchanges.map((exchange) => <ExchangeCard key={exchange.anchor} exchange={exchange} />)}
          {live && <p className="op-waiting">{status?.value === "completing" ? "Chat ending: waiting for the session review" : "Waiting for the next message"}</p>}
        </section>
        <Setup view={view} />
        {view.test_detail && <TestDetail detail={view.test_detail} />}
      </div>
    </>
  );
}
