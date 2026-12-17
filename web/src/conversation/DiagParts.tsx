import { Badge } from "../components/Badge";
import type { DiagPart, DiagVerdict, Labeled } from "../contract";
import { stateKind, wordKind } from "../vocabulary";

function Part({ part }: { part: DiagPart }) {
  if ("badge" in part) return <Badge kind={wordKind(part.badge)} label={part.badge} />;
  if ("categories" in part) {
    return <span className="op-tags">{part.categories.map((value) => <code key={value}>{value}</code>)}</span>;
  }
  if ("code" in part) return <code>{part.code}</code>;
  if ("muted" in part) return <span className="op-muted">{part.muted}</span>;
  return <>{part.text}</>;
}

/** A diagnostics cell: its parts in order, a space apart. */
export function DiagParts({ parts }: { parts: DiagPart[] }) {
  return (
    <span className="op-diag-parts">
      {parts.map((part, index) => <Part key={index} part={part} />)}
    </span>
  );
}

export function StateBadge({ state }: { state: Labeled }) {
  return <Badge kind={stateKind(state)} label={state.label} />;
}

/** A verdict and the mismatch words that explain it. */
export function Verdict({ verdict }: { verdict: DiagVerdict }) {
  return (
    <span className="op-diag-parts">
      <StateBadge state={verdict.state} />
      {verdict.flags.map((flag) => <span key={flag.value} className="op-diag-flag">{flag.label}</span>)}
    </span>
  );
}
