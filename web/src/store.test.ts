import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ServerEvent } from "./types";

vi.mock("./api/recommend", () => ({
  HttpError: class HttpError extends Error {
    constructor(public status: number) {
      super(`HTTP ${status}`);
    }
  },
  streamRecommend: vi.fn(),
  fetchAttributions: vi.fn(async () => []),
}));

import { HttpError, streamRecommend } from "./api/recommend";
import { MAX_CONVERSATIONS, buildHistory, sanitize, selectTurns, titleFrom, useStore } from "./store";

const stream = vi.mocked(streamRecommend);

function events(list: ServerEvent[]) {
  return async function* () {
    for (const e of list) yield e;
  };
}

const status: ServerEvent = { event: "status", data: { stage: "parsing", code: "parsing.extracting" } };
const result = (title: string): ServerEvent => ({
  event: "result",
  data: {
    trace_id: "t",
    unresolved: [],
    looked_up: [],
    items: [
      {
        id: 1, medium: "screen", item_type: "movie_tv", title, year: 2004, creators: [],
        cover_url: null, source_url: null, attribution: null, reason: "r",
      },
    ],
  },
});
const candidate = { id: 5, title: "Dune", medium: "book", item_type: "book", year: 1965, creators: [] };

beforeEach(() => {
  stream.mockReset();
  useStore.setState({ conversations: [], activeId: null, busy: false, lang: "en", mode: "system" });
});

describe("send", () => {
  it("creates a conversation, stores raw status events and the result", async () => {
    stream.mockImplementation(events([status, result("Eternal Sunshine")]));
    await useStore.getState().send("  I read Algernon  ");
    const s = useStore.getState();
    expect(s.conversations).toHaveLength(1);
    expect(s.conversations[0].title).toBe("I read Algernon");
    const turn = selectTurns(s)[0];
    expect(turn.events).toEqual([status.data]);
    expect(turn.result?.items[0].title).toBe("Eternal Sunshine");
    expect(turn.running).toBe(false);
    expect(s.busy).toBe(false);
  });

  it("sends a summary of the previous turn as history", async () => {
    stream.mockImplementation(events([result("Eternal Sunshine")]));
    await useStore.getState().send("first");
    await useStore.getState().send("second");
    expect(stream.mock.calls[1][1]).toEqual([
      { role: "user", content: "first" },
      { role: "assistant", content: "Recommended: Eternal Sunshine" },
    ]);
    expect(useStore.getState().conversations).toHaveLength(1);
  });

  it("ignores a second message while one is running", async () => {
    let release: () => void = () => undefined;
    stream.mockImplementation(async function* () {
      await new Promise<void>((r) => (release = r));
    });
    const first = useStore.getState().send("a");
    await useStore.getState().send("b");
    expect(stream).toHaveBeenCalledTimes(1);
    release();
    await first;
  });

  it("maps HTTP 429 and network failures to error codes", async () => {
    stream.mockImplementation(async function* () {
      throw new HttpError(429);
    });
    await useStore.getState().send("a");
    expect(selectTurns(useStore.getState())[0].error).toBe("rate_limited");

    useStore.getState().newChat();
    stream.mockImplementation(async function* () {
      throw new TypeError("fetch failed");
    });
    await useStore.getState().send("b");
    expect(selectTurns(useStore.getState())[0].error).toBe("network");
  });

  it("stop aborts without recording an error", async () => {
    stream.mockImplementation(async function* (_m, _h, signal) {
      yield status;
      await new Promise((_, reject) =>
        signal.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError"))),
      );
    });
    const p = useStore.getState().send("a");
    await vi.waitFor(() => expect(selectTurns(useStore.getState())[0]?.events).toHaveLength(1));
    useStore.getState().stop();
    await p;
    const turn = selectTurns(useStore.getState())[0];
    expect(turn.error).toBeUndefined();
    expect(turn.running).toBe(false);
    expect(useStore.getState().busy).toBe(false);
  });
});

