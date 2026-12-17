import type { ReactNode } from "react";

type NoticeProps = {
  kind?: "info" | "warning" | "error";
  title?: string;
  children?: string;
  /** More under the message, such as a list of problems. */
  details?: ReactNode;
};

const ROLES = { info: "status", warning: "status", error: "alert" } as const;

export function Notice({ kind = "info", title, children, details }: NoticeProps) {
  const className = kind === "info" ? "op-notice" : `op-notice op-notice--${kind}`;
  return (
    <div className={className} role={ROLES[kind]}>
      {title && <strong>{title}</strong>}
      {children && <p>{children}</p>}
      {details}
    </div>
  );
}
