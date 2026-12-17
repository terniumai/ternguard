import type { ConversationView } from "../contract";
import { type RefreshOptions, useRefresh } from "../page-data";
import { ConversationScreen } from "./ConversationScreen";

const chatStatus = (view: ConversationView) => view.status?.value;

/** The screen plus its refresh; the workbench and the tests render `ConversationScreen` directly. */
export function ConversationPage({ view, csrf = "", refresh }: {
  view: ConversationView; csrf?: string; refresh?: RefreshOptions;
}) {
  const state = useRefresh(view, chatStatus, refresh);
  const count = state.view.exchanges.length;
  const announcement = state.updates > 0
    ? `Conversation updated: ${count} ${count === 1 ? "exchange" : "exchanges"}, chat ${state.view.status?.label.toLowerCase() ?? ""}`.trim()
    : "";
  return (
    <ConversationScreen view={state.view} stale={state.failed} missing={state.missing} announcement={announcement}
      csrf={csrf} />
  );
}
