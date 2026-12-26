import { useCallback, useEffect, useRef, useState } from "react";
import { check, type Update } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";
import {
  getDesktopUpdaterPreferences,
  isTauriDesktop,
  prepareDesktopForUpdateInstall,
  saveDesktopUpdaterPreferences,
  type UpdaterPreferences,
} from "@/lib/jarvis/tauri-platform";

export type UpdaterStatus =
  | "idle"
  | "checking"
  | "up_to_date"
  | "available"
  | "downloading"
  | "ready_to_install"
  | "installing"
  | "not_configured"
  | "error";

export interface AppUpdaterState {
  status: UpdaterStatus;
  currentVersion: string;
  availableVersion: string | null;
  releaseNotes: string | null;
  releaseDate: string | null;
  downloadedBytes: number;
  totalBytes: number | null;
  progressPercent: number | null;
  message: string | null;
  error: string | null;
  lastCheckedAt: string | null;
  preferences: UpdaterPreferences;
  updaterReady: boolean;
}

const DEFAULT_PREFS: UpdaterPreferences = {
  autoCheckOnStart: true,
  autoInstall: false,
  checkIntervalHours: 6,
};

function extractRawError(err: unknown): string {
  if (typeof err === "string") return err.trim();
  if (err instanceof Error) return err.message.trim();
  if (err && typeof err === "object" && "message" in err) {
    const msg = (err as { message?: unknown }).message;
    if (typeof msg === "string") return msg.trim();
  }
  return "";
}

function formatUpdaterError(err: unknown, fallback: string): string {
  const raw = extractRawError(err);
  if (!raw) return fallback;
  const lower = raw.toLowerCase();
  if (
    lower.includes("404") ||
    lower.includes("could not fetch a valid release json") ||
    lower.includes("status code 404")
  ) {
    return "Manifest degli aggiornamenti (latest.json) non trovato su GitHub Releases. Verifica che il repository sia pubblico e che la release contenga latest.json.";
  }
  if (
    lower.includes("error sending request") ||
    lower.includes("failed to connect") ||
    lower.includes("timed out") ||
    lower.includes("dns") ||
    lower.includes("network")
  ) {
    return `Connessione a GitHub Releases non riuscita (${raw}).`;
  }
  if (lower.includes("signature") || lower.includes("minisign") || lower.includes("pubkey")) {
    return `Verifica firma aggiornamento non riuscita (${raw}).`;
  }
  return raw;
}

