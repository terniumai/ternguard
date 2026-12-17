import type { ConversationList } from "../contract";
import { useRefresh } from "../page-data";
import { ListScreen } from "./ListScreen";

export function ListPage({ view }: { view: ConversationList }) {
  const refreshed = useRefresh(view, () => null, { continuous: view.kind === "live_chats" });
  return (
    <ListScreen view={refreshed.view} failed={refreshed.failed} updates={refreshed.updates}
      updatedAt={refreshed.lastSuccessfulAt} />
  );
}
