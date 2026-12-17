import { formatExact, formatTimeValue, parseTime, type TimeOptions, type TimeStyle } from "../datetime";
import { NOT_RECORDED } from "../vocabulary";

type WhenProps = TimeOptions & {
  value: string | number | null | undefined;
  style?: TimeStyle;
  missing?: string;
};

/** A timestamp in the viewer's zone; the exact moment is in the tooltip. */
export function When({ value, style = "datetime", missing = NOT_RECORDED, ...options }: WhenProps) {
  const date = parseTime(value);
  const text = date && formatTimeValue(value, style, options);
  if (!date || !text) return <>{missing}</>;
  const exact = formatExact(value, { timeZone: options.timeZone }) ?? undefined;
  const iso = typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : date.toISOString();
  return <time dateTime={iso} title={exact}>{text}</time>;
}
