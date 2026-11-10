import { Box, CircularProgress, Collapse, Link, Stack, Typography } from "@mui/material";
import { useState } from "react";
import { ui } from "../i18n";
import type { Lang } from "../types";

interface Props {
  lines: string[];
  running: boolean;
  lang: Lang;
}

export default function StatusLog({ lines, running, lang }: Props) {
  const [open, setOpen] = useState(false);
  if (running) {
    return (
      <Stack spacing={0.5}>
        {lines.map((line, i) => (
          <Stack key={i} direction="row" spacing={1} sx={{ alignItems: "center" }}>
            {i === lines.length - 1 ? (
              <CircularProgress size={12} />
            ) : (
              <Box sx={{ width: 12 }} />
            )}
            <Typography variant="body2" color="text.secondary">
              {line}
            </Typography>
          </Stack>
        ))}
      </Stack>
    );
  }
  if (!lines.length) return null;
  return (
    <Box>
      <Link component="button" variant="caption" onClick={() => setOpen(!open)}>
        {ui(lang, "steps")} ({lines.length})
      </Link>
      <Collapse in={open}>
        <Stack spacing={0.25} sx={{ mt: 0.5 }}>
          {lines.map((line, i) => (
            <Typography key={i} variant="caption" color="text.secondary">
              {line}
            </Typography>
          ))}
        </Stack>
      </Collapse>
    </Box>
  );
}
