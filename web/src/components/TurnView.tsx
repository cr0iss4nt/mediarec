import { Button, Paper, Stack, Typography } from "@mui/material";
import { errorText, ui } from "../i18n";
import { useStore } from "../store";
import type { Lang, Turn } from "../types";
import Clarification from "./Clarification";
import ResultView from "./ResultView";
import StatusLog from "./StatusLog";

interface Props {
  turn: Turn;
  lang: Lang;
  isLast: boolean;
}

export default function TurnView({ turn, lang, isLast }: Props) {
  const busy = useStore((s) => s.busy);
  const pick = useStore((s) => s.pick);
  const retry = useStore((s) => s.retry);
  const finished = !turn.running;
  const hasOutcome = !!(turn.result || turn.clarification);
  const failed = finished && !hasOutcome;

  return (
    <Stack spacing={1}>
      <Paper
        variant="outlined"
        sx={{ p: 1.5, alignSelf: "flex-end", maxWidth: "85%", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}
      >
        {turn.user}
      </Paper>
      <Paper variant="outlined" sx={{ p: 1.5 }}>
        <Stack spacing={1.5}>
          <StatusLog events={turn.events} running={turn.running} lang={lang} />
          {turn.clarification && !turn.clarificationContinued && (
            <Clarification
              data={turn.clarification}
              lang={lang}
              onPick={(title, c) => void pick(turn.id, title, c)}
            />
          )}
          {turn.result && <ResultView result={turn.result} lang={lang} />}
          {turn.error && (
            <Typography color="error" role="alert">
              {errorText(lang, turn.error)}
            </Typography>
          )}
          {failed && !turn.error && (
            <Typography color="text.secondary">{ui(lang, "stopped")}</Typography>
          )}
          {failed && isLast && (
            <Button
              size="small"
              variant="outlined"
              sx={{ alignSelf: "flex-start" }}
              disabled={busy}
              onClick={() => void retry(turn.id)}
            >
              {ui(lang, "retry")}
            </Button>
          )}
        </Stack>
      </Paper>
    </Stack>
  );
}
