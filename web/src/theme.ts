import { createTheme } from "@mui/material";

export function buildTheme(mode: "light" | "dark") {
  const dark = mode === "dark";
  return createTheme({
    palette: {
      mode,
      primary: { main: dark ? "#86cbc6" : "#2b6a6c" },
      background: dark
        ? { default: "#0f1416", paper: "#161d20" }
        : { default: "#f4f6f6", paper: "#ffffff" },
    },
    shape: { borderRadius: 8 },
    typography: {
      fontFamily:
        'system-ui, -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif',
      h5: { fontWeight: 600, letterSpacing: "-0.01em" },
    },
    components: {
      MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } },
    },
  });
}
