import { useEffect, useRef, useState } from "react";
import type { PageEnvelope } from "./contract";

/** The envelope the server embedded; null when it is missing or unreadable, which the page shows as an error. */
export function readPageData(): PageEnvelope | null {
  const data = document.getElementById("operator-page-data")?.textContent;
  try {
    return data ? JSON.parse(data) : null;
  } catch {
    return null;
  }
}

const LIVE = new Set(["active", "completing"]);
const TERMINAL = new Set(["completed", "abandoned", "error"]);
export const REFRESH_INTERVAL_MS = 4000;

export interface RefreshOptions {
  url?: string;
  intervalMs?: number;
  /** Keep polling while visible regardless of the view's status. */
  continuous?: boolean;
}

export interface Refreshed<T> {
  view: T;
  /** The last refresh did not give a view; the next one is still scheduled. */
  failed: boolean;
  /** The server no longer has this page's subject. */
  missing: boolean;
  /** Counts refreshes that changed the view, for the live region. */
  updates: number;
  /** Milliseconds since the epoch; the initial page load counts as a successful read. */
  lastSuccessfulAt: number;
}

/** A GET that did not answer with JSON, or answered with an error status. */
export class FetchJsonError extends Error {
  constructor(readonly status: number, readonly json: boolean) {
    super(`request failed: ${status}`);
  }
}

/** GET `url` and require a JSON answer: a sign-in page or a proxy error answers HTML, and neither is data. */
export async function fetchJson<T>(url: string): Promise<T> {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  const json = (response.headers.get("content-type") ?? "").includes("application/json");
  if (!response.ok || !json) throw new FetchJsonError(response.status, json);
  return response.json();
}

/** Re-reads the page's own URL as JSON while the view's status is live; the view of a terminal status is the last. */
export function useRefresh<T>(
  initial: T,
  statusOf: (view: T) => string | null | undefined,
  options: RefreshOptions = {},
): Refreshed<T> {
  const [state, setState] = useState<Refreshed<T>>({
    view: initial, failed: false, missing: false, updates: 0, lastSuccessfulAt: Date.now(),
  });
  const settings = useRef({ statusOf, options });
  settings.current = { statusOf, options };
  const initialStatus = statusOf(initial);

  useEffect(() => {
    if (!settings.current.options.continuous && !LIVE.has(initialStatus ?? "")) return;
    const intervalMs = settings.current.options.intervalMs ?? REFRESH_INTERVAL_MS;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let current = JSON.stringify(initial);

    const schedule = () => {
      clearTimeout(timer);
      if (!stopped && !document.hidden) timer = setTimeout(refresh, intervalMs);
    };

    async function refresh() {
      const { statusOf: status, options: latest } = settings.current;
      try {
        const view = await fetchJson<T>(latest.url ?? window.location.href);
        if (stopped) return;
        const text = JSON.stringify(view);
        const changed = text !== current;
        current = text;
        setState((previous) => ({
          view: changed ? view : previous.view,
          failed: false,
          missing: false,
          updates: previous.updates + (changed ? 1 : 0),
          lastSuccessfulAt: Date.now(),
        }));
        if (!latest.continuous && TERMINAL.has(status(view) ?? "")) {
          stopped = true;
          return;
        }
      } catch (error) {
        if (stopped) return;
        if (error instanceof FetchJsonError && error.status === 404 && error.json) {
          stopped = true;
          setState((previous) => ({ ...previous, failed: false, missing: true }));
          return;
        }
        setState((previous) => ({ ...previous, failed: true }));
      }
      schedule();
    }

    const onVisibility = () => {
      clearTimeout(timer);
      if (!stopped && !document.hidden) void refresh();
    };
    document.addEventListener("visibilitychange", onVisibility);
    schedule();
    return () => {
      stopped = true;
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // The page mounts one view; a refresh never restarts the loop.
  }, []);

  return state;
}
