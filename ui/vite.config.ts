import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    // Its own folder, committed, so the app runs without Node. It holds only the build, so emptying it is safe.
    outDir: "../src/slimstore/web/ui_build",
    emptyOutDir: true,
  },
  server: {
    host: "127.0.0.1", // this laptop only, like the app itself
    proxy: {
      // changeOrigin: the app answers only to 127.0.0.1 and localhost
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
  },
});
