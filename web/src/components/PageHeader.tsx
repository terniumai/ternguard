import type { ReactNode } from "react";
import type { Link } from "../contract";
import { BackLink } from "./BackLink";

type PageHeaderProps = {
  title: string;
  /** The link back to where the operator came from, above the title; top-level pages have none. */
  back?: Link | null;
  explainer?: string;
  children?: ReactNode;
};

export function PageHeader({ title, back, explainer, children }: PageHeaderProps) {
  return (
    <header className="op-page-header">
      {/* Children stack under the title. */}
      <div className="op-page-header-copy">
        {back && <BackLink link={back} />}
        <h1>{title}</h1>
        {explainer && <p>{explainer}</p>}
        {children}
      </div>
    </header>
  );
}
