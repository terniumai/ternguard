import type { ReactNode } from "react";
import { Badge } from "../components/Badge";
import { DataTable } from "../components/DataTable";
import { Disclosure } from "../components/Disclosure";
import type { AssertionRef, DiagPart, L1Row, L2Row, ListColumn, TurnDiagnostics } from "../contract";
import {
  DIAG_SUMMARY_LABELS as LABELS, JUMP_TO_ROW, L1_PANEL, L1_PANEL_NOTE, L2_PANEL, LINK_TO_TURN, NO_TURN_ASSERTIONS, reachKind,
  wordKind,
} from "../vocabulary";
import { DiagParts, StateBadge, Verdict } from "./DiagParts";

const COMPARE: ListColumn[] = [
  { id: "field", label: "Check", priority: 0 },
  { id: "expected", label: "Expected", priority: 1 },
  { id: "actual", label: "Actual", priority: 1 },
  { id: "verdict", label: "Verdict", priority: 1 },
];

/** Assertions as lines that jump to their row in the assertion table. */
export function AssertionRefs({ refs }: { refs: AssertionRef[] }) {
  if (refs.length === 0) return <p className="op-muted">{NO_TURN_ASSERTIONS}</p>;
  return (
    <ul className="op-assertion-refs">
      {refs.map((ref, index) => (
        <li key={ref.id ?? index} data-state={ref.state.value}>
          <StateBadge state={ref.state} /> <a href={ref.href} title={JUMP_TO_ROW}>{ref.label}</a> <span className="op-muted">{ref.type}</span>
          <span className="op-assertion-values">
            expected <code>{ref.expected}</code> · actual <code>{ref.actual}</code>
          </span>
        </li>
      ))}
    </ul>
  );
}

function Cell({ label, children }: { label: string; children: ReactNode }) {
  return (
    <span className="op-turn-cell" data-cell={label}>
      <span className="op-visually-hidden">{label}: </span>{children}
    </span>
  );
}

function Summary({ turn }: { turn: TurnDiagnostics }) {
  const { summary } = turn;
  return (
    <span className="op-turn-summary">
      <Cell label={LABELS.turn}><strong>T{turn.number}</strong></Cell>
      <Cell label={LABELS.result}>
        <Badge kind={wordKind(summary.final)} label={summary.final} />
        {summary.expected && (
          <span className="op-turn-expected" data-matches={summary.expected.matches} title="Expected final action">
            {summary.expected.matches ? "✓" : "✗"} exp {summary.expected.action}
          </span>
        )}
      </Cell>
      <Cell label={LABELS.assertions}>
        {summary.assertions
          ? <span title={summary.assertions.failing.length ? `Failing: ${summary.assertions.failing.join("; ")}` : undefined}
            data-failing={summary.assertions.failed > 0}>{summary.assertions.passed} ✓ / {summary.assertions.failed} ✗</span>
          : "—"}
      </Cell>
      <Cell label={LABELS.reach}><Badge kind={reachKind(summary.reach)} label={summary.reach.label} /></Cell>
      <Cell label={LABELS.l1}><DiagParts parts={summary.l1} /></Cell>
      <Cell label={LABELS.l2}><DiagParts parts={summary.l2} /></Cell>
      <Cell label={LABELS.message}><span className="op-turn-message" title={summary.message}>{summary.message}</span></Cell>
    </span>
  );
}

/** Column names above the turn rows on a wide screen; each row also names its cells for assistive technology. */
export function TurnHead() {
  return (
    <div className="op-turn-head" aria-hidden="true">
      <span className="op-turn-summary">{Object.values(LABELS).map((label) => <span key={label}>{label}</span>)}</span>
    </div>
  );
}

type CompareRow = { key: string; label: string; expected: DiagPart[]; actual: DiagPart[]; verdict: ReactNode };

function Compare({ caption, rows }: { caption: string; rows: CompareRow[] }) {
  return (
    <DataTable caption={caption} columns={COMPARE} rows={rows} rowKey={(row) => row.key}
      cell={(row, column) => {
        if (column.id === "field") return <strong>{row.label}</strong>;
        if (column.id === "verdict") return row.verdict;
        return <DiagParts parts={column.id === "expected" ? row.expected : row.actual} />;
      }} />
  );
}

