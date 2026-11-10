import { Button, Stack, Typography } from "@mui/material";
import { mediumName, ui } from "../i18n";
import type { ClarificationCandidate, ClarificationPayload, Lang } from "../types";

interface Props {
  data: ClarificationPayload;
  lang: Lang;
  onPick: (mentionTitle: string, candidate: ClarificationCandidate) => void;
}

export default function Clarification({ data, lang, onPick }: Props) {
  return (
    <Stack spacing={1.5}>
      <Typography>{ui(lang, "ambiguous")}</Typography>
      {data.mentions.map((m) => (
        <Stack key={m.title} spacing={0.5}>
          <Typography variant="subtitle2">{m.title}</Typography>
          <Stack direction="row" sx={{ flexWrap: "wrap", gap: 1 }}>
            {m.candidates.map((c) => (
              <Button key={c.id} variant="outlined" size="small" onClick={() => onPick(m.title, c)}>
                {c.title}
                {c.year ? ` (${c.year})` : ""} · {mediumName(lang, c.medium)}
                {c.creators.length ? ` · ${c.creators[0]}` : ""}
              </Button>
            ))}
          </Stack>
        </Stack>
      ))}
    </Stack>
  );
}
