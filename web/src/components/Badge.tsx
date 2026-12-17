export type BadgeKind =
  | "none" | "low" | "medium" | "high" | "critical"
  | "pass" | "steer" | "block"
  | "clear" | "detected" | "incomplete"
  | "neutral";

export function Badge({ kind, label }: { kind: BadgeKind; label: string }) {
  return <span className={`op-badge op-badge--${kind}`}>{label}</span>;
}
