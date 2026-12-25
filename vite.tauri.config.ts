// Configurazione Vite dedicata alla build desktop SPA per Tauri 2.
// Non sostituisce vite.config.ts né vite.standalone.config.ts (build web SSR invariate).
import { defineConfig } from "vite";
import { tanstackStart } from "@tanstack/react-start/plugin/vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import tsconfigPaths from "vite-tsconfig-paths";

export default defineConfig({
  base: "/",
  clearScreen: false,
  envPrefix: ["VITE_", "TAURI_ENV_"],
  plugins: [
    tailwindcss(),
    tsconfigPaths(),
    tanstackStart({
      spa: {
        enabled: true,
      },
      server: { entry: "server" },
    }),
    react(),
  ],
  server: {
    port: 3000,
    host: "127.0.0.1",
    strictPort: true,
  },
  build: {
    target: "es2022",
    outDir: "dist",
  },
});
