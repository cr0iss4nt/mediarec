import { Box, Button, Stack, TextField } from "@mui/material";
import { useState } from "react";
import { ui } from "../i18n";
import { useStore } from "../store";

export default function Composer() {
  const lang = useStore((s) => s.lang);
  const busy = useStore((s) => s.busy);
  const send = useStore((s) => s.send);
  const stop = useStore((s) => s.stop);
  const [text, setText] = useState("");

  const submit = () => {
    const value = text.trim();
    if (!value || busy) return;
    setText("");
    void send(value);
  };

  return (
    <Box sx={{ px: 2, pb: 2, pt: 1, bgcolor: "background.default" }}>
      <Stack direction="row" spacing={1} sx={{ maxWidth: "md", mx: "auto" }}>
        <TextField
          fullWidth
          multiline
          maxRows={4}
          size="small"
          value={text}
          placeholder={ui(lang, "placeholder")}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          slotProps={{ htmlInput: { "aria-label": ui(lang, "placeholder") } }}
        />
        {busy ? (
          <Button variant="outlined" onClick={stop}>
            {ui(lang, "stop")}
          </Button>
        ) : (
          <Button variant="contained" onClick={submit} disabled={!text.trim()}>
            {ui(lang, "send")}
          </Button>
        )}
      </Stack>
    </Box>
  );
}
