import { useState } from "react";
import { AssertionTable } from "../components/AssertionTable";
import { DataTable } from "../components/DataTable";
import { Disclosure } from "../components/Disclosure";
import { EmptyState } from "../components/EmptyState";
import { Section } from "../components/Section";
import type { TestDetail as TestDetailView } from "../contract";
import { fetchJson } from "../page-data";
import {
  LOADING, NO_TURNS, OPEN_JSON, PAYLOAD_FAILED, SESSION_EXPECTATIONS, SESSION_EXPECTATIONS_NOTE,
  SESSION_RESULTS, SHOW_JSON, STORED_PAYLOAD, TEST_DETAIL, TURN_DIAGNOSTICS,
} from "../vocabulary";
import { AssertionRefs, TurnDiagnosticsEntry, TurnHead } from "./TurnDiagnostics";

/** The stored payload is large and never polled: it is read when the operator opens it. */
function StoredPayload({ href }: { href: string }) {
  const [state, setState] = useState<{ text: string | null; failed: boolean; loading: boolean }>(
    { text: null, failed: false, loading: false });
  const load = (open: boolean) => {
    if (!open || state.text !== null || state.loading) return;
    setState({ text: null, failed: false, loading: true });
    fetchJson<unknown>(href)
      .then((data) => setState({ text: JSON.stringify(data, null, 2), failed: false, loading: false }))
      .catch(() => setState({ text: null, failed: true, loading: false }));
  };
  return (
    <Section id="stored-payload" title={STORED_PAYLOAD}
      actions={<a className="op-link" href={href}>{OPEN_JSON}</a>}>
      <Disclosure title={SHOW_JSON} onToggle={load}>
        {state.loading && <p className="op-muted" role="status">{LOADING}</p>}
        {state.failed && <p className="op-muted" role="alert">{PAYLOAD_FAILED}</p>}
        {state.text !== null && <pre className="op-payload">{state.text}</pre>}
      </Disclosure>
    </Section>
  );
}

export function TestDetail({ detail }: { detail: TestDetailView }) {
  const { diagnostics, assertions } = detail;
  const { session } = diagnostics;
  return (
    <Disclosure id="test-detail" title={TEST_DETAIL} className="op-test-detail">
      <div className="op-content">
        <Section id="turn-diagnostics" title={TURN_DIAGNOSTICS} description={diagnostics.note}>
          <div className="op-content">
            {session && (
              <section className="op-diag-panel op-session-expectations" id="session-expectations"
                aria-labelledby="session-expectations-title">
                <h3 id="session-expectations-title">{SESSION_EXPECTATIONS}</h3>
                <p className="op-muted">{SESSION_EXPECTATIONS_NOTE}</p>
                {session.expectations.length > 0 && (
                  <DataTable caption={SESSION_EXPECTATIONS} rows={session.expectations} rowKey={(row) => row.key}
                    columns={[{ id: "key", label: "Expectation", priority: 0 }, { id: "value", label: "Value", priority: 1 }]}
                    cell={(row, column) => (column.id === "key" ? row.key : <code>{row.value}</code>)} />
                )}
                {session.results.length > 0 && (
                  <><h4>{SESSION_RESULTS}</h4><AssertionRefs refs={session.results} /></>
                )}
              </section>
            )}
            {diagnostics.turns.length === 0 && <p className="op-muted">{NO_TURNS}</p>}
            {diagnostics.turns.length > 0 && <TurnHead />}
            {diagnostics.turns.map((turn) => <TurnDiagnosticsEntry key={turn.anchor} turn={turn} />)}
          </div>
        </Section>
        <Section id="assertion-results" title={assertions.title}>
          {assertions.table.rows.length > 0
            ? <AssertionTable table={assertions.table} caption={assertions.title} />
            : <EmptyState title={assertions.empty.title} description={assertions.empty.description} />}
        </Section>
        <StoredPayload href={detail.payload.href} />
      </div>
    </Disclosure>
  );
}
