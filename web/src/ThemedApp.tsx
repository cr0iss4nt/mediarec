import { CssBaseline, ThemeProvider, useMediaQuery } from "@mui/material";
import { useMemo } from "react";
import App from "./App";
import { useStore } from "./store";
import { buildTheme } from "./theme";

export default function ThemedApp() {
  const mode = useStore((s) => s.mode);
  const prefersDark = useMediaQuery("(prefers-color-scheme: dark)");
  const resolved = mode === "system" ? (prefersDark ? "dark" : "light") : mode;
  const theme = useMemo(() => buildTheme(resolved), [resolved]);
  return (
    <ThemeProvider theme={theme}>
      <CssBaseline enableColorScheme />
      <App />
    </ThemeProvider>
  );
}
