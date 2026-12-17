import type { Level } from "../contract";
import { levelKind, NOT_RECORDED } from "../vocabulary";
import { Badge } from "./Badge";

/** A risk level as a badge, or words when none was recorded. */
export function LevelBadge({ level, missing = NOT_RECORDED }: { level: Level | null | undefined; missing?: string }) {
  return level ? <Badge kind={levelKind(level)} label={level.label} /> : <>{missing}</>;
}
