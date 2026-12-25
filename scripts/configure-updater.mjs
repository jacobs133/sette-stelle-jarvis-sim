import fs from "node:fs";
import path from "node:path";

const DEFAULT_ENDPOINT =
  "https://github.com/jacobs133/sette-stelle-jarvis-sim/releases/latest/download/latest.json";

const configPath = path.resolve("src-tauri/tauri.conf.json");
const raw = fs.readFileSync(configPath, "utf8");
const config = JSON.parse(raw);

const pubkey = (process.env.TAURI_UPDATER_PUBLIC_KEY ?? "").trim();
const endpoint = (process.env.TAURI_UPDATER_ENDPOINT ?? DEFAULT_ENDPOINT).trim();
const hasPrivateKey = (process.env.TAURI_SIGNING_PRIVATE_KEY ?? "").trim().length > 0;

if (pubkey && !pubkey.startsWith("PLACEHOLDER_") && hasPrivateKey) {
  config.bundle = config.bundle ?? {};
  config.bundle.createUpdaterArtifacts = true;
  config.plugins = config.plugins ?? {};
  config.plugins.updater = {
    pubkey,
    endpoints: [endpoint],
    windows: {
      installMode: "passive",
    },
  };
  fs.writeFileSync(configPath, `${JSON.stringify(config, null, 2)}\n`, "utf8");
  console.log(`Tauri Updater abilitato (firma attiva) verso: ${endpoint}`);
} else {
  config.bundle = config.bundle ?? {};
  config.bundle.createUpdaterArtifacts = false;
  if (config.plugins && "updater" in config.plugins) {
    delete config.plugins.updater;
    if (Object.keys(config.plugins).length === 0) {
      delete config.plugins;
    }
  }
  fs.writeFileSync(configPath, `${JSON.stringify(config, null, 2)}\n`, "utf8");
  console.log(
    "Tauri Updater lasciato in modalità standby: configura TAURI_UPDATER_PUBLIC_KEY e TAURI_SIGNING_PRIVATE_KEY per abilitare le build firmate.",
  );
}
