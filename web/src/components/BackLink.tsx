import type { Link } from "../contract";
import { backHref, followBack } from "../navigation";

/** The way back to the parent or originating page, above a page's heading. */
export function BackLink({ link }: { link: Link }) {
  const href = backHref(link.href);
  return (
    <a className="op-back-link" href={href} onClick={(event) => followBack(event, href)}>
      <svg className="op-back-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6"
        strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
        <path d="M13 8H3m4-4L3 8l4 4" />
      </svg>
      <span>{link.label}</span>
    </a>
  );
}
