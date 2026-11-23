import {
  Box,
  Button,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  Stack,
  ToggleButton,
  ToggleButtonGroup,
  Typography,
} from "@mui/material";
import { ui } from "../i18n";
import { useStore } from "../store";
import type { Lang, ThemeMode } from "../types";

export default function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const lang = useStore((s) => s.lang);
  const mode = useStore((s) => s.mode);
  const conversations = useStore((s) => s.conversations);
  const activeId = useStore((s) => s.activeId);
  const setLang = useStore((s) => s.setLang);
  const setMode = useStore((s) => s.setMode);
  const newChat = useStore((s) => s.newChat);
  const select = useStore((s) => s.select);
  const remove = useStore((s) => s.remove);
  const clearAll = useStore((s) => s.clearAll);

  return (
    <Stack sx={{ height: "100%" }}>
      <Box sx={{ p: 2 }}>
        <Typography variant="subtitle1" component="h1" sx={{ fontWeight: 600, mb: 1.5 }}>
          {ui(lang, "title")}
        </Typography>
        <Button
          fullWidth
          variant="contained"
          onClick={() => {
            newChat();
            onNavigate?.();
          }}
        >
          {ui(lang, "newChat")}
        </Button>
      </Box>

      <Box component="nav" aria-label={ui(lang, "history")} sx={{ flexGrow: 1, overflowY: "auto" }}>
        {conversations.length === 0 ? (
          <Typography variant="body2" color="text.secondary" sx={{ px: 2 }}>
            {ui(lang, "noHistory")}
          </Typography>
        ) : (
          <List dense disablePadding>
            {conversations.map((c) => (
              <ListItem
                key={c.id}
                disablePadding
                secondaryAction={
                  <IconButton
                    edge="end"
                    size="small"
                    aria-label={`${ui(lang, "deleteChat")}: ${c.title}`}
                    onClick={() => remove(c.id)}
                  >
                    {"\u00d7"}
                  </IconButton>
                }
              >
                <ListItemButton
                  selected={c.id === activeId}
                  onClick={() => {
                    select(c.id);
                    onNavigate?.();
                  }}
                  sx={{ pr: 5 }}
                >
                  <ListItemText
                    primary={c.title}
                    slotProps={{ primary: { noWrap: true, title: c.title } }}
                  />
                </ListItemButton>
              </ListItem>
            ))}
          </List>
        )}
      </Box>

      <Stack spacing={1.5} sx={{ p: 2, borderTop: 1, borderColor: "divider" }}>
        <ToggleButtonGroup
          size="small"
          exclusive
          fullWidth
          value={lang}
          aria-label={ui(lang, "language")}
          onChange={(_, v: Lang | null) => v && setLang(v)}
        >
          <ToggleButton value="en">EN</ToggleButton>
          <ToggleButton value="ru">RU</ToggleButton>
        </ToggleButtonGroup>
        <ToggleButtonGroup
          size="small"
          exclusive
          fullWidth
          value={mode}
          aria-label={ui(lang, "theme")}
          onChange={(_, v: ThemeMode | null) => v && setMode(v)}
        >
          <ToggleButton value="system">{ui(lang, "themeSystem")}</ToggleButton>
          <ToggleButton value="light">{ui(lang, "themeLight")}</ToggleButton>
          <ToggleButton value="dark">{ui(lang, "themeDark")}</ToggleButton>
        </ToggleButtonGroup>
        <Button
          size="small"
          color="inherit"
          disabled={conversations.length === 0}
          onClick={() => {
            if (window.confirm(ui(lang, "clearConfirm"))) clearAll();
          }}
        >
          {ui(lang, "clearHistory")}
        </Button>
      </Stack>
    </Stack>
  );
}
