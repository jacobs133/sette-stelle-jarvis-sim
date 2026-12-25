// Post-build helper per Tauri 2 + TanStack Start SPA.
// TanStack Start in modalità SPA genera _shell.html invece di index.html:
// WebView2 richiede index.html come entry point statico in dist/client.
import { copyFileSync, existsSync, mkdirSync, cpSync } from "node:fs";
import { resolve } from "node:path";

const root = process.cwd();
const candidates = [resolve(root, "dist/client"), resolve(root, ".output/public")];

const sourceDir = candidates.find((dir) => existsSync(dir));
if (!sourceDir) {
  console.error(
    "Errore: nessuna directory di output statico trovata (atteso dist/client o .output/public).",
  );
  process.exit(1);
}

const targetDir = resolve(root, "dist/client");
if (sourceDir !== targetDir) {
  mkdirSync(targetDir, { recursive: true });
  cpSync(sourceDir, targetDir, { recursive: true });
}

const indexHtml = resolve(targetDir, "index.html");
const shellHtml = resolve(targetDir, "_shell.html");

if (!existsSync(indexHtml)) {
  if (!existsSync(shellHtml)) {
    console.error(
      `Errore: né index.html né _shell.html trovati in ${targetDir}. Verifica la modalità SPA di TanStack Start.`,
    );
    process.exit(1);
  }
  copyFileSync(shellHtml, indexHtml);
  console.log("Preparato dist/client/index.html da _shell.html.");
} else {
  console.log("dist/client/index.html già presente.");
}
