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
  backendInstanceId?: string | null;
  backendRestartCount?: number;
  backendAuthRequired?: boolean;
  backendError: string | null;
  dataDir: string;
  ollama: OllamaStatus;
  appVersion: string;
  updaterReady: boolean;
}

export interface DesktopBackendConnection {
  url: string;
  sessionToken: string;
  instanceId: string;
  state: BackendLifecycleState;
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

export async function getDesktopBackendConnection(): Promise<DesktopBackendConnection> {
  if (!isTauriDesktop()) {
    throw new Error("Credenziali di sessione desktop disponibili solo nell’app Tauri.");
  }
  return invoke<DesktopBackendConnection>("get_backend_connection");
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

export interface UpdaterPreferences {
  autoCheckOnStart: boolean;
  autoInstall: boolean;
  checkIntervalHours: number;
}

export async function getDesktopDataDir(): Promise<string> {
  if (!isTauriDesktop()) {
    throw new Error("Cartella dati locale disponibile solo nell’app desktop.");
  }
  return invoke<string>("get_data_dir");
}

export async function getDesktopUpdaterPreferences(): Promise<UpdaterPreferences> {
  if (!isTauriDesktop()) {
    return { autoCheckOnStart: true, autoInstall: false, checkIntervalHours: 6 };
  }
  return invoke<UpdaterPreferences>("get_updater_preferences");
}

export async function saveDesktopUpdaterPreferences(
  prefs: UpdaterPreferences,
): Promise<UpdaterPreferences> {
  if (!isTauriDesktop()) return prefs;
  return invoke<UpdaterPreferences>("save_updater_preferences", { prefs });
}

export async function prepareDesktopForUpdateInstall(): Promise<void> {
  if (!isTauriDesktop()) return;
  await invoke("prepare_for_update_install");
}

export const tauriPlatform: PlatformPort = {
  kind: "tauri",
  capabilities: {
    files: false,
    processes: true,
    secureStorage: false,
    microphone: true,
  },
  async openAuthorizedFile() {
    throw new Error("Apertura nativa file non ancora abilitata in questa versione.");
  },
};
