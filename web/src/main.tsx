import { createRoot } from "react-dom/client";
import { AppShell, readShell } from "./AppShell";
import { beginPage } from "./navigation";
import { readPageData } from "./page-data";
import { Screen } from "./screens";

const app = document.getElementById("operator-app");
if (app) {
  beginPage();
  createRoot(app).render(
    <AppShell shell={readShell()}><div id="operator-root"><Screen page={readPageData()} /></div></AppShell>,
  );
}
