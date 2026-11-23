import { Box, Button, Container, Drawer, Link, Stack, Typography, useMediaQuery, useTheme } from "@mui/material";
import { useEffect, useRef, useState } from "react";
import { fetchAttributions } from "./api/recommend";
import Composer from "./components/Composer";
import EmptyState from "./components/EmptyState";
import Sidebar from "./components/Sidebar";
import TurnView from "./components/TurnView";
import { ui } from "./i18n";
import { selectTurns, useStore } from "./store";

const SIDEBAR_WIDTH = 280;

export default function App() {
  const theme = useTheme();
  const desktop = useMediaQuery(theme.breakpoints.up("md"));
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [attributions, setAttributions] = useState<{ source: string; text: string }[]>([]);
  const lang = useStore((s) => s.lang);
  const turns = useStore(selectTurns);
  const newChat = useStore((s) => s.newChat);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    document.documentElement.lang = lang;
    document.title = ui(lang, "title");
  }, [lang]);

  useEffect(() => {
    fetchAttributions().then(setAttributions).catch(() => undefined);
  }, []);

  useEffect(() => {
    if (turns.length) bottom.current?.scrollIntoView?.({ behavior: "smooth", block: "end" });
  }, [turns]);

  return (
    <Box sx={{ display: "flex", height: "100dvh" }}>
      {desktop ? (
        <Box
          component="aside"
          sx={{ width: SIDEBAR_WIDTH, flexShrink: 0, borderRight: 1, borderColor: "divider", bgcolor: "background.paper" }}
        >
          <Sidebar />
        </Box>
      ) : (
        <Drawer
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          slotProps={{ paper: { sx: { width: SIDEBAR_WIDTH } } }}
        >
          <Sidebar onNavigate={() => setDrawerOpen(false)} />
        </Drawer>
      )}

      <Box sx={{ display: "flex", flexDirection: "column", flexGrow: 1, minWidth: 0 }}>
        {!desktop && (
          <Stack
            direction="row"
            sx={{ px: 1, py: 0.5, justifyContent: "space-between", borderBottom: 1, borderColor: "divider" }}
          >
            <Button color="inherit" onClick={() => setDrawerOpen(true)}>
              {ui(lang, "menu")}
            </Button>
            <Button color="inherit" onClick={newChat}>
              {ui(lang, "newChat")}
            </Button>
          </Stack>
        )}

        <Box component="main" sx={{ flexGrow: 1, overflowY: "auto" }}>
          <Container maxWidth="md" sx={{ py: 3 }}>
            {turns.length === 0 ? (
              <EmptyState />
            ) : (
              <Stack spacing={2}>
                {turns.map((turn, i) => (
                  <TurnView key={turn.id} turn={turn} lang={lang} isLast={i === turns.length - 1} />
                ))}
              </Stack>
            )}

            {attributions.length > 0 && (
              <Box sx={{ mt: 4 }}>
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
            <div ref={bottom} />
          </Container>
        </Box>

        <Composer />
      </Box>
    </Box>
  );
}
