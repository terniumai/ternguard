import { type ReactNode, useEffect, useState } from "react";
import { Badge } from "../components/Badge";
import { DataTable } from "../components/DataTable";
import { EmptyState } from "../components/EmptyState";
import { FiltersRow } from "../components/FiltersRow";
import { LevelBadge } from "../components/LevelBadge";
import { Notice } from "../components/Notice";
import { PageHeader } from "../components/PageHeader";
import { Pagination } from "../components/Pagination";
import type { ConversationList, ConversationRow, EmptyCopy, ListColumn } from "../contract";
import { When } from "../components/When";
import { formatExact, formatUpdated } from "../datetime";
import { formatDuration, NOT_APPLICABLE, NOT_RECORDED, outcomeKind } from "../vocabulary";
import { arrivalBack } from "../navigation";

type ListScreenProps = {
  view: ConversationList;
  failed?: boolean;
  updates?: number;
  /** Epoch milliseconds of the last successful refresh. */
  updatedAt?: number;
  /** A fixed clock for the workbench and tests; without it the "updated" text ticks on its own. */
  now?: number;
};

function interventions(row: ConversationRow): string {
  const missing = row.interventions.not_recorded;
  // Zeros beside a record with no history would read as counted.
  if (missing > 0 && missing >= row.exchanges) return NOT_RECORDED;
  const parts = [`${row.interventions.blocked} blocked`, `${row.interventions.steered} steered`];
  if (row.interventions.replaced !== null) parts.push(`${row.interventions.replaced} replaced`);
  if (missing > 0) parts.push(`${missing} not recorded`);
  return parts.join(" · ");
}

function cell(row: ConversationRow, column: ListColumn, live: boolean, now: number): ReactNode {
  switch (column.id) {
    case "outcome":
      return <Badge kind={outcomeKind(row.outcome)} label={row.outcome.label} />;
    case "conversation":
      return (
        <div className="op-cell-primary">
          <a className="op-list-primary-link" href={row.href}>{row.title}</a>
        </div>
      );
    case "when": {
      // A recorded run is checked in one pass; only a chat has a length worth showing.
      const lasted = live ? formatDuration(row.when.started, row.when.ended) : null;
      return (
        <>
          <span className="op-cell-nowrap">
            <When value={row.when.started} style={live ? "relative" : "datetime"} now={now} />
          </span>
          {lasted && <span className="op-cell-support">Lasted {lasted}</span>}
        </>
      );
    }
    case "exchanges":
      return row.exchanges;
    case "interventions":
      return interventions(row);
    case "highest":
      return <LevelBadge level={row.highest} />;
    case "session_review":
      return <LevelBadge level={row.session_review.level} missing={row.session_review.status.label} />;
    case "matches_expected":
      return row.matches_expected?.label ?? NOT_APPLICABLE;
    case "follow_up":
      return row.follow_up?.level.label ?? "none";
    case "status":
      return row.status?.label ?? NOT_RECORDED;
    default:
      return null;
  }
}

/** Only this text ticks each second; the table re-renders when the list itself refreshes. */
function Updated({ updatedAt, failed, now }: { updatedAt: number; failed: boolean; now?: number }) {
  const [tick, setTick] = useState(Date.now());
  useEffect(() => {
    if (now !== undefined) return;
    const timer = window.setInterval(() => setTick(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [now]);
  if (failed) return <p className="op-list-updated">Not updating, retrying</p>;
  return (
    <p className="op-list-updated">
      <time dateTime={new Date(updatedAt).toISOString()} title={formatExact(updatedAt) ?? undefined}>
        {formatUpdated(updatedAt, { now: now ?? tick }) ?? ""}
      </time>
    </p>
  );
}

function Empty({ empty }: { empty: EmptyCopy }) {
  const action = empty.link
    ? <a className="op-link" href={empty.link.href}>{empty.link.label}</a>
    : empty.command ? <code>{empty.command}</code> : undefined;
  return <EmptyState title={empty.title} description={empty.description} action={action} />;
}

export function ListScreen({ view, failed = false, updates = 0, updatedAt, now }: ListScreenProps) {
  const clock = now ?? Date.now();
  const live = view.kind === "live_chats";
  const [, many] = view.nouns;
  return (
    <>
      <PageHeader title={view.title} explainer={view.explainer} back={arrivalBack()} />
      <div className="op-content op-list-screen">
        {live && <Updated updatedAt={updatedAt ?? clock} failed={failed} now={now} />}
        {live && <p className="op-visually-hidden" role="status" aria-live="polite">
          {failed ? "Not updating, retrying" : updates > 0 ? `${view.title} updated: ${view.rows.length} ${many}` : ""}
        </p>}
        {view.error
          ? <Notice kind="error" title={`${view.title} unavailable`}>{view.error}</Notice>
          : <>
              <FiltersRow filters={view.filters} />
              {view.rows.length > 0
                ? <div className="op-list-table">
                    <DataTable caption={view.title} columns={view.columns} rows={view.rows}
                      rowKey={(row) => row.id} cell={(row, column) => cell(row, column, live, clock)} />
                    <Pagination pagination={view.pagination} page={view.page} nouns={view.nouns} />
                  </div>
                : <Empty empty={view.empty} />}
            </>}
      </div>
    </>
  );
}
