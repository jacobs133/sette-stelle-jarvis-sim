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
  getDesktopRuntimeStatus,
  isTauriDesktop,
  restartDesktopBackend,
  type DesktopRuntimeStatus,
} from "./tauri-platform";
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
  const [conversations, setConversations] = useState<Conversation[]>([
    { id: "initial", title: "Nuova conversazione", messages: [] },
  ]);
  const [activeConversation, setActiveConversation] = useState("initial");
  const [core, setCore] = useState<CoreState>("inattivo");
  const [backendStatus, setBackendStatus] = useState<HealthStatus>(initialBackendStatus);
  const [desktopStatus, setDesktopStatus] = useState<DesktopRuntimeStatus | null>(null);
  const [pollNonce, setPollNonce] = useState(0);

  const syncHealthFromDesktop = useCallback(async (status: DesktopRuntimeStatus) => {
    setDesktopStatus(status);
    if (!status.backendUrl) return;
    setSettings((prev) => ({
      ...prev,
      adapter: "http",
      offline: false,
      endpoint: status.backendUrl,
    }));
    if (status.backendState !== "ready") return;
    try {
      const adapter = new HttpAdapter(status.backendUrl);
      const health = await adapter.health();
      setBackendStatus(health);
      if (health.model) {
        setSettings((prev) =>
          prev.model === "Non configurato" ? { ...prev, model: health.model ?? prev.model } : prev,
        );
      }
    } catch {
      setBackendStatus({
        connected: false,
        status: "backend_unreachable",
        message: "Backend locale avviato, verifica di stato non riuscita.",
      });
    }
  }, []);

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
        await syncHealthFromDesktop(status);
        if (
          !cancelled &&
          (status.backendState === "starting" || status.backendState === "restarting")
        ) {
          timer = setTimeout(poll, 700);
        }
      } catch (error) {
        if (cancelled) return;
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

  const appUpdater = useAppUpdater(
    desktopStatus?.appVersion ?? "0.2.0",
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
    conversations,
    setConversations,
    activeConversation,
    setActiveConversation,
    core,
    setCore,
    backendStatus,
    setBackendStatus,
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
