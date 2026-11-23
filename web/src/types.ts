export type Lang = "en" | "ru";

export interface StatusEvent {
  stage: string;
  code: string;
  params?: Record<string, unknown>;
}

export interface ResultItem {
  id: number;
  medium: string;
  item_type: string;
  title: string;
  year: number | null;
  creators: string[];
  cover_url: string | null;
  source_url: string | null;
  attribution: string | null;
  reason: string;
}

export interface Unresolved {
  title: string;
  kind: string;
  reason: string;
}

export interface LookedUp {
  title: string;
  medium: string;
  source: string;
  source_url: string;
  attribution: string;
}

export interface ResultPayload {
  items: ResultItem[];
  unresolved: Unresolved[];
  looked_up: LookedUp[];
  trace_id: string;
}

export interface ClarificationCandidate {
  id: number;
  title: string;
  medium: string;
  item_type: string;
  year: number | null;
  creators: string[];
}

export interface ClarificationPayload {
  mentions: { title: string; candidates: ClarificationCandidate[] }[];
  trace_id: string;
}

export interface ErrorPayload {
  code: string;
  trace_id?: string;
}

export type ServerEvent =
  | { event: "status"; data: StatusEvent }
  | { event: "result"; data: ResultPayload }
  | { event: "clarification"; data: ClarificationPayload }
  | { event: "error"; data: ErrorPayload };

export interface HistoryMessage {
  role: "user" | "assistant";
  content: string;
}

export type ThemeMode = "system" | "light" | "dark";

export interface Turn {
  id: string;
  chainId: string;
  baseUser: string;
  clarificationNotes: string[];
  clarificationRound: number;
  clarificationContinued?: boolean;
  user: string;
  events: StatusEvent[];
  running: boolean;
  result?: ResultPayload;
  clarification?: ClarificationPayload;
  error?: string;
}

export interface Conversation {
  id: string;
  title: string;
  updatedAt: number;
  turns: Turn[];
}

export interface Continuation {
  chainId: string;
  baseUser: string;
  clarificationNotes: string[];
  clarificationRound: number;
}
