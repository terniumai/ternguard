import type { ReactNode } from "react";

type CardProps = {
  title?: string;
  /** With a title: the heading's id. Without one: the id of a heading inside the card. */
  labelledBy?: string;
  className?: string;
  as?: "section" | "article";
  children: ReactNode;
};

export function Card({ title, labelledBy, className, as: Element = "section", children }: CardProps) {
  return (
    <Element className={className ? `op-card ${className}` : "op-card"} aria-labelledby={labelledBy}>
      {title && <h2 id={labelledBy}>{title}</h2>}
      {children}
    </Element>
  );
}
