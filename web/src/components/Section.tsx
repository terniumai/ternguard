import type { ReactNode } from "react";

type SectionProps = {
  id: string;
  title: string;
  description?: string;
  /** Shown beside the heading, such as "5 policies". */
  count?: string;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
};

/** A page section: its h2 names the section for assistive technology. */
export function Section({ id, title, description, count, actions, className, children }: SectionProps) {
  return (
    <section className={className} aria-labelledby={id}>
      <div className="op-section-heading">
        <div>
          <h2 id={id}>{title}</h2>
          {description && <p>{description}</p>}
        </div>
        {count && <span className="op-section-count">{count}</span>}
        {actions && <div className="op-section-actions">{actions}</div>}
      </div>
      {children}
    </section>
  );
}
