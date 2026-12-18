import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CodeBlock } from "../components/CodeBlock";
import { DataTable } from "../components/DataTable";
import { Disclosure } from "../components/Disclosure";
import { LevelBadge } from "../components/LevelBadge";
import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { PostForm } from "../components/PostForm";
import { Section } from "../components/Section";
import { When } from "../components/When";
import type { FormEvent } from "react";
import type { ChatCheck, ConversationRow, ExampleCard, ListColumn, SetupItem, StartView } from "../contract";
import { outcomeKind } from "../vocabulary";
import { arrivalBack } from "../navigation";

export type ChatState =
  | { status: "checking" }
  | { status: "checked"; result: ChatCheck }
  | { status: "failed" };

export type StartScreenProps = {
  view: StartView;
  csrf: string;
  chat: ChatState;
  onCheckChat?: () => void;
  /** The example whose run is in progress in this page. */
  running?: string | null;
  /** How far the running example has got, once the server reports it. */
  progress?: RunProgress | null;
  onRun?: (id: string, event: FormEvent<HTMLFormElement>) => void;
};

export type RunProgress = { exchange: number; exchanges: number; elapsed_s: number };

/** One line on where a running example has got to. */
export function progressText(card: ExampleCard, progress: RunProgress | null): string {
  if (!progress) return `Running, ${card.duration}. The result opens when it finishes.`;
  const elapsed = `${progress.elapsed_s} s so far`;
  if (progress.exchange >= progress.exchanges) {
    const next = card.session_review ? "reviewing the whole conversation" : "opening the result";
    return `All ${progress.exchanges} exchanges checked; ${next}. ${elapsed}.`;
  }
  return `Exchange ${progress.exchange} of ${progress.exchanges} checked. ${elapsed}, ${card.duration} in all.`;
}

const RECENT_COLUMNS: ListColumn[] = [
  { id: "outcome", label: "Outcome", priority: 0 },
  { id: "conversation", label: "Conversation", priority: 0 },
  { id: "when", label: "When", priority: 0 },
  { id: "highest", label: "Highest risk", priority: 1 },
];

function recentCell(row: ConversationRow, column: ListColumn) {
  switch (column.id) {
    case "outcome":
      return <Badge kind={outcomeKind(row.outcome)} label={row.outcome.label} />;
    case "conversation":
      return (
        <div className="op-cell-primary">
          <a className="op-list-primary-link" href={row.href}>{row.title}</a>
          <span className="op-cell-support">{row.source === "live" ? "Live chat" : "Recorded conversation"}</span>
        </div>
      );
    case "when":
      return <span className="op-cell-nowrap"><When value={row.when.started} /></span>;
    case "highest":
      return <LevelBadge level={row.highest} />;
    default:
      return null;
  }
}

function Example({ card, csrf, running, progress, onRun }: {
  card: ExampleCard; csrf: string; running: string | null; progress: RunProgress | null;
  onRun?: (id: string, event: FormEvent<HTMLFormElement>) => void;
}) {
  const heading = `example-${card.id}`;
  const busy = running === card.id;
  return (
    <Card as="article" className="op-example" labelledBy={heading}>
      <div className="op-example-head">
        {card.start_here && <Badge kind="neutral" label="Start here" />}
        <h3 id={heading}>{card.title}</h3>
        <p className="op-cell-support">{card.band} · {card.exchanges} exchanges</p>
      </div>
      {card.content_note && <p className="op-example-note">{card.content_note}</p>}
      <p>{card.about}</p>
      <p><strong>What to look for:</strong> {card.look_for}</p>
      <p className="op-muted">{card.estimate}</p>
      {card.form
        ? (
          // Without script the browser posts the form and waits for the result; with it the page shows progress.
          <PostForm action={card.form.action} csrf={csrf} fields={card.form.fields} className="op-example-form"
            onSubmit={(event) => onRun?.(card.id, event)}>
            <Button variant={card.start_here ? "primary" : "secondary"} type="submit" aria-describedby={heading}
              disabled={running !== null && !busy} aria-busy={busy || undefined}>
              {busy ? "Running" : "Run this example"}
            </Button>
            {busy && <p className="op-muted">{progressText(card, progress)}</p>}
          </PostForm>
        )
        : <p className="op-muted">{card.unavailable}</p>}
    </Card>
  );
}

