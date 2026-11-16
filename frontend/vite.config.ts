import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// The dev server proxies the API, so the browser sees one origin and no CORS setup is needed.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "DEVLENS_");
  return {
    plugins: [react()],
    server: {
      port: 5173,
      // /mcp is DevLens's MCP server for AI tools; proxied too, so the URL shown in Profile works.
      proxy: {
        "/api": env.DEVLENS_API_URL || "http://127.0.0.1:8000",
        "/mcp": env.DEVLENS_API_URL || "http://127.0.0.1:8000",
      },
    },
  };
});
