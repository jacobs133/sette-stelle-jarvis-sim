import { invoke } from "@tauri-apps/api/core";
import type { PlatformPort } from "./platform";

export type BackendLifecycleState = "starting" | "ready" | "restarting" | "error" | "stopped";

export interface OllamaStatus {
  available: boolean;
  endpoint: string;
  models: string[];
  error: string | null;
  checkedAt: string;
}

export interface DesktopRuntimeStatus {
  backendState: BackendLifecycleState;
  backendUrl: string;
  backendPort: number | null;
  backendPid: number | null;
  backendManaged: boolean;
  backendError: string | null;
  dataDir: string;
  ollama: OllamaStatus;
  appVersion: string;
  updaterReady: boolean;
}

export function isTauriDesktop(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

export async function getDesktopRuntimeStatus(): Promise<DesktopRuntimeStatus> {
  if (!isTauriDesktop()) {
    throw new Error("Runtime desktop Tauri non disponibile nel browser web.");
  }
  return invoke<DesktopRuntimeStatus>("get_runtime_status");
}

export async function restartDesktopBackend(): Promise<DesktopRuntimeStatus> {
  if (!isTauriDesktop()) {
    throw new Error("Riavvio backend locale disponibile solo nell’app desktop.");
  }
  return invoke<DesktopRuntimeStatus>("restart_backend");
}

export async function checkDesktopOllama(): Promise<OllamaStatus> {
  if (!isTauriDesktop()) {
    throw new Error("Verifica diretta di Ollama disponibile solo nell’app desktop.");
  }
  return invoke<OllamaStatus>("check_ollama");
}

export async function getDesktopDataDir(): Promise<string> {
  if (!isTauriDesktop()) {
    throw new Error("Cartella dati locale disponibile solo nell’app desktop.");
  }
  return invoke<string>("get_data_dir");
}

export const tauriPlatform: PlatformPort = {
  kind: "tauri",
  capabilities: {
    files: false,
    processes: true,
    secureStorage: false,
    microphone: false,
  },
  async openAuthorizedFile() {
    throw new Error("Apertura nativa file non ancora abilitata in questa versione.");
  },
};
