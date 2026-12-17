// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { listSessionsFixture } from "../src/contract.fixtures";
import { ListPage } from "../src/lists/ListPage";

const renders = vi.hoisted(() => ({ table: 0 }));

vi.mock("../src/components/DataTable", async (original) => {
  const actual = await original<typeof import("../src/components/DataTable")>();
  return {
    DataTable: (props: Parameters<typeof actual.DataTable>[0]) => {
      renders.table += 1;
      return actual.DataTable(props);
    },
  };
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("Live chats ticks its updated text each second without re-rendering the table", () => {
  vi.useFakeTimers();
  vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));
  render(<ListPage view={listSessionsFixture} />);
  const tableRenders = renders.table;
  expect(screen.getByText("Last updated just now")).toBeVisible();
  act(() => { vi.advanceTimersByTime(10_000); });
  expect(screen.getByText("Last updated 10 seconds ago")).toBeVisible();
  expect(renders.table).toBe(tableRenders);
});