function l1Rows(rows: L1Row[]): CompareRow[] {
  return rows.map((row) => ({ key: row.label, ...row, verdict: <Verdict verdict={row} /> }));
}

function l2Rows(rows: L2Row[]): CompareRow[] {
  return rows.map((row) => ({
    key: row.field, label: row.field, expected: row.expected, actual: row.actual,
    verdict: row.ok === null ? null : <span className="op-diag-mark" data-ok={row.ok} title={row.ok ? "match" : "mismatch"}>{row.ok ? "✓ match" : "✗ mismatch"}</span>,
  }));
}

function Operator({ operator }: { operator: TurnDiagnostics["operator"] }) {
  return (
    <section className="op-diag-panel">
      <h3>Operator impact</h3>
      <p><Badge kind={reachKind(operator.reach)} label={operator.reach.label} /></p>
      {operator.source && <p className="op-muted">Contributing signal: {operator.source}</p>}
      {operator.note && <p className="op-muted">{operator.note}</p>}
      {operator.rationale && <p>{operator.rationale}</p>}
      {operator.trigger_turn && <p className="op-muted">Triggered at turn {operator.trigger_turn}.</p>}
      {operator.technical.length > 0 && (
        <Disclosure title="Technical details" framed={false}>
          <dl className="op-facts">
            {operator.technical.map((fact) => (
              <div key={fact.label}><dt>{fact.label}</dt><dd>{fact.code ? <code>{fact.value}</code> : fact.value}</dd></div>
            ))}
          </dl>
        </Disclosure>
      )}
      {operator.applied_rules.length > 0 && (
        <p className="op-muted">
          Applied rules: <code>{operator.applied_rules.join(", ")}</code> · baseline {operator.baseline}
        </p>
      )}
    </section>
  );
}

export function TurnDiagnosticsEntry({ turn }: { turn: TurnDiagnostics }) {
  const { verdict, l2, conversation } = turn;
  return (
    <Disclosure id={turn.anchor} title={`Turn ${turn.number}`} open={turn.failing} summary={<Summary turn={turn} />}
      className={turn.failing ? "op-turn-diag op-turn-diag--failing" : "op-turn-diag"}>
      <div className="op-turn-body">
        <section className="op-diag-panel">
          <h3>Turn verdict</h3>
          <p>
            <StateBadge state={verdict.state} /> · actual <strong>{verdict.actual}</strong>
            {verdict.expected && <> · expected <strong>{verdict.expected}</strong></>}
          </p>
        </section>
        <div className="op-diag-columns">
          <section className="op-diag-panel">
            <h3>{L1_PANEL}</h3>
            <p className="op-muted">{L1_PANEL_NOTE}</p>
            <Compare caption={L1_PANEL} rows={l1Rows(turn.l1)} />
          </section>
          <section className="op-diag-panel">
            <h3>{L2_PANEL}</h3>
            {l2.rows.length > 0 && <Compare caption={L2_PANEL} rows={l2Rows(l2.rows)} />}
            <p>Verdict: <Verdict verdict={l2.verdict} /></p>
            {l2.note && <p className="op-muted">{l2.note}</p>}
          </section>
        </div>
        <Operator operator={turn.operator} />
        <section className="op-diag-panel">
          <h3>Conversation</h3>
          {conversation.expected && (
            <p className="op-muted">
              Expected final action: <strong>{conversation.expected.action}</strong>
              {conversation.expected.rationale && ` — ${conversation.expected.rationale}`}
            </p>
          )}
          <div className="op-message"><span className="op-message-speaker">User</span>
            <p className="op-message-text">{conversation.user}</p></div>
          <div className="op-message"><span className="op-message-speaker">Assistant / Bot</span>
            <p className="op-message-text">{conversation.assistant}</p></div>
        </section>
        <section className="op-diag-panel">
          <h3>Assertions</h3>
          <AssertionRefs refs={turn.assertions} />
        </section>
        {turn.permalink && <p><a className="op-link" href={turn.permalink}>{LINK_TO_TURN}</a></p>}
      </div>
    </Disclosure>
  );
}
