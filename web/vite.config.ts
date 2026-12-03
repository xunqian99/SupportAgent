import { defineConfig } from "vitest/config";
import react from "@vitejs/plugin-react";
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: { "/api": process.env.API_TARGET || "http://127.0.0.1:18100" },
  },
  test: { environment: "jsdom", setupFiles: ["./tests/setup.ts"] },
});
