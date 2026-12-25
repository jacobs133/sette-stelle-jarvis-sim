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
const requireSigning = (process.env.REQUIRE_UPDATER_SIGNING ?? "").toLowerCase() === "true";

function isValidEndpoint(url) {
  return url.startsWith("https://") && url.endsWith(".json");
}

function isValidPubkey(value) {
  if (!value || value.startsWith("PLACEHOLDER_")) return false;
  // La chiave pubblica minisign Tauri (base64) è sempre almeno ~40 caratteri senza spazi interni.
  return value.length >= 40 && !/\s/.test(value);
}

const pubkeyOk = isValidPubkey(pubkey);
const endpointOk = isValidEndpoint(endpoint);

if (pubkeyOk && hasPrivateKey && endpointOk) {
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
  console.log(`OK: Tauri Updater abilitato (createUpdaterArtifacts=true).`);
  console.log(`OK: Endpoint manifest: ${endpoint}`);
  console.log(`OK: Chiave pubblica incorporata (lunghezza ${pubkey.length} caratteri).`);
} else {
  const missing = [];
  if (!hasPrivateKey) missing.push("TAURI_SIGNING_PRIVATE_KEY");
  if (!pubkeyOk) missing.push("TAURI_UPDATER_PUBLIC_KEY (chiave pubblica minisign base64 valida)");
  if (!endpointOk) missing.push("TAURI_UPDATER_ENDPOINT (URL https://...json)");

  if (requireSigning) {
    console.error(
      `ERRORE: Release firmata richiesta ma configurazione incompleta. Mancano o non sono validi: ${missing.join(", ")}.`,
    );
    console.error(
      "Impossibile pubblicare una release tag v* senza firma Tauri Updater (le future release non potrebbero aggiornarsi automaticamente).",
    );
    process.exit(1);
  }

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
    `Build manuale in modalità standby (updater non firmato). Mancano: ${missing.join(", ")}.`,
  );
}
