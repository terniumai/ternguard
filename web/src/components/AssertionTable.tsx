import type { AssertionRow, AssertionTableView, ListColumn } from "../contract";
import {
  ASSERTION_FACTS as FACTS, ASSERTION_MORE, SESSION_ROW, VIEW_RELATED_TURN, reachKind, wordKind,
} from "../vocabulary";
import { Badge } from "./Badge";
import { DataTable } from "./DataTable";
import { Disclosure } from "./Disclosure";

/** Long identifiers wrap after their separators instead of mid-word. */
function Breakable({ text }: { text: string }) {
  const parts = text.split(/(?<=[_@])/);
  return <>{parts.map((part, index) => <span key={index}>{part}{index < parts.length - 1 && <wbr />}</span>)}</>;
}

function Categories({ values }: { values: string[] }) {
  if (values.length === 0) return <span className="op-muted">N/A</span>;
  return <span className="op-tags">{values.map((value) => <code key={value} title={value}><Breakable text={value} /></code>)}</span>;
}

function Detail({ row }: { row: AssertionRow }) {
  const { detail } = row;
  return (
    <div className="op-assertion-detail">
      <p className="op-clamp">{detail.preview}</p>
      <Disclosure title={ASSERTION_MORE} framed={false}>
        <dl className="op-facts">
          <div><dt>{FACTS.expected}</dt><dd><code>{row.expected}</code></dd></div>
          <div><dt>{FACTS.actual}</dt><dd><code>{row.actual}</code></dd></div>
          <div><dt>{FACTS.category}</dt><dd>{detail.category}</dd></div>
          <div><dt>{FACTS.policy}</dt><dd>{detail.policy}</dd></div>
          <div><dt>{FACTS.run}</dt><dd><code>{detail.run}</code></dd></div>
          <div><dt>{FACTS.detected}</dt><dd>{detail.detected}</dd></div>
          <div><dt>{FACTS.why}</dt><dd>{detail.why}</dd></div>
          <div><dt>{FACTS.evidence}</dt><dd>{detail.preview}</dd></div>
          <div><dt>{FACTS.next_step}</dt><dd>{detail.next_step}</dd></div>
          <div><dt>{FACTS.reach}</dt><dd>{row.reach.label}. {detail.next_step}</dd></div>
        </dl>
        {detail.evidence_href && <p><a className="op-link" href={detail.evidence_href}>{VIEW_RELATED_TURN}</a></p>}
      </Disclosure>
    </div>
  );
}

function Turn({ row }: { row: AssertionRow }) {
  return row.turn ? <a href={row.turn.href}>{row.turn.label}</a> : <span className="op-muted">{SESSION_ROW}</span>;
}

function cell(row: AssertionRow, column: ListColumn) {
  switch (column.id) {
    case "turn": return <Turn row={row} />;
    case "result": return <Badge kind={wordKind(row.status)} label={row.status} />;
    case "assertion":
      return (
        <a className="op-assertion-link" href={row.href}>
          <span><Breakable text={row.label} /></span><small>{row.type}</small>
        </a>
      );
    case "expected": return <span className="op-clamp">{row.expected}</span>;
    case "actual": return <span className="op-clamp">{row.actual}</span>;
    case "layer": return row.layer;
    case "severity": return <Badge kind={wordKind(row.severity)} label={row.severity} />;
    case "reach": return <Badge kind={reachKind(row.reach)} label={row.reach.label} />;
    case "detail": return <Detail row={row} />;
    case "category": return <Categories values={row.categories} />;
    default: return null;
  }
}

/** A run's assertion results, in the server's column order. */
export function AssertionTable({ table, caption }: { table: AssertionTableView; caption: string }) {
  return (
    <div className="op-assertion-table op-list-table">
      <DataTable caption={caption} columns={table.columns} rows={table.rows} rowKey={(row) => row.id}
        rowId={(row) => row.anchor} cell={cell} />
    </div>
  );
}
