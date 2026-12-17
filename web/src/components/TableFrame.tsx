import type { ReactNode } from "react";

/** Preserve table columns and scroll inside a keyboard-accessible frame. */
export function TableFrame({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    <div className="op-table-frame" tabIndex={0} role="region" aria-label={label}>
      <table className={["op-table", "op-table--ruled", className].filter(Boolean).join(" ")} aria-label={label}>
        {children}
      </table>
    </div>
  );
}
