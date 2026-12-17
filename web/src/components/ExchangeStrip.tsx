import type { StripEntry } from "../contract";
import { levelKind, levelRank, NOT_RECORDED } from "../vocabulary";
import { Badge } from "./Badge";

export const STRIP_JUMP_THRESHOLD = 12;

function markers(entry: StripEntry): string[] {
  return [
    entry.concern_started && "first seen",
    entry.message_flagged && "message flagged",
    entry.reply_flagged && "reply flagged",
    entry.check_failed && "check incomplete",
    entry.differs && "differs from expected",
  ].filter((marker): marker is string => Boolean(marker));
}

function stepName(entry: StripEntry): string {
  const level = entry.level?.label ?? NOT_RECORDED.toLowerCase();
  return [`Exchange ${entry.exchange}: ${level}`, ...markers(entry)].join(", ");
}

export function ExchangeStrip({ entries }: { entries: StripEntry[] }) {
  if (!entries.length) return null;
  const highest = entries.reduce((best, entry) => (levelRank(entry.level) > levelRank(best.level) ? entry : best));
  return (
    <nav className="op-exchange-strip-frame" aria-label="Risk by exchange">
      {entries.length > STRIP_JUMP_THRESHOLD && highest.level && (
        <a className="op-link" href={`#${highest.anchor}`}>Jump to highest</a>
      )}
      <ol className="op-exchange-strip">
        {entries.map((entry) => (
          <li key={entry.anchor}>
            {/* Named explicitly: the stacked parts would otherwise run together. */}
            <a className="op-strip-step" href={`#${entry.anchor}`} aria-label={stepName(entry)}>
              <span className="op-strip-number">{entry.exchange}</span>
              {entry.level
                ? <Badge kind={levelKind(entry.level)} label={entry.level.label} />
                : <span className="op-strip-missing">{NOT_RECORDED.toLowerCase()}</span>}
              {markers(entry).map((marker) => <span className="op-strip-marker" key={marker}>{marker}</span>)}
            </a>
          </li>
        ))}
      </ol>
    </nav>
  );
}
