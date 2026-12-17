// One implementation for server pages and this bundle: the shared static module.
import "../../ternguard/static/datetime.js";

export type TimeStyle = "date" | "datetime" | "time" | "relative" | "updated";
export type TimeOptions = { timeZone?: string; zone?: boolean; now?: number };
type Value = string | number | Date | null | undefined;
type Formatter = (value: Value, options?: TimeOptions) => string | null;

type TernGuardTime = {
  parse: (value: Value) => Date | null;
  format: (value: Value, style: TimeStyle, options?: TimeOptions) => string | null;
  formatDate: Formatter;
  formatDateTime: Formatter;
  formatTime: Formatter;
  formatExact: Formatter;
  formatRelative: Formatter;
  formatUpdated: Formatter;
};

declare global {
  var TernGuardTime: TernGuardTime;
}

export const {
  parse: parseTime, format: formatTimeValue, formatDate, formatDateTime, formatTime, formatExact, formatRelative,
  formatUpdated,
} = globalThis.TernGuardTime;
