import { create } from "zustand";
import { createJSONStorage, persist, type StateStorage } from "zustand/middleware";
import { HttpError, streamRecommend } from "./api/recommend";
import { defaultLang, mediumName } from "./i18n";
import type {
  ClarificationCandidate,
  Continuation,
  Conversation,
  HistoryMessage,
  Lang,
  ThemeMode,
  Turn,
} from "./types";

export const STORAGE_KEY = "recommender-ui-v1";
export const MAX_CONVERSATIONS = 30;
export const MAX_TURNS = 40;
export const EMPTY_TURNS: Turn[] = [];

export const uid = () => Date.now().toString(36) + Math.random().toString(36).slice(2, 8);

export function titleFrom(text: string): string {
  const line = text.split("\n")[0].trim();
  return line.length > 60 ? line.slice(0, 57).trimEnd() + "\u2026" : line;
}

function summary(turn: Turn): string | null {
  if (turn.result?.items.length) {
    return "Recommended: " + turn.result.items.slice(0, 8).map((i) => i.title).join(", ");
  }
  if (turn.clarification) {
    return "Asked which one: " + turn.clarification.mentions.map((m) => m.title).join(", ");
  }
  return null;
}

export function buildHistory(turns: Turn[], excludeChainId?: string): HistoryMessage[] {
  const latest = new Map<string, Turn>();
  for (const t of turns) latest.set(t.chainId, t);
  return [...latest.values()]
    .filter((t) => t.chainId !== excludeChainId)
    .slice(-2)
    .flatMap((t) => {
      const reply = summary(t);
      const out: HistoryMessage[] = [{ role: "user", content: t.user }];
      if (reply) out.push({ role: "assistant", content: reply });
      return out;
    });
}

export const prune = (all: Conversation[]): Conversation[] => all.slice(0, MAX_CONVERSATIONS);

export function sanitize(value: unknown): Conversation[] {
  if (!Array.isArray(value)) return [];
  const valid = value.filter(
    (c): c is Conversation => !!c && typeof c.id === "string" && Array.isArray(c.turns),
  );
  return prune(valid).map((c) => ({
    ...c,
    turns: c.turns.map((t) => (t.running ? { ...t, running: false } : t)),
  }));
}

const safeStorage: StateStorage = {
  getItem: (name) => {
    try {
      return localStorage.getItem(name);
    } catch {
      return null;
    }
  },
  setItem: (name, value) => {
    try {
      localStorage.setItem(name, value);
    } catch {
    }
  },
  removeItem: (name) => {
    try {
      localStorage.removeItem(name);
    } catch {
    }
  },
};

interface PersistedState {
  lang: Lang;
  mode: ThemeMode;
  conversations: Conversation[];
  activeId: string | null;
}

interface Store extends PersistedState {
  busy: boolean;
  setLang: (lang: Lang) => void;
  setMode: (mode: ThemeMode) => void;
  newChat: () => void;
  select: (id: string) => void;
  remove: (id: string) => void;
  clearAll: () => void;
  send: (text: string) => Promise<void>;
  pick: (turnId: string, mentionTitle: string, candidate: ClarificationCandidate) => Promise<void>;
  retry: (turnId: string) => Promise<void>;
  stop: () => void;
}

let controller: AbortController | null = null;

export const selectTurns = (s: Store): Turn[] =>
  s.conversations.find((c) => c.id === s.activeId)?.turns ?? EMPTY_TURNS;

