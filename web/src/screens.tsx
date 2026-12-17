import { Component, type ReactNode, useEffect } from "react";
import { Notice } from "./components/Notice";
import { rememberPage } from "./navigation";
import type { PageEnvelope } from "./contract";
import { ConfigurationScreen } from "./configuration/ConfigurationScreen";
import { ConversationPage } from "./conversation/ConversationPage";
import { GuidePage } from "./guide/GuidePage";
import { IntegratePage } from "./integrate/IntegratePage";
import { ListPage } from "./lists/ListPage";
import { MessagePage } from "./message/MessagePage";
import { StartPage } from "./start/StartPage";
import { SCREEN_FAILED, SCREEN_FAILED_DETAIL } from "./vocabulary";

type Screens = { [S in PageEnvelope["screen"]]: (page: Extract<PageEnvelope, { screen: S }>) => ReactNode };

/** One entry per screen the server can mount; a new screen fails `tsc` until it is listed here. */
export const SCREENS: Screens = {
  conversation: (page) => <ConversationPage view={page.view} csrf={page.csrf} />,
  list: (page) => <ListPage view={page.view} />,
  start: (page) => <StartPage view={page.view} csrf={page.csrf} />,
  integrate: (page) => <IntegratePage view={page.view} />,
  message: (page) => <MessagePage view={page.view} />,
  configuration: (page) => <ConfigurationScreen view={page.view} csrf={page.csrf} />,
  guide: (page) => <GuidePage view={page.view} />,
};

function Failed() {
  return <Notice kind="error" title={SCREEN_FAILED}>{SCREEN_FAILED_DETAIL}</Notice>;
}

/** Shows a plain error notice instead of a blank page when a screen throws while rendering. */
export class ScreenBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    return this.state.failed ? <Failed /> : this.props.children;
  }
}

/** The browser looks for the address's fragment before the screen exists, so look again once it does. */
function useInitialFragment() {
  useEffect(() => {
    const id = decodeURIComponent(window.location.hash.slice(1));
    if (id) document.getElementById(id)?.scrollIntoView();
  }, []);
}

/** Lets a later page's way back name this one and return to its filters. */
function useRememberPage() {
  useEffect(() => {
    rememberPage(document.querySelector("#operator-root h1")?.textContent?.trim() ?? "");
  }, []);
}

export function Screen({ page }: { page: PageEnvelope | null }) {
  useInitialFragment();
  useRememberPage();
  // The envelope comes from the server, which may be newer than this bundle.
  const render = page && Object.hasOwn(SCREENS, page.screen)
    ? (SCREENS[page.screen] as (page: PageEnvelope) => ReactNode)
    : null;
  return <ScreenBoundary>{render && page ? render(page) : <Failed />}</ScreenBoundary>;
}
