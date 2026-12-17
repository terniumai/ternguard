import { type ReactNode, useEffect, useRef } from "react";

type DisclosureProps = {
  title: string;
  children: ReactNode;
  id?: string;
  /** Open on first render. */
  open?: boolean;
  /** Short text after the title, such as a count. */
  meta?: string;
  className?: string;
  /** False drops the card frame, for a disclosure nested in other content. */
  framed?: boolean;
  /** Richer summary content in place of the title text. */
  summary?: ReactNode;
  onToggle?: (open: boolean) => void;
};

export function Disclosure({ title, children, id, open, meta, className, framed = true, summary, onToggle }: DisclosureProps) {
  const ref = useRef<HTMLDetailsElement>(null);
  // A link to the disclosure's id, or to anything inside it, opens it, on load and on later hash changes.
  useEffect(() => {
    if (!id) return;
    const reveal = () => {
      const target = window.location.hash.length > 1 && document.getElementById(decodeURIComponent(window.location.hash.slice(1)));
      if (ref.current && target && ref.current.contains(target)) ref.current.open = true;
    };
    reveal();
    window.addEventListener("hashchange", reveal);
    return () => window.removeEventListener("hashchange", reveal);
  }, [id]);
  const classes = [framed && "op-disclosure", className].filter(Boolean).join(" ");
  return (
    <details ref={ref} className={classes || undefined} id={id} open={open}
      onToggle={onToggle && ((event) => onToggle(event.currentTarget.open))}>
      <summary>
        {summary ?? title}{meta && <span className="op-disclosure-meta">{meta}</span>}
      </summary>
      {children}
    </details>
  );
}
