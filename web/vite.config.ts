import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
  const root = import.meta.dirname + "/..";
  const env = loadEnv(mode, root, "");
  return {
    plugins: [react()],
    envDir: root,
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.VITE_API_PROXY_TARGET || "http://localhost:8000",
          changeOrigin: true,
        },
      },
    },
    test: { environment: "node" },
  };
});