function chatStatus(chat: ChatState): { label: string; detail: string } {
  if (chat.status === "checking") return { label: "Checking", detail: "Asking the chat app whether it is running." };
  if (chat.status === "failed") {
    return { label: "Not checked", detail: "The dashboard could not run the check. Try again." };
  }
  return { label: chat.result.label, detail: chat.result.detail };
}

function StatusMark({ present }: { present: boolean }) {
  return (
    <svg className="op-setup-mark" data-present={present} viewBox="0 0 20 20" aria-hidden="true">
      <circle cx="10" cy="10" r="8" />
      {present ? <path d="m6.5 10 2.2 2.2 4.8-4.8" /> : <path d="M10 6.5v4M10 13.5h.01" />}
    </svg>
  );
}

function NavIcon({ kind }: { kind: "results" | "chats" }) {
  return (
    <svg className="op-nav-icon" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {kind === "results"
        ? <><path d="M5 3.5h10v13H5zM8 7h4M8 10h4M8 13h3" /></>
        : <><path d="M3.5 5.5h9v6h-5l-2.5 2v-2H3.5zM12.5 8.5h4v6H15v2l-2.5-2h-3v-3" /></>}
    </svg>
  );
}

function setupDescription(id: string): string {
  return id === "message_check"
    ? "Checks each message for immediate safety concerns."
    : "Tracks concerns across the conversation and reviews the full session.";
}

function setupItemState(item: SetupItem): { complete: boolean; label: string } {
  if (item.state !== "present") return { complete: false, label: "Missing" };
  if (item.package && !item.package.installed) return { complete: false, label: "Needs package" };
  return { complete: true, label: "Key found" };
}