export const useStore = create<Store>()(
  persist(
    (set, get) => {
      async function run(text: string, continuation?: Continuation) {
        const message = text.trim();
        if (!message || get().busy) return;
        const state = get();
        const existing = state.conversations.find((c) => c.id === state.activeId);
        const convId = existing?.id ?? uid();
        const history = buildHistory(existing?.turns ?? [], continuation?.chainId);
        const turnId = uid();
        const turn: Turn = {
          id: turnId,
          chainId: continuation?.chainId ?? turnId,
          baseUser: continuation?.baseUser ?? message,
          clarificationNotes: continuation?.clarificationNotes ?? [],
          clarificationRound: continuation?.clarificationRound ?? 0,
          user: message,
          events: [],
          running: true,
        };
        const base: Conversation = existing ?? {
          id: convId,
          title: titleFrom(message),
          updatedAt: Date.now(),
          turns: [],
        };
        const updated: Conversation = {
          ...base,
          updatedAt: Date.now(),
          turns: [...base.turns, turn].slice(-MAX_TURNS),
        };
        set({
          activeId: convId,
          busy: true,
          conversations: prune([updated, ...state.conversations.filter((c) => c.id !== convId)]),
        });

        const patch = (fn: (t: Turn) => Turn) =>
          set((s) => ({
            conversations: s.conversations.map((c) =>
              c.id === convId
                ? { ...c, turns: c.turns.map((t) => (t.id === turnId ? fn(t) : t)) }
                : c,
            ),
          }));

        const ac = new AbortController();
        controller = ac;
        try {
          for await (const ev of streamRecommend(
            message,
            history,
            ac.signal,
            continuation?.clarificationRound ?? 0,
          )) {
            if (ev.event === "status") patch((t) => ({ ...t, events: [...t.events, ev.data] }));
            else if (ev.event === "result") patch((t) => ({ ...t, result: ev.data }));
            else if (ev.event === "clarification") patch((t) => ({ ...t, clarification: ev.data }));
            else if (ev.event === "error") patch((t) => ({ ...t, error: ev.data.code }));
          }
        } catch (e) {
          if (!(e instanceof DOMException && e.name === "AbortError")) {
            const code = e instanceof HttpError && e.status === 429 ? "rate_limited" : "network";
            patch((t) => ({ ...t, error: code }));
          }
        } finally {
          patch((t) => ({ ...t, running: false }));
          if (controller === ac) controller = null;
          set({ busy: false });
        }
      }

      const activeTurn = (id: string) =>
        selectTurns(get()).find((t) => t.id === id);

      return {
        lang: defaultLang(),
        mode: "system",
        conversations: [],
        activeId: null,
        busy: false,

        setLang: (lang) => set({ lang }),
        setMode: (mode) => set({ mode }),
        newChat: () => set({ activeId: null }),
        select: (id) => set({ activeId: id }),

        remove: (id) => {
          const conv = get().conversations.find((c) => c.id === id);
          if (conv?.turns.some((t) => t.running)) controller?.abort();
          set((s) => ({
            conversations: s.conversations.filter((c) => c.id !== id),
            activeId: s.activeId === id ? null : s.activeId,
          }));
        },

        clearAll: () => {
          controller?.abort();
          set({ conversations: [], activeId: null });
        },

        send: (text) => run(text),

        pick: async (turnId, mentionTitle, candidate) => {
          const turn = activeTurn(turnId);
          if (!turn || turn.clarificationContinued || get().busy) return;
          set((s) => ({
            conversations: s.conversations.map((c) => ({
              ...c,
              turns: c.turns.map((t) =>
                t.id === turnId ? { ...t, clarificationContinued: true } : t,
              ),
            })),
          }));
          const lang = get().lang;
          const medium = mediumName(lang, candidate.medium);
          const year = candidate.year ? `, ${candidate.year}` : "";
          const note =
            lang === "ru"
              ? `(под «${mentionTitle}» я имею в виду: ${candidate.title}${year}, ${medium})`
              : `(by "${mentionTitle}" I mean: ${candidate.title}${year}, ${medium})`;
          const clarificationNotes = [...turn.clarificationNotes, note];
          await run([turn.baseUser, ...clarificationNotes].join("\n"), {
            chainId: turn.chainId,
            baseUser: turn.baseUser,
            clarificationNotes,
            clarificationRound: turn.clarificationRound + 1,
          });
        },

        retry: async (turnId) => {
          const turn = activeTurn(turnId);
          if (!turn || get().busy) return;
          set((s) => ({
            conversations: s.conversations.map((c) =>
              c.id === s.activeId ? { ...c, turns: c.turns.filter((t) => t.id !== turnId) } : c,
            ),
          }));
          await run(turn.user, {
            chainId: turn.chainId,
            baseUser: turn.baseUser,
            clarificationNotes: turn.clarificationNotes,
            clarificationRound: turn.clarificationRound,
          });
        },

        stop: () => controller?.abort(),
      };
    },
    {
      name: STORAGE_KEY,
      version: 1,
      storage: createJSONStorage<PersistedState>(() => safeStorage),
      partialize: ({ lang, mode, conversations, activeId }) => ({
        lang,
        mode,
        conversations,
        activeId,
      }),
      merge: (persisted, current) => {
        const p = (persisted ?? {}) as Partial<PersistedState>;
        const conversations = sanitize(p.conversations);
        return {
          ...current,
          lang: p.lang === "ru" || p.lang === "en" ? p.lang : current.lang,
          mode: p.mode === "light" || p.mode === "dark" || p.mode === "system" ? p.mode : current.mode,
          conversations,
          activeId: conversations.some((c) => c.id === p.activeId) ? (p.activeId ?? null) : null,
        };
      },
    },
  ),
);
