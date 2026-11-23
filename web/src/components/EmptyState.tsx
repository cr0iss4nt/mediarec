import { Button, Stack, Typography } from "@mui/material";
import { EXAMPLES, ui } from "../i18n";
import { useStore } from "../store";

export default function EmptyState() {
  const lang = useStore((s) => s.lang);
  const busy = useStore((s) => s.busy);
  const send = useStore((s) => s.send);
  return (
    <Stack spacing={2.5} sx={{ py: { xs: 3, md: 8 }, maxWidth: 560 }}>
      <Typography variant="h5" component="h2">
        {ui(lang, "emptyTitle")}
      </Typography>
      <Typography color="text.secondary">{ui(lang, "emptyText")}</Typography>
      <Stack spacing={1}>
        <Typography variant="body2" color="text.secondary">
          {ui(lang, "emptyTry")}
        </Typography>
        {EXAMPLES[lang].map((example) => (
          <Button
            key={example}
            variant="outlined"
            disabled={busy}
            onClick={() => void send(example)}
            sx={{ justifyContent: "flex-start", textAlign: "left", textTransform: "none" }}
          >
            {example}
          </Button>
        ))}
      </Stack>
    </Stack>
  );
}