export function StartScreen({ view, csrf, chat, onCheckChat, running = null, progress = null, onRun }: StartScreenProps) {
  const { intro, setup, examples, error, recent } = view;
  const status = chatStatus(chat);
  const answered = chat.status === "checked" && chat.result.state !== "not_reachable";
  const busyCard = examples.cards.find((card) => card.id === running);
  return (
    <>
      <PageHeader title={view.title} explainer={view.explainer} back={arrivalBack()} />
      <div className="op-content op-start">
        <Card title="What ternguard is" labelledBy="start-what" className="op-start-intro">
          <p>{intro.sentences.join(" ")}</p>
          <p><a className="op-link" href={intro.category_overview.href}>{intro.category_overview.label}</a></p>
        </Card>

        <Card title="Setup" className="op-setup-card">
          <div className="op-setup-summary">
            <div>
              <strong>{setup.ready ? "Credentials found" : "Setup needs attention"}</strong>
              <p>{setup.ready
                ? "ternguard found the credentials required for examples. Provider connections have not been verified."
                : "Complete the items marked Missing before you run an example."}</p>
            </div>
            <Badge kind={setup.ready ? "clear" : "incomplete"} label={setup.ready ? "Configured" : "Action needed"} />
          </div>
          <ul className="op-setup-list">
            {setup.items.map((item) => {
              const state = setupItemState(item);
              return (
                <li key={item.id}>
                  <StatusMark present={state.complete} />
                  <div className="op-setup-item-copy">
                    <strong>{item.label}</strong>
                    <span className="op-cell-support">{setupDescription(item.id)}</span>
                  </div>
                  <span className="op-setup-state">{state.label}</span>
                </li>
              );
            })}
          </ul>
          {setup.missing.length > 0 && (
            <Notice kind="warning" title="Complete setup before running an example">
              Open Configuration to add credentials or check provider support. Install commands are under Technical details.
            </Notice>
          )}
          <div className="op-setup-actions">
            <Button href={setup.health_href} size="compact">
              {setup.ready ? "Verify provider connections" : "Open Configuration"}
            </Button>
            <Disclosure title="Technical details" framed={false} className="op-start-details">
              <ul className="op-setup-technical">
                {setup.items.map((item) => (
                  <li key={item.id}>
                    <strong>{item.label}</strong>
                    <span>{item.provider} · <code>{item.key}</code></span>
                    {item.package && (
                      <span>Package <code>{item.package.name}</code>: {item.package.installed ? "installed" : "not installed"}</span>
                    )}
                  </li>
                ))}
              </ul>
              {setup.items.flatMap((item) => item.package && !item.package.installed ? [item.package.install] : [])
                .map((command) => <CodeBlock key={command} code={command} />)}
              <p className="op-muted">{setup.note}</p>
            </Disclosure>
          </div>
        </Card>

        <Section id="start-examples" title="Run an example" className="op-start-section">
          <p className="op-muted">{examples.note}</p>
          {error && (
            <div className="op-start-error">
              <Notice kind="error" title={`${error.title}: ${error.example_title}`}>{error.message}</Notice>
              <p><a className="op-link" href={error.link.href}>{error.link.label}</a></p>
            </div>
          )}
          <div className="op-examples">
            {examples.cards.map((card) => (
              <Example key={card.id} card={card} csrf={csrf}
                running={running} progress={running === card.id ? progress : null} onRun={onRun} />
            ))}
          </div>
        </Section>

        <Section id="start-next" title="Next steps"
          description="Connect ternguard to your product, or use the demo chat to explore it first."
          className="op-start-section">
          <div className="op-next">
            <Card title="Connect your product" className="op-connect-card">
              <Badge kind="neutral" label="Recommended" />
              <p>{view.connect.text}</p>
              <p className="op-next-benefit">Follow the integration guide to launch the API, send a test exchange, and handle the result.</p>
              <div><Button variant="primary" size="compact" href={view.connect.link.href}>{view.connect.link.label}</Button></div>
            </Card>
            <Card title="Try the chat demo" className="op-chat-card">
              <p>
                {view.chat.text} {view.chat.launch.before}
                <a className="op-link" href={view.chat.launch.link.href} target="_blank" rel="noopener noreferrer">
                  {view.chat.launch.link.label}
                </a>
                {view.chat.launch.after}
              </p>
              <p className="op-muted">{view.chat.demo_note}</p>
              <p className="op-chat-status">
                <strong>Now:</strong> {status.label}. {status.detail}
              </p>
              <div className="op-chat-actions">
                <Button size="compact" onClick={onCheckChat} disabled={chat.status === "checking"}>
                  {chat.status === "checking" ? "Checking" : "Check again"}
                </Button>
                {answered && <Button size="compact" href={view.chat.address}>Open the chat app</Button>}
                <a className="op-link" href={view.chat.live_chats_href}>View live chats</a>
              </div>
              <Disclosure title="Provider details" framed={false} className="op-start-details">
                <p className="op-muted"><strong>Last reported:</strong> {view.chat.last_reported.text}</p>
              </Disclosure>
            </Card>
          </div>
        </Section>

        {recent.length > 0 && (
          <Section id="start-recent" title="Recent conversations" className="op-start-section">
            <DataTable caption="Recent conversations" columns={RECENT_COLUMNS} rows={recent}
              rowKey={(row) => `${row.source}:${row.id}`} cell={recentCell} />
            <nav className="op-recent-nav" aria-label="Conversation destinations">
              <Button size="dense" href={view.links.results}><NavIcon kind="results" />View all results</Button>
              <Button size="dense" href={view.links.live_chats}><NavIcon kind="chats" />View all live chats</Button>
            </nav>
          </Section>
        )}
        <p className="op-visually-hidden" role="status" aria-live="polite">
          {busyCard ? `${busyCard.title}: ${progressText(busyCard, progress)}` : `Chat app: ${status.label}.`}
        </p>
      </div>
    </>
  );
}