export function useAppUpdater(currentVersion: string, updaterReady: boolean, desktopLoaded = true) {
  const [state, setState] = useState<AppUpdaterState>({
    status: "idle",
    currentVersion,
    availableVersion: null,
    releaseNotes: null,
    releaseDate: null,
    downloadedBytes: 0,
    totalBytes: null,
    progressPercent: null,
    message: null,
    error: null,
    lastCheckedAt: null,
    preferences: DEFAULT_PREFS,
    updaterReady,
  });

  const [prefsLoaded, setPrefsLoaded] = useState(!isTauriDesktop());
  const pendingUpdateRef = useRef<Update | null>(null);
  const autoCheckedRef = useRef(false);
  const prefsRef = useRef<UpdaterPreferences>(DEFAULT_PREFS);
  prefsRef.current = state.preferences;

  useEffect(() => {
    setState((prev) => ({ ...prev, currentVersion, updaterReady }));
  }, [currentVersion, updaterReady]);

  useEffect(() => {
    if (!isTauriDesktop()) return;
    let cancelled = false;
    void getDesktopUpdaterPreferences()
      .then((prefs) => {
        if (!cancelled) {
          setState((prev) => ({ ...prev, preferences: prefs }));
        }
      })
      .catch(() => {
        /* Usa default sicuri se il file non esiste ancora */
      })
      .finally(() => {
        if (!cancelled) setPrefsLoaded(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const installUpdate = useCallback(async () => {
    const update = pendingUpdateRef.current;
    if (!update) return;
    setState((prev) => ({
      ...prev,
      status: "installing",
      message: "Arresto sicuro del backend locale e installazione dell’aggiornamento…",
      error: null,
    }));
    try {
      await prepareDesktopForUpdateInstall();
      await update.install();
      await relaunch();
    } catch (err) {
      setState((prev) => ({
        ...prev,
        status: "error",
        error: formatUpdaterError(err, "Installazione dell’aggiornamento non riuscita. Riprova."),
      }));
    }
  }, []);

  const downloadUpdate = useCallback(
    async (installAfter = false) => {
      const update = pendingUpdateRef.current;
      if (!update) return;
      setState((prev) => ({
        ...prev,
        status: "downloading",
        downloadedBytes: 0,
        totalBytes: null,
        progressPercent: 0,
        message: `Download aggiornamento v${update.version} in corso…`,
        error: null,
      }));
      let downloaded = 0;
      let total: number | null = null;
      try {
        await update.download((event) => {
          if (event.event === "Started") {
            total = event.data.contentLength ?? null;
            setState((prev) => ({
              ...prev,
              totalBytes: total,
              progressPercent: total ? 0 : null,
            }));
          } else if (event.event === "Progress") {
            downloaded += event.data.chunkLength;
            const percent =
              total && total > 0 ? Math.min(100, Math.round((downloaded / total) * 100)) : null;
            setState((prev) => ({
              ...prev,
              downloadedBytes: downloaded,
              totalBytes: total,
              progressPercent: percent,
            }));
          } else if (event.event === "Finished") {
            setState((prev) => ({
              ...prev,
              downloadedBytes: total ?? downloaded,
              progressPercent: 100,
            }));
          }
        });

        setState((prev) => ({
          ...prev,
          status: "ready_to_install",
          progressPercent: 100,
          message: `Aggiornamento v${update.version} scaricato e verificato. Pronto per l’installazione.`,
        }));

        if (installAfter) {
          await installUpdate();
        }
      } catch (err) {
        setState((prev) => ({
          ...prev,
          status: "error",
          error: formatUpdaterError(
            err,
            "Download dell’aggiornamento interrotto. Verifica la connessione e riprova.",
          ),
        }));
      }
    },
    [installUpdate],
  );

  const checkForUpdates = useCallback(
    async (options: { silentIfUpToDate?: boolean } = {}) => {
      if (!isTauriDesktop()) return;
      if (!updaterReady) {
        setState((prev) => ({
          ...prev,
          status: "not_configured",
          lastCheckedAt: new Date().toISOString(),
          message:
            "Sistema di aggiornamento pronto ma chiave di firma pubblica non ancora incorporata in questa build.",
          error: null,
        }));
        return;
      }

      setState((prev) => ({
        ...prev,
        status: "checking",
        message: "Controllo aggiornamenti su GitHub Releases…",
        error: null,
      }));

      try {
        const update = await check();
        const checkedAt = new Date().toISOString();
        if (update) {
          pendingUpdateRef.current = update;
          setState((prev) => ({
            ...prev,
            status: "available",
            availableVersion: update.version,
            releaseNotes: update.body ?? null,
            releaseDate: update.date ?? null,
            lastCheckedAt: checkedAt,
            message: `È disponibile JARVIS v${update.version}.`,
            error: null,
          }));
          if (prefsRef.current.autoInstall) {
            await downloadUpdate(false);
          }
        } else {
          pendingUpdateRef.current = null;
          setState((prev) => ({
            ...prev,
            status: "up_to_date",
            availableVersion: null,
            releaseNotes: null,
            releaseDate: null,
            lastCheckedAt: checkedAt,
            message: options.silentIfUpToDate ? null : `JARVIS v${currentVersion} è aggiornato.`,
            error: null,
          }));
        }
      } catch (err) {
        setState((prev) => ({
          ...prev,
          status: "error",
          lastCheckedAt: new Date().toISOString(),
          error: formatUpdaterError(err, "Impossibile verificare la presenza di aggiornamenti."),
        }));
      }
    },
    [currentVersion, downloadUpdate, updaterReady],
  );

  const updatePreferences = useCallback(async (patch: Partial<UpdaterPreferences>) => {
    const next: UpdaterPreferences = { ...prefsRef.current, ...patch };
    setState((prev) => ({ ...prev, preferences: next }));
    await saveDesktopUpdaterPreferences(next);
  }, []);

  // Controllo immediato all'avvio dell'app desktop (solo dopo aver caricato stato runtime e preferenze).
  useEffect(() => {
    if (!isTauriDesktop() || autoCheckedRef.current) return;
    if (!desktopLoaded || !prefsLoaded) return;
    if (!state.preferences.autoCheckOnStart) return;
    autoCheckedRef.current = true;
    void checkForUpdates({ silentIfUpToDate: false });
  }, [checkForUpdates, desktopLoaded, prefsLoaded, state.preferences.autoCheckOnStart]);

  // Controlli periodici in background mentre l'applicazione resta aperta.
  useEffect(() => {
    if (!isTauriDesktop() || !updaterReady) return;
    const ms = Math.max(1, state.preferences.checkIntervalHours) * 60 * 60 * 1000;
    const timer = setInterval(() => {
      void checkForUpdates({ silentIfUpToDate: true });
    }, ms);
    return () => clearInterval(timer);
  }, [checkForUpdates, state.preferences.checkIntervalHours, updaterReady]);

  const dismissMessage = useCallback(() => {
    setState((prev) => ({ ...prev, message: null, error: null }));
  }, []);

  return {
    updater: state,
    checkForUpdates,
    downloadUpdate,
    installUpdate,
    updatePreferences,
    dismissMessage,
  };
}
