import { type ReactNode, useEffect, useRef } from "react";
import type { BrandPicture, ShellView } from "./contract";
import { markArrival } from "./navigation";
import { APPLICATION_SECTIONS, GUIDES, SKIP_TO_CONTENT } from "./vocabulary";

export function readShell(): ShellView | null {
  const data = document.getElementById("operator-shell-data")?.textContent;
  try {
    return data ? JSON.parse(data) : null;
  } catch {
    return null;
  }
}

function Picture({ picture }: { picture: BrandPicture }) {
  return (
    <picture>
      {picture.sources.map((source) => (
        <source key={source.src + source.media} media={source.media} srcSet={source.src} width={source.width}
          height={source.height} />
      ))}
      <img src={picture.img.src} alt={picture.img.alt} width={picture.img.width} height={picture.img.height} />
    </picture>
  );
}

function AppFooter({ footer }: { footer: ShellView["footer"] }) {
  return (
    <footer className="op-footer">
      <div className="op-footer-identity">
        <a className="op-footer-brand" href={footer.href}><Picture picture={footer.logo} /></a>
        <span className="op-footer-version">{footer.version}</span>
      </div>
      {footer.guides.length > 0 && (
        <nav className="op-footer-links" aria-label={GUIDES}>
          {footer.guides.map((guide) => <a key={guide.href} href={guide.href}>{guide.label}</a>)}
        </nav>
      )}
    </footer>
  );
}

/** Skip link, logo, menu and footer around the page's screen; the current menu entry scrolls into view. */
export function AppShell({ shell, children }: { shell: ShellView | null; children: ReactNode }) {
  const current = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    const link = current.current;
    const row = link?.parentElement;
    if (link && row) row.scrollLeft = link.offsetLeft - (row.clientWidth - link.offsetWidth) / 2;
  }, []);
  if (!shell) return <>{children}</>;
  return (
    <>
      <a className="skip-link" href="#main-content">{SKIP_TO_CONTENT}</a>
      <div className="app-shell app-shell--operator">
        <div className="op-shell-body">
          <header className="op-shell-header">
            <a className="op-brand" href={shell.home} onClick={(event) => markArrival(event, "menu")}><Picture picture={shell.logo} /></a>
            <nav className="quick-nav" aria-label={APPLICATION_SECTIONS}>
              {shell.menu.map((item) => (
                <a key={item.href} href={item.href} ref={item.current ? current : undefined}
                  onClick={(event) => markArrival(event, "menu")}
                  className={item.current ? "active" : undefined} aria-current={item.current ? "page" : undefined}>
                  {item.label}
                </a>
              ))}
            </nav>
          </header>
          <main id="main-content" tabIndex={-1}>{children}</main>
        </div>
        <AppFooter footer={shell.footer} />
      </div>
    </>
  );
}
