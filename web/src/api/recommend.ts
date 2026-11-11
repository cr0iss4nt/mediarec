import type { HistoryMessage, ServerEvent } from "../types";
import { parseSSE } from "./sse";

const BASE = import.meta.env.VITE_API_BASE_URL ?? "";
const EVENTS = new Set(["status", "result", "clarification", "error"]);

export class HttpError extends Error {
  constructor(public status: number) {
    super(`HTTP ${status}`);
  }
}

export async function* streamRecommend(
  message: string,
  history: HistoryMessage[],
  signal: AbortSignal,
  clarificationRound = 0,
): AsyncGenerator<ServerEvent> {
  const res = await fetch(`${BASE}/api/recommend`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ message, history, clarification_round: clarificationRound }),
    signal,
  });
  if (!res.ok || !res.body) throw new HttpError(res.status);
  for await (const raw of parseSSE(res.body)) {
    if (!EVENTS.has(raw.event)) continue;
    yield { event: raw.event, data: JSON.parse(raw.data) } as ServerEvent;
  }
}

export async function fetchAttributions(): Promise<{ source: string; text: string }[]> {
  const res = await fetch(`${BASE}/api/attributions`);
  if (!res.ok) return [];
  return res.json();
}
