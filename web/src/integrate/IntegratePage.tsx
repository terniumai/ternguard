import { useCallback, useRef, useState } from "react";
import type { IntegrateCheck, IntegrateView } from "../contract";
import { fetchJson } from "../page-data";
import { type CheckState, IntegrateScreen } from "./IntegrateScreen";

/** The screen plus its one fetch, the connection check, run only when asked: a plain load probes nothing. */
export function IntegratePage({ view }: { view: IntegrateView }) {
  const [check, setCheck] = useState<CheckState>({ status: "idle" });
  const latest = useRef(0);

  const run = useCallback(async () => {
    const request = ++latest.current;
    setCheck({ status: "checking" });
    try {
      const result = await fetchJson<IntegrateCheck>(view.connection.check_href);
      if (request === latest.current) setCheck({ status: "checked", result });
    } catch {
      if (request === latest.current) setCheck({ status: "failed" });
    }
  }, [view.connection.check_href]);

  return <IntegrateScreen view={view} check={check} onCheck={() => void run()} />;
}
