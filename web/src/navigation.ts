import type { MouseEvent } from "react";
import type { Link } from "./contract";

/*
 * Per-tab memory of the pages the operator has seen, so a way back returns to a list as it was left.
 * Pages are full server loads; sessionStorage outlives each one, and a direct visit simply finds it empty.
 */

const VISIT = "ternguard.back.visit:";
const TITLE = "ternguard.back.title:";
const ARRIVAL = "ternguard.back.arrival:";
const ARRIVED_BY = "ternguard.back.arrived-by";
// Flags a redirect adds for one notice; returning to the page must not show the notice again.
const ONE_SHOT = ["saved", "run_error", "example", "health"];

export const HOME_BACK: Link = { label: "Back to Get started", href: "/" };
const PREVIOUS = "Back to previous page";

function read(key: string): string | null {
  try {
    return window.sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function write(key: string, value: string) {
  try {
    window.sessionStorage.setItem(key, value);
  } catch {
    // Storage is off or full: the server's own way back still works.
  }
}

function remove(key: string) {
  try {
    window.sessionStorage.removeItem(key);
  } catch {
    // Nothing was stored.
  }
}

function address(url: URL): string {
  const params = new URLSearchParams(url.search);
  for (const name of ONE_SHOT) params.delete(name);
  const search = params.toString();
  return url.pathname + (search ? `?${search}` : "");
}

function sameOrigin(value: string): URL | null {
  try {
    const url = new URL(value, window.location.href);
    return url.origin === window.location.origin ? url : null;
  } catch {
    return null;
  }
}

function referrer(): URL | null {
  return document.referrer ? sameOrigin(document.referrer) : null;
}

let movedWithinPage = false;
type Arrival = "menu" | "back" | null;
let arrivedBy: Arrival = null;
let arrival: Link | null | undefined;

export function plainClick(event: MouseEvent<HTMLAnchorElement>): boolean {
  return !event.defaultPrevented && event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey
    && !event.altKey;
}

/** The menu switches section and a way back steps up; neither is a step deeper that a later page returns from. */
export function markArrival(event: MouseEvent<HTMLAnchorElement>, how: Exclude<Arrival, null>) {
  if (plainClick(event)) write(ARRIVED_BY, how);
}

/** Reads how this page load was reached; call once, before the screen renders. */
export function beginPage() {
  const how = read(ARRIVED_BY);
  arrivedBy = how === "menu" || how === "back" ? how : null;
  arrival = undefined;
  movedWithinPage = false;
  remove(ARRIVED_BY);
}

function loadedFromHistory(): boolean {
  const entry = performance.getEntriesByType?.("navigation")[0] as PerformanceNavigationTiming | undefined;
  return entry?.type === "reload" || entry?.type === "back_forward";
}

/**
 * A top-level page's way back, only when a link in another page's content led here. Paging, filtering,
 * reloading or returning keeps it; the menu, a direct visit or another site clears it.
 */
export function arrivalBack(): Link | null {
  if (arrival !== undefined) return arrival;
  const key = ARRIVAL + window.location.pathname;
  const from = referrer();
  const kept = read(key);
  if (arrivedBy === "menu" || !from) {
    arrival = null;
  } else if (kept !== null && (arrivedBy === "back" || loadedFromHistory()
    || from.pathname === window.location.pathname)) {
    try {
      arrival = JSON.parse(kept) as Link | null;
    } catch {
      arrival = null;
    }
  } else {
    arrival = from.pathname === window.location.pathname ? null : previousPage();
  }
  write(key, JSON.stringify(arrival));
  return arrival;
}

/** Records this page's address and heading once its screen has rendered. */
export function rememberPage(title: string) {
  const here = new URL(window.location.href);
  const key = address(here);
  write(VISIT + here.pathname, key);
  if (title) write(TITLE + key, title);
  // An in-page jump adds a history entry, after which Back no longer lands on the referring page.
  window.addEventListener("hashchange", () => { movedWithinPage = true; }, { once: true });
}

/** A bare list address becomes the filters, page and sort last used for it in this tab. */
export function backHref(href: string): string {
  const url = sameOrigin(href);
  if (!url || url.search) return href;
  const last = read(VISIT + url.pathname);
  return last && last.startsWith(`${url.pathname}?`) ? last + url.hash : href;
}

/** The dashboard page that linked here, named by its heading when this tab has seen it. */
export function previousPage(): Link | null {
  const from = referrer();
  if (!from) return null;
  const key = address(from);
  const title = read(TITLE + key);
  return { label: title ? `Back to ${title}` : PREVIOUS, href: key + from.hash };
}

/** Uses browser history when its previous entry is exactly the target page, which also keeps its input and scroll. */
export function followBack(event: MouseEvent<HTMLAnchorElement>, href: string) {
  if (!plainClick(event)) return;
  const from = referrer();
  const target = sameOrigin(href);
  // A target anchor the referring page did not have means the server wants a row in view, so follow the link.
  const same = from && target && from.pathname === target.pathname && from.search === target.search
    && (!target.hash || target.hash === from.hash);
  if (same && !movedWithinPage && window.history.length > 1) {
    event.preventDefault();
    window.history.back();
    return;
  }
  write(ARRIVED_BY, "back");
}
