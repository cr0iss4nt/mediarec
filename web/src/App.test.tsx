// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api/recommend", () => ({
  HttpError: class HttpError extends Error {},
  streamRecommend: vi.fn(),
  fetchAttributions: vi.fn(async () => []),
}));

import { streamRecommend } from "./api/recommend";
import { EXAMPLES } from "./i18n";
import { STORAGE_KEY, useStore } from "./store";
import ThemedApp from "./ThemedApp";

const stream = vi.mocked(streamRecommend);

function setViewport(desktop: boolean, prefersDark = false) {
  window.matchMedia = ((query: string) => ({
    matches: query.includes("min-width") ? desktop : query.includes("prefers-color-scheme: dark") && prefersDark,
    media: query,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    addListener: () => undefined,
    removeListener: () => undefined,
  })) as unknown as typeof window.matchMedia;
}

beforeEach(() => {
  localStorage.clear();
  stream.mockReset();
  stream.mockImplementation(async function* () {
    yield {
      event: "result",
      data: {
        trace_id: "t",
        unresolved: [],
        looked_up: [],
        items: [
          {
            id: 1, medium: "screen", item_type: "movie_tv", title: "Eternal Sunshine", year: 2004,
            creators: [], cover_url: null, source_url: null, attribution: null, reason: "Memory and loss",
          },
        ],
      },
    };
  });
  setViewport(true);
  useStore.setState({ conversations: [], activeId: null, busy: false, lang: "en", mode: "light" });
});

afterEach(cleanup);

describe("App", () => {
  it("shows the empty state and sends an example on click", async () => {
    render(<ThemedApp />);
    expect(screen.getByText("What did you enjoy lately?")).toBeTruthy();
    fireEvent.click(screen.getByText(EXAMPLES.en[0]));
    expect(await screen.findByText("Memory and loss")).toBeTruthy();
    expect(screen.queryByText("What did you enjoy lately?")).toBeNull();
    expect(screen.getAllByText(EXAMPLES.en[0])).toHaveLength(2);
  });

  it("persists chats to localStorage and restores them on rehydrate", async () => {
    render(<ThemedApp />);
    fireEvent.click(screen.getByText(EXAMPLES.en[0]));
    await screen.findByText("Memory and loss");
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY)!);
    expect(saved.state.conversations).toHaveLength(1);
    expect(saved.state.busy).toBeUndefined();

    useStore.setState({ conversations: [], activeId: null });
    localStorage.setItem(STORAGE_KEY, JSON.stringify(saved));
    await useStore.persist.rehydrate();
    expect(useStore.getState().conversations).toHaveLength(1);
    expect(await screen.findByText("Memory and loss")).toBeTruthy();
  });

  it("switches language and theme from the sidebar", async () => {
    render(<ThemedApp />);
    const light = getComputedStyle(document.body).backgroundColor;
    fireEvent.click(screen.getByRole("button", { name: "Dark" }));
    expect(useStore.getState().mode).toBe("dark");
    await waitFor(() => expect(getComputedStyle(document.body).backgroundColor).not.toBe(light));
    fireEvent.click(screen.getByRole("button", { name: "RU" }));
    expect(await screen.findByText("Что вам понравилось в последнее время?")).toBeTruthy();
    expect(document.documentElement.lang).toBe("ru");
  });

  it("follows the system color scheme in auto mode", async () => {
    setViewport(true, true);
    useStore.setState({ mode: "system" });
    render(<ThemedApp />);
    await waitFor(() => expect(getComputedStyle(document.body).backgroundColor).toBe("rgb(15, 20, 22)"));
  });

  it("keeps the history in a drawer on narrow screens", async () => {
    setViewport(false);
    render(<ThemedApp />);
    expect(screen.queryByText("Your chats will appear here.")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Menu" }));
    expect(await screen.findByText("Your chats will appear here.")).toBeTruthy();
  });

  it("deletes a chat and returns to the empty state", async () => {
    render(<ThemedApp />);
    fireEvent.click(screen.getByText(EXAMPLES.en[0]));
    await screen.findByText("Memory and loss");
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`Delete chat: ${EXAMPLES.en[0]}`) }));
    expect(await screen.findByText("What did you enjoy lately?")).toBeTruthy();
    expect(screen.getByText("Your chats will appear here.")).toBeTruthy();
  });
});
