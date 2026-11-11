import {
  Box,
  Button,
  Container,
  Link,
  Paper,
  Stack,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import { useCallback, useEffect, useRef, useState } from "react";
import { HttpError, fetchAttributions, streamRecommend } from "./api/recommend";
import Clarification from "./components/Clarification";
import ResultView from "./components/ResultView";
import StatusLog from "./components/StatusLog";
import { defaultLang, errorText, mediumName, statusText, ui } from "./i18n";
import type {
  ClarificationCandidate,
  ClarificationPayload,
  HistoryMessage,
  Lang,
  ResultPayload,
} from "./types";

interface Turn {
  id: number;
  chainId: number;
  baseUser: string;
  clarificationNotes: string[];
  clarificationRound: number;
  clarificationContinued?: boolean;
  user: string;
  lines: string[];
  running: boolean;
  result?: ResultPayload;
  clarification?: ClarificationPayload;
  error?: string;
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

export default function App() {
  const [lang, setLang] = useState<Lang>(defaultLang);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [attributions, setAttributions] = useState<{ source: string; text: string }[]>([]);
  const abort = useRef<AbortController | null>(null);
  const continuedClarificationIds = useRef(new Set<number>());
  const nextId = useRef(1);
  const bottom = useRef<HTMLDivElement>(null);
  const running = turns.some((t) => t.running);

  useEffect(() => {
    fetchAttributions().then(setAttributions).catch(() => undefined);
  }, []);
  useEffect(() => {
    bottom.current?.scrollIntoView({ behavior: "smooth" });
  }, [turns]);

  const update = useCallback((id: number, patch: (t: Turn) => Turn) => {
    setTurns((all) => all.map((t) => (t.id === id ? patch(t) : t)));
  }, []);

  const send = useCallback(
    async (
      message: string,
      continuation?: {
        chainId: number;
        baseUser: string;
        clarificationNotes: string[];
        clarificationRound: number;
      },
    ) => {
      const text = message.trim();
      if (!text || running) return;
      const latestByChain = new Map<number, Turn>();
      for (const turn of turns) latestByChain.set(turn.chainId, turn);
      const history: HistoryMessage[] = [...latestByChain.values()]
        .filter((t) => t.chainId !== continuation?.chainId)
        .slice(-2)
        .flatMap((t) => {
          const reply = summary(t);
          const out: HistoryMessage[] = [{ role: "user", content: t.user }];
          if (reply) out.push({ role: "assistant", content: reply });
          return out;
        });
      const id = nextId.current++;
      setTurns((all) => [
        ...all,
        {
          id,
          chainId: continuation?.chainId ?? id,
          baseUser: continuation?.baseUser ?? text,
          clarificationNotes: continuation?.clarificationNotes ?? [],
          clarificationRound: continuation?.clarificationRound ?? 0,
          user: text,
          lines: [],
          running: true,
        },
      ]);
      setInput("");
      const controller = new AbortController();
      abort.current = controller;
      try {
        for await (const ev of streamRecommend(
          text,
          history,
          controller.signal,
          continuation?.clarificationRound ?? 0,
        )) {
          if (ev.event === "status") {
            const line = statusText(lang, ev.data);
            update(id, (t) => ({ ...t, lines: [...t.lines, line] }));
          } else if (ev.event === "result") {
            update(id, (t) => ({ ...t, result: ev.data }));
          } else if (ev.event === "clarification") {
            update(id, (t) => ({ ...t, clarification: ev.data }));
          } else if (ev.event === "error") {
            update(id, (t) => ({ ...t, error: ev.data.code }));
          }
        }
      } catch (e) {
        if (!(e instanceof DOMException && e.name === "AbortError")) {
          const code = e instanceof HttpError && e.status === 429 ? "rate_limited" : "network";
          update(id, (t) => ({ ...t, error: code }));
        }
      } finally {
        update(id, (t) => ({ ...t, running: false }));
        abort.current = null;
      }
    },
    [lang, running, turns, update],
  );

  const pick = (turn: Turn) => (title: string, c: ClarificationCandidate) => {
    if (continuedClarificationIds.current.has(turn.id)) return;
    continuedClarificationIds.current.add(turn.id);
    update(turn.id, (t) => ({ ...t, clarificationContinued: true }));
    const medium = mediumName(lang, c.medium);
    const year = c.year ? `, ${c.year}` : "";
    const note =
      lang === "ru"
        ? `(под «${title}» я имею в виду: ${c.title}${year}, ${medium})`
        : `(by "${title}" I mean: ${c.title}${year}, ${medium})`;
    const clarificationNotes = [...turn.clarificationNotes, note];
    const message = [turn.baseUser, ...clarificationNotes].join("\n");
    void send(message, {
      chainId: turn.chainId,
      baseUser: turn.baseUser,
      clarificationNotes,
      clarificationRound: turn.clarificationRound + 1,
    });
  };

  return (
    <Container maxWidth="md" sx={{ py: 3, minHeight: "100vh", display: "flex", flexDirection: "column" }}>
      <Stack direction="row" sx={{ mb: 2, justifyContent: "space-between", alignItems: "center" }}>
        <Typography variant="h5" component="h1">
          {ui(lang, "title")}
        </Typography>
        <ToggleButtonGroup
          size="small"
          exclusive
          value={lang}
          onChange={(_, v: Lang | null) => v && setLang(v)}
        >
          <ToggleButton value="en">EN</ToggleButton>
          <ToggleButton value="ru">RU</ToggleButton>
        </ToggleButtonGroup>
      </Stack>

      <Stack spacing={2} sx={{ flexGrow: 1 }}>
        {turns.map((turn) => (
          <Stack key={turn.id} spacing={1}>
            <Paper variant="outlined" sx={{ p: 1.5, alignSelf: "flex-end", maxWidth: "85%", whiteSpace: "pre-wrap" }}>
              {turn.user}
            </Paper>
            <Paper variant="outlined" sx={{ p: 1.5 }}>
              <Stack spacing={1.5}>
                <StatusLog lines={turn.lines} running={turn.running} lang={lang} />
                {turn.clarification && !turn.clarificationContinued && (
                  <Clarification data={turn.clarification} lang={lang} onPick={pick(turn)} />
                )}
                {turn.result && <ResultView result={turn.result} lang={lang} />}
                {turn.error && <Typography color="error">{errorText(lang, turn.error)}</Typography>}
              </Stack>
            </Paper>
          </Stack>
        ))}
        <div ref={bottom} />
      </Stack>

      <Box sx={{ position: "sticky", bottom: 0, bgcolor: "background.default", pt: 1 }}>
        <Stack direction="row" spacing={1}>
          <TextField
            fullWidth
            multiline
            maxRows={4}
            size="small"
            value={input}
            placeholder={ui(lang, "placeholder")}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send(input);
              }
            }}
          />
          {running ? (
            <Button variant="outlined" onClick={() => abort.current?.abort()}>
              {ui(lang, "stop")}
            </Button>
          ) : (
            <Button variant="contained" onClick={() => void send(input)} disabled={!input.trim()}>
              {ui(lang, "send")}
            </Button>
          )}
        </Stack>
      </Box>

      {attributions.length > 0 && (
        <Box sx={{ mt: 3 }}>
          <Typography variant="caption" color="text.secondary">
            {ui(lang, "attributions")}:{" "}
            {attributions.map((a, i) => (
              <span key={a.source}>
                {i > 0 && " | "}
                {a.text}
              </span>
            ))}
          </Typography>
          <Typography variant="caption" sx={{ display: "block" }}>
            <Link href="/api/attributions">/api/attributions</Link>
          </Typography>
        </Box>
      )}
    </Container>
  );
}
