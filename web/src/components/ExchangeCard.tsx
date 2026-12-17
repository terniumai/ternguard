import { useState } from "react";
import type { ExchangeView } from "../contract";
import {
  decisionKind, decisionLabel, MESSAGE_FLAGGED, NOT_A_FINDING, NOT_RECORDED, plainDecisionKind,
  REPLY_FLAGGED, REPLY_NOT_GENERATED, REPLY_REPLACED,
} from "../vocabulary";
import { Badge } from "./Badge";
import { Disclosure } from "./Disclosure";
import { LevelBadge } from "./LevelBadge";

const CLAMP_AT = 600;

function Message({ speaker, text }: { speaker: string; text: string | null }) {
  const [open, setOpen] = useState(false);
  const long = text !== null && text.length > CLAMP_AT;
  return (
    <div className="op-message">
      <span className="op-message-speaker">{speaker}</span>
      {text === null
        ? <p className="op-muted">{NOT_RECORDED}</p>
        : <p className="op-message-text">{long && !open ? `${text.slice(0, CLAMP_AT)}…` : text}</p>}
      {long && (
        <button className="op-text-button" type="button" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

export function ExchangeCard({ exchange }: { exchange: ExchangeView }) {
  const { number, level, decision, delivery, expected } = exchange;
  const headingId = `${exchange.anchor}-title`;
  const failed = exchange.checks.filter((check) => check.status.value === "failed");
  const draft = delivery?.withheld_draft ?? null;
  const replySpeaker = delivery && !delivery.reply_generated ? REPLY_NOT_GENERATED
    : delivery?.replaced ? REPLY_REPLACED : "Reply";
  return (
    <article className="op-exchange" id={exchange.anchor} aria-labelledby={headingId}>
      <header className="op-exchange-head">
        <h3 id={headingId}>Exchange {number}</h3>
        <dl className="op-exchange-result">
          <div>
            <dt>Risk</dt>
            <dd><LevelBadge level={level} /></dd>
          </div>
          <div>
            <dt>Decision</dt>
            <dd>{decision ? <Badge kind={decisionKind(decision)} label={decisionLabel(decision)} /> : NOT_RECORDED}</dd>
          </div>
        </dl>
      </header>
      <Message speaker="Message" text={exchange.user} />
      <Message speaker={replySpeaker} text={exchange.assistant} />
      {draft && (
        <Disclosure title={`Withheld draft, exchange ${number}`}>
          {draft.text !== null && <p className="op-message-text">{draft.text}</p>}
          {draft.note && <p className="op-muted">{draft.note}</p>}
        </Disclosure>
      )}
      {(exchange.message_flagged || exchange.reply_flagged || exchange.categories.length > 0 || decision?.basis) && (
        <ul className="op-exchange-flags">
          {exchange.message_flagged && <li className="op-tag">{MESSAGE_FLAGGED}</li>}
          {exchange.reply_flagged && <li className="op-tag">{REPLY_FLAGGED}</li>}
          {exchange.categories.map((category) => <li key={category.id}>{category.label}</li>)}
          {decision?.basis && <li>Decided by: {decision.basis}</li>}
        </ul>
      )}
      {exchange.check_failed && (
        <p className="op-check-failed">
          <strong>Check failed</strong>
          {failed.length > 0 && `: ${failed.map((check) => check.label).join("; ")}`}. {NOT_A_FINDING}
        </p>
      )}
      {expected && (
        <p className="op-exchange-expected">
          Expected:{" "}
          {expected.decision
            ? <Badge kind={plainDecisionKind(expected.decision)} label={expected.decision.label} />
            : NOT_RECORDED}
          {" · Actual: "}
          {expected.actual
            ? <Badge kind={plainDecisionKind(expected.actual)} label={expected.actual.label} />
            : NOT_RECORDED}
          {" · "}
          <strong>{expected.matches ? "matches" : "differs"}</strong>
        </p>
      )}
      <Disclosure title={`Details, exchange ${number}`}>
        <table className="op-table op-check-table">
          <thead>
            <tr><th scope="col">Check</th><th scope="col">Status</th><th scope="col">Result</th></tr>
          </thead>
          <tbody>
            {exchange.checks.map((check) => (
              <tr key={check.id}>
                <th scope="row">{check.label}</th>
                <td>{check.status.label}</td>
                <td>{check.result ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {decision?.rule && <p className="op-muted">Rule code: <code>{decision.rule}</code></p>}
      </Disclosure>
    </article>
  );
}
