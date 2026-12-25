import { isTauriDesktop, tauriPlatform } from "./tauri-platform";

/** Porte native future. Le capacità web sono dichiarate, non simulate. */
export interface PlatformPort {
  readonly kind: "web" | "tauri" | "mobile";
  readonly capabilities: {
    files: boolean;
    processes: boolean;
    secureStorage: boolean;
    microphone: boolean;
  };
  openAuthorizedFile(): Promise<void>;
}
export const webPlatform: PlatformPort = {
  kind: "web",
  capabilities: { files: false, processes: false, secureStorage: false, microphone: false },
  async openAuthorizedFile() {
    throw new Error("Accesso nativo ai file non implementato nel client web.");
  },
};
export function getActivePlatform(): PlatformPort {
  return isTauriDesktop() ? tauriPlatform : webPlatform;
}
