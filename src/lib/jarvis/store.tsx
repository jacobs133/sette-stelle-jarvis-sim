import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { defaultSettings, HttpAdapter } from "./api";
import { memories as initialMemories, tasks as initialTasks } from "./demo";
import {
  initialBackendStatus,
  type ChatStreamMeta,
  type Memory,
  type Task,
  type Settings,
  type CoreState,
  type HealthStatus,
} from "./contracts";
import {
  checkDesktopOllama,
  getDesktopBackendConnection,
  getDesktopRuntimeStatus,
  isTauriDesktop,
  restartDesktopBackend,
  type DesktopRuntimeStatus,
} from "./tauri-platform";
import { clearBackendSession, getBackendSessionInfo, setBackendSession } from "./session";
import { connectJarvisEvents, type JarvisEventPayload } from "./events-api";
import { useAppUpdater } from "@/hooks/use-app-updater";
export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  time: string;
  modelMeta?: ChatStreamMeta | undefined;
}
export interface Conversation {
  id: string;
  title: string;
  messages: Message[];
}
function useJarvisState() {
  const [memories, setMemories] = useState<Memory[]>(initialMemories);
  const [tasks, setTasks] = useState<Task[]>(initialTasks);
  const [settings, setSettings] = useState<Settings>(defaultSettings);
  const [settingsLoaded, setSettingsLoaded] = useState(false);
  const [settingsPersisted, setSettingsPersisted] = useState(false);
  const [settingsPath, setSettingsPath] = useState<string | null>(null);
  const [settingsError, setSettingsError] = useState<string | null>(null);
  const [corruptBackupPath, setCorruptBackupPath] = useState<string | null>(null);
  const [conversations, setConversations] = useState<Conversation[]>([
    { id: "initial", title: "Nuova conversazione", messages: [] },
  ]);
  const [activeConversation, setActiveConversation] = useState("initial");
  const [core, setCore] = useState<CoreState>("inattivo");
  const [backendStatus, setBackendStatus] = useState<HealthStatus>(initialBackendStatus);
  const [desktopStatus, setDesktopStatus] = useState<DesktopRuntimeStatus | null>(null);
  const [backendSessionReady, setBackendSessionReady] = useState(false);
  const [eventsConnected, setEventsConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<JarvisEventPayload | null>(null);
  const [pollNonce, setPollNonce] = useState(0);

  const loadSettingsFromBackend = useCallback(async (endpoint: string) => {
    try {
      const adapter = new HttpAdapter(endpoint);
      const snap = await adapter.settingsSnapshot();
      setSettings((prev) => ({
        ...prev,
        ...snap.values,
        endpoint: snap.values.endpoint ?? endpoint,
        adapter: "http",
      }));
      setSettingsPersisted(snap.persisted);
      setSettingsPath(snap.settingsPath);
      setSettingsError(snap.lastError);
      setCorruptBackupPath(snap.corruptBackupPath);
      setSettingsLoaded(true);
      return snap;
    } catch (error) {
      setSettingsPersisted(false);
      setSettingsError(
        error instanceof Error
          ? error.message
          : "Impossibile caricare le impostazioni salvate dal backend locale.",
      );
      setSettingsLoaded(true);
      return null;
    }
  }, []);

  const persistSettingsPatch = useCallback(
    async (
      patch: Partial<Settings>,
      targetEndpoint?: string,
      forceHttp?: boolean,
    ): Promise<boolean> => {
      const endpoint = targetEndpoint ?? settings.endpoint;
      const shouldPersist =
        forceHttp ?? (settings.adapter === "http" && !settings.offline && patch.offline !== true);
      if (!shouldPersist) {
        setSettings((prev) => ({ ...prev, ...patch }));
        return true;
      }
      setSettings((prev) => ({ ...prev, ...patch }));
      try {
        const adapter = new HttpAdapter(endpoint);
        const snap = await adapter.saveSettingsSnapshot(patch);
        setSettingsPersisted(snap.persisted);
        setSettingsPath(snap.settingsPath);
        setSettingsError(snap.lastError);
        setCorruptBackupPath(snap.corruptBackupPath);
        if (snap.lastError) return false;
        return snap.persisted;
      } catch (error) {
        setSettingsPersisted(false);
        setSettingsError(
          error instanceof Error ? error.message : "Impossibile salvare le impostazioni su disco.",
        );
        return false;
      }
    },
    [settings.adapter, settings.endpoint, settings.offline],
  );

  const saveAllSettings = useCallback(
    async (next: Settings): Promise<{ persisted: boolean; error: string | null }> => {
      const normalized: Settings = {
        ...next,
        internet: next.offline ? false : next.internet,
      };
      setSettings(normalized);
      if (normalized.adapter !== "http" || normalized.offline) {
        setSettingsPersisted(false);
        setSettingsError(null);
        return { persisted: false, error: null };
      }
      try {
        const adapter = new HttpAdapter(normalized.endpoint);
        const snap = await adapter.saveSettingsSnapshot(normalized);
        setSettings((prev) => ({
          ...prev,
          ...snap.values,
          endpoint: normalized.endpoint,
          adapter: "http",
        }));
        setSettingsPersisted(snap.persisted);
        setSettingsPath(snap.settingsPath);
        setSettingsError(snap.lastError);
        setCorruptBackupPath(snap.corruptBackupPath);
        setSettingsLoaded(true);
        return { persisted: snap.persisted, error: snap.lastError };
      } catch (error) {
        const message =
          error instanceof Error ? error.message : "Impossibile salvare le impostazioni su disco.";
        setSettingsPersisted(false);
        setSettingsError(message);
        return { persisted: false, error: message };
      }
    },
    [],
  );

  const syncHealthFromDesktop = useCallback(
    async (status: DesktopRuntimeStatus) => {
      setDesktopStatus(status);
      if (status.backendState !== "ready") {
        clearBackendSession();
        setBackendSessionReady(false);
        setEventsConnected(false);
        return;
      }
      // Coordinamento bootstrap rigoroso: mai effettuare chiamate autenticate
      // prima di avere ottenuto URL + token effimero tramite IPC Tauri.
      let creds;
      try {
        creds = await getDesktopBackendConnection();
        setBackendSession({
          url: creds.url,
          token: creds.sessionToken,
          instanceId: creds.instanceId,
        });
        setBackendSessionReady(true);
      } catch {
        clearBackendSession();
        setBackendSessionReady(false);
        setEventsConnected(false);
        setBackendStatus({
          connected: false,
          status: "backend_unreachable",
          message: "Backend avviato, credenziali di sessione non ancora disponibili.",
        });
        return;
      }

      setSettings((prev) => ({
        ...prev,
        adapter: "http",
        offline: false,
        endpoint: creds.url,
      }));
      try {
        const adapter = new HttpAdapter(creds.url);
        const [health] = await Promise.all([adapter.health(), loadSettingsFromBackend(creds.url)]);
        setBackendStatus(health);
        if (health.model) {
          setSettings((prev) =>
            prev.model === "Non configurato"
              ? { ...prev, model: health.model ?? prev.model }
              : prev,
          );
        }
      } catch {
        setBackendStatus({
          connected: false,
          status: "backend_unreachable",
          message: "Backend locale avviato, verifica di stato non riuscita.",
        });
      }
    },
    [loadSettingsFromBackend],
  );

  // Carica impostazioni dal backend anche in modalità web quando l'adapter HTTP è attivo.
  useEffect(() => {
    if (isTauriDesktop()) return;
    if (settings.adapter !== "http" || settings.offline || settingsLoaded) return;
    void loadSettingsFromBackend(settings.endpoint);
  }, [
    settings.adapter,
    settings.offline,
    settings.endpoint,
    settingsLoaded,
    loadSettingsFromBackend,
  ]);

  const refreshDesktopStatus = useCallback(async () => {
    if (!isTauriDesktop()) return null;
    const status = await getDesktopRuntimeStatus();
    await syncHealthFromDesktop(status);
    return status;
  }, [syncHealthFromDesktop]);

  const restartBackend = useCallback(async () => {
    if (!isTauriDesktop()) return null;
    const status = await restartDesktopBackend();
    await syncHealthFromDesktop(status);
    setPollNonce((n) => n + 1);
    return status;
  }, [syncHealthFromDesktop]);

  const refreshOllama = useCallback(async () => {
    if (!isTauriDesktop()) return null;
    const ollama = await checkDesktopOllama();
    setDesktopStatus((prev) => (prev ? { ...prev, ollama } : prev));
    const status = await getDesktopRuntimeStatus();
    await syncHealthFromDesktop(status);
    return ollama;
  }, [syncHealthFromDesktop]);

  useEffect(() => {
    if (!isTauriDesktop()) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    const poll = async () => {
      try {
        const status = await getDesktopRuntimeStatus();
        if (cancelled) return;
        const currentSession = getBackendSessionInfo();
        const instanceChanged =
          status.backendState === "ready" &&
          status.backendInstanceId != null &&
          currentSession?.instanceId !== status.backendInstanceId;
        if (status.backendState !== "ready" || !currentSession || instanceChanged) {
          await syncHealthFromDesktop(status);
        } else {
          setDesktopStatus(status);
        }
        if (!cancelled) {
          const delay =
            status.backendState === "starting" || status.backendState === "restarting" ? 700 : 5000;
          timer = setTimeout(poll, delay);
        }
      } catch (error) {
        if (cancelled) return;
        clearBackendSession();
        setBackendSessionReady(false);
        setEventsConnected(false);
        setBackendStatus({
          connected: false,
          status: "backend_unreachable",
          message:
            error instanceof Error
              ? error.message
              : "Impossibile comunicare con il launcher desktop locale.",
        });
      }
    };

    void poll();
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, [syncHealthFromDesktop, pollNonce]);

  // Connessione SSE autenticata dopo che il token di sessione è stato caricato in memoria.
  useEffect(() => {
    if (!isTauriDesktop() || !backendSessionReady) return;
    const sessionInfo = getBackendSessionInfo();
    if (!sessionInfo) return;

    const abortController = new AbortController();
    void connectJarvisEvents({
      endpoint: sessionInfo.url,
      signal: abortController.signal,
      onConnectionChange: setEventsConnected,
      onEvent: (event) => {
        setLastEvent(event);
      },
      onUnauthorized: () => {
        clearBackendSession();
        setBackendSessionReady(false);
        setPollNonce((n) => n + 1);
      },
    });

    return () => {
      abortController.abort();
      setEventsConnected(false);
    };
  }, [backendSessionReady, desktopStatus?.backendInstanceId]);

  const appUpdater = useAppUpdater(
    desktopStatus?.appVersion ?? "0.4.1",
    desktopStatus?.updaterReady ?? false,
    desktopStatus !== null,
  );

  return {
    memories,
    setMemories,
    tasks,
    setTasks,
    settings,
    setSettings,
    settingsLoaded,
    settingsPersisted,
    settingsPath,
    settingsError,
    corruptBackupPath,
    loadSettingsFromBackend,
    updateSettings: persistSettingsPatch,
    saveAllSettings,
    conversations,
    setConversations,
    activeConversation,
    setActiveConversation,
    core,
    setCore,
    backendStatus,
    setBackendStatus,
    backendSessionReady,
    eventsConnected,
    lastEvent,
    desktopStatus,
    refreshDesktopStatus,
    restartBackend,
    refreshOllama,
    appUpdater,
  };
}
const Context = createContext<ReturnType<typeof useJarvisState> | null>(null);
export function JarvisProvider({ children }: { children: ReactNode }) {
  const state = useJarvisState();
  return <Context.Provider value={state}>{children}</Context.Provider>;
}
export function useJarvis() {
  const value = useContext(Context);
  if (!value) throw new Error("Contesto JARVIS non disponibile");
  return value;
}
export const i18n = {
  it: {
    app: "JARVIS",
    demo: "Modalità demo",
    unavailable: "Non disponibile",
    configured: "Configurato · non operativo",
  },
};
export function pageHead(title: string) {
  const description = "JARVIS — centro di comando personale, privato e local-first.";
  return {
    meta: [
      { title: `${title} · JARVIS` },
      { name: "description", content: description },
      { property: "og:title", content: `${title} · JARVIS` },
      { property: "og:description", content: description },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary" },
    ],
  };
}
