import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import type { ChatCheck, StartView } from "../contract";
import { FetchJsonError, fetchJson } from "../page-data";
import { type ChatState, type RunProgress, StartScreen } from "./StartScreen";

export const PROGRESS_INTERVAL_MS = 1000;

/** What `POST /run` and its progress link answer for an example started with script. */
export type ExampleRun = RunProgress & {
  state: "running" | "done" | "failed" | "refused";
  progress?: string;
  target: string | null;
};

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

/** The screen plus its fetches: the chat app check, and an example run with its progress. */
export function StartPage({ view, csrf }: { view: StartView; csrf: string }) {
  const [chat, setChat] = useState<ChatState>({ status: "checking" });
  const [running, setRunning] = useState<string | null>(null);
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const latest = useRef(0);

  const check = useCallback(async () => {
    const request = ++latest.current;
    setChat({ status: "checking" });
    try {
      const result = await fetchJson<ChatCheck>(view.chat.check_href);
      if (request === latest.current) setChat({ status: "checked", result });
    } catch {
      if (request === latest.current) setChat({ status: "failed" });
    }
  }, [view.chat.check_href]);

  useEffect(() => {
    void check();
    // Back from the result restores this page from the cache; it is no longer running anything.
    const reset = (event: PageTransitionEvent) => {
      if (event.persisted) {
        setRunning(null);
        setProgress(null);
      }
    };
    window.addEventListener("pageshow", reset);
    return () => window.removeEventListener("pageshow", reset);
  }, [check]);

  const run = async (id: string, event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    setRunning(id);
    setProgress(null);
    let answer: ExampleRun;
    try {
      const response = await fetch(form.action, {
        method: "POST",
        body: new URLSearchParams(new FormData(form) as unknown as Record<string, string>),
        headers: { Accept: "application/json" },
        credentials: "same-origin",
      });
      answer = await response.json() as ExampleRun;
      if (!response.ok && answer.state === undefined) throw new Error(`run not started: ${response.status}`);
    } catch {
      // The plain post still runs the example and opens its result; it only shows no progress.
      form.submit();
      return;
    }
    while (answer.state === "running" && answer.progress) {
      setProgress(answer);
      await wait(PROGRESS_INTERVAL_MS);
      try {
        answer = await fetchJson<ExampleRun>(answer.progress);
      } catch (error) {
        // The dashboard restarted and forgot the run: Get started says it did not finish.
        if (error instanceof FetchJsonError && error.status === 404) {
          window.location.assign(`/?run_error=failed&example=${encodeURIComponent(id)}`);
          return;
        }
        // Any other missed poll is retried; the run goes on on the server.
      }
    }
    if (answer.target) window.location.assign(answer.target);
  };

  return <StartScreen view={view} csrf={csrf} chat={chat} onCheckChat={() => void check()} running={running}
    progress={progress} onRun={(id, event) => void run(id, event)} />;
}
