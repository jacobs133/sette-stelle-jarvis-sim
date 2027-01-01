import fs from "node:fs";
import path from "node:path";

const rawVersion = (process.argv[2] ?? "").trim().replace(/^v/, "");
if (!/^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$/.test(rawVersion)) {
  console.error("Uso: node scripts/bump-version.mjs <versione-semver> (es. 0.2.1)");
  process.exit(1);
}

function updateJson(relPath) {
  const file = path.resolve(relPath);
  const data = JSON.parse(fs.readFileSync(file, "utf8"));
  data.version = rawVersion;
  fs.writeFileSync(file, `${JSON.stringify(data, null, 2)}\n`, "utf8");
  console.log(`Aggiornato ${relPath} -> ${rawVersion}`);
}

function updateRegex(relPath, regex, replacement) {
  const file = path.resolve(relPath);
  const text = fs.readFileSync(file, "utf8");
  if (!regex.test(text)) {
    throw new Error(`Pattern versione non trovato in ${relPath}`);
  }
  fs.writeFileSync(file, text.replace(regex, replacement), "utf8");
  console.log(`Aggiornato ${relPath} -> ${rawVersion}`);
}

updateJson("package.json");
updateJson("src-tauri/tauri.conf.json");
updateRegex("src-tauri/Cargo.toml", /^version = "[^"]+"/m, `version = "${rawVersion}"`);
updateRegex("backend/pyproject.toml", /^version = "[^"]+"/m, `version = "${rawVersion}"`);
updateRegex("backend/app/__init__.py", /^__version__ = "[^"]+"/m, `__version__ = "${rawVersion}"`);
updateRegex(
  "src/lib/jarvis/version.ts",
  /^export const JARVIS_APP_VERSION = "[^"]+";/m,
  `export const JARVIS_APP_VERSION = "${rawVersion}";`,
);

console.log(`Versione coerente impostata ovunque su v${rawVersion}.`);