describe("clarification and retry", () => {
  const clarification: ServerEvent = {
    event: "clarification",
    data: { trace_id: "t", mentions: [{ title: "Dune", candidates: [candidate] }] },
  };

  it("continues the same chain once and ignores repeated picks", async () => {
    stream.mockImplementationOnce(events([clarification])).mockImplementation(events([result("Dune")]));
    await useStore.getState().send("I liked Dune");
    const first = selectTurns(useStore.getState())[0];
    await useStore.getState().pick(first.id, "Dune", candidate);
    await useStore.getState().pick(first.id, "Dune", candidate);
    expect(stream).toHaveBeenCalledTimes(2);
    expect(stream.mock.calls[1][0]).toBe('I liked Dune\n(by "Dune" I mean: Dune, 1965, books)');
    expect(stream.mock.calls[1][3]).toBe(1);
    const turns = selectTurns(useStore.getState());
    expect(turns[0].clarificationContinued).toBe(true);
    expect(turns[1].chainId).toBe(first.chainId);
  });

  it("uses the Russian note when the language is ru", async () => {
    useStore.setState({ lang: "ru" });
    stream.mockImplementationOnce(events([clarification])).mockImplementation(events([]));
    await useStore.getState().send("Дюна");
    await useStore.getState().pick(selectTurns(useStore.getState())[0].id, "Дюна", candidate);
    expect(stream.mock.calls[1][0]).toContain("под «Дюна» я имею в виду: Dune, 1965, книги");
  });

  it("retry replaces the failed turn", async () => {
    stream.mockImplementationOnce(events([{ event: "error", data: { code: "internal_error" } }]));
    stream.mockImplementation(events([result("X")]));
    await useStore.getState().send("a");
    await useStore.getState().retry(selectTurns(useStore.getState())[0].id);
    const turns = selectTurns(useStore.getState());
    expect(turns).toHaveLength(1);
    expect(turns[0].result).toBeDefined();
    expect(turns[0].error).toBeUndefined();
  });
});

describe("history management", () => {
  it("removes the active chat and clears everything", async () => {
    stream.mockImplementation(events([]));
    await useStore.getState().send("a");
    useStore.getState().newChat();
    await useStore.getState().send("b");
    expect(useStore.getState().conversations.map((c) => c.title)).toEqual(["b", "a"]);
    useStore.getState().remove(useStore.getState().activeId!);
    expect(useStore.getState().activeId).toBeNull();
    expect(useStore.getState().conversations).toHaveLength(1);
    useStore.getState().clearAll();
    expect(useStore.getState().conversations).toHaveLength(0);
  });

  it("moves a chat to the top when it gets a new message", async () => {
    stream.mockImplementation(events([]));
    await useStore.getState().send("a");
    const a = useStore.getState().activeId!;
    useStore.getState().newChat();
    await useStore.getState().send("b");
    useStore.getState().select(a);
    await useStore.getState().send("a2");
    expect(useStore.getState().conversations[0].id).toBe(a);
  });
});

describe("helpers", () => {
  it("shortens long titles to the first line", () => {
    expect(titleFrom("short\nsecond line")).toBe("short");
    expect(titleFrom("x".repeat(100))).toHaveLength(58);
  });

  it("sanitize closes running turns, drops junk and caps the list", () => {
    const turn = { id: "t", chainId: "t", baseUser: "a", clarificationNotes: [], clarificationRound: 0, user: "a", events: [], running: true };
    const many = Array.from({ length: MAX_CONVERSATIONS + 5 }, (_, i) => ({ id: String(i), title: "x", updatedAt: 0, turns: [turn] }));
    const out = sanitize([null, { id: 1 }, ...many]);
    expect(out).toHaveLength(MAX_CONVERSATIONS);
    expect(out[0].turns[0].running).toBe(false);
    expect(sanitize("nope")).toEqual([]);
  });

  it("buildHistory keeps only the last two chains and skips the excluded one", () => {
    const mk = (id: string, chainId = id) => ({ id, chainId, baseUser: id, clarificationNotes: [], clarificationRound: 0, user: id, events: [], running: false });
    const turns = [mk("1"), mk("2"), mk("3"), mk("4", "3")];
    expect(buildHistory(turns).map((m) => m.content)).toEqual(["2", "4"]);
    expect(buildHistory(turns, "3").map((m) => m.content)).toEqual(["1", "2"]);
  });
});
