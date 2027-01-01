import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { toast } from "sonner";
import { defaultSettings, HttpAdapter, MockAdapter } from "./api";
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
import { JARVIS_APP_VERSION } from "./version";
import { clearBackendSession, getBackendSessionInfo, setBackendSession } from "./session";
import { connectJarvisEvents, type JarvisEventPayload } from "./events-api";
import {
  cancelPersistentTask,
  fetchKillSwitchStatus,
  fetchPersistentTasks,
  fetchProactiveEvents,
  fetchSpecialistAgents,
  markAllProactiveRead,
  resetGlobalKillSwitch,
  triggerGlobalKillSwitch,
  type KillSwitchStatusDto,
  type PersistentTaskDto,
  type ProactiveEventDto,
  type SpecialistAgentDto,
} from "./autonomy-api";
import { fetchApprovals, type ApprovalDto } from "./permissions-api";
import { isTaskActive, type GlobalActivityNote } from "./activity";
import { useAppUpdater } from "@/hooks/use-app-updater";
import { useVoiceAssistant } from "@/hooks/use-voice-assistant";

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

  // Stato globale di esecuzione in background (persiste al cambio pagina)
  const [activeChatIds, setActiveChatIds] = useState<string[]>([]);
  const [chatErrors, setChatErrors] = useState<Record<string, string>>({});
  const chatControllersRef = useRef<Map<string, AbortController>>(new Map());
  const conversationsRef = useRef(conversations);
  conversationsRef.current = conversations;
  const activeConversationRef = useRef(activeConversation);
  activeConversationRef.current = activeConversation;
  const settingsRef = useRef(settings);
  settingsRef.current = settings;
  const versionMismatchWarnedRef = useRef<string | null>(null);

  // Stato globale Activity Center (task persistenti, agenti, approvazioni HIGH, kill switch, notifiche)
  const [persistentTasks, setPersistentTasks] = useState<PersistentTaskDto[]>([]);
  const [specialistAgents, setSpecialistAgents] = useState<SpecialistAgentDto[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<ApprovalDto[]>([]);
  const [killSwitch, setKillSwitch] = useState<KillSwitchStatusDto | null>(null);
  const [proactiveEvents, setProactiveEvents] = useState<ProactiveEventDto[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [activityNotes, setActivityNotes] = useState<GlobalActivityNote[]>([]);

  const pushActivityNote = useCallback((note: Omit<GlobalActivityNote, "id" | "timestamp">) => {
    const entry: GlobalActivityNote = {
      ...note,
      id: crypto.randomUUID(),
      timestamp: new Date().toISOString(),
    };
    setActivityNotes((prev) => [entry, ...prev].slice(0, 30));
  }, []);

  const upsertMessage = useCallback((conversationId: string, message: Message) => {
    setConversations((prev) =>
      prev.map((c) =>
        c.id === conversationId
          ? {
              ...c,
              messages: c.messages.some((m) => m.id === message.id)
                ? c.messages.map((m) => (m.id === message.id ? message : m))
                : [...c.messages, message],
            }
          : c,
      ),
    );
  }, []);

  const patchMessage = useCallback(
    (conversationId: string, messageId: string, patch: Partial<Message>) => {
      setConversations((prev) =>
        prev.map((c) =>
          c.id === conversationId
            ? {
                ...c,
                messages: c.messages.map((m) => (m.id === messageId ? { ...m, ...patch } : m)),
              }
            : c,
        ),
      );
    },
    [],
  );

  // Unica istanza GLOBALE di useVoiceAssistant: Wake Word, microfono e TTS non si interrompono cambiando pagina.
  const voiceRuntimeReady = isTauriDesktop()
    ? backendSessionReady && settingsLoaded
    : settingsLoaded;
  const voice = useVoiceAssistant(
    settings,
    {
      getConversationContext: () => {
        const current =
          conversationsRef.current.find((c) => c.id === activeConversationRef.current) ??
          conversationsRef.current[0];
        if (!current) return null;
        const win = settingsRef.current.chatHistoryWindow;
        const allMessages = current.messages.filter((m) => m.content.trim().length > 0);
        const selected = win > 0 ? allMessages.slice(-win) : allMessages;
        return {
          conversationId: current.id,
          history: selected.map((m) => ({ role: m.role, content: m.content })),
        };
      },
      onUserTranscript: (conversationId, text) => {
        setConversations((prev) =>
          prev.map((c) =>
            c.id === conversationId && c.messages.length === 0
              ? { ...c, title: text.slice(0, 35) }
              : c,
          ),
        );
        upsertMessage(conversationId, {
          id: crypto.randomUUID(),
          role: "user",
          content: text,
          time: new Date().toISOString(),
        });
      },
      onAssistantStart: (conversationId, messageId) => {
        upsertMessage(conversationId, {
          id: messageId,
          role: "assistant",
          content: "",
          time: new Date().toISOString(),
        });
      },
      onAssistantUpdate: (conversationId, messageId, content) => {
        patchMessage(conversationId, messageId, { content });
      },
      onAssistantMeta: (conversationId, messageId, modelMeta) => {
        patchMessage(conversationId, messageId, { modelMeta });
      },
      onCoreState: setCore,
    },
    voiceRuntimeReady,
  );

  const stopChatStream = useCallback((conversationId?: string) => {
    if (conversationId) {
      const ctrl = chatControllersRef.current.get(conversationId);
      if (ctrl) {
        ctrl.abort();
        chatControllersRef.current.delete(conversationId);
        setActiveChatIds(Array.from(chatControllersRef.current.keys()));
      }
      if (chatControllersRef.current.size === 0) setCore("inattivo");
      return;
    }
    for (const ctrl of chatControllersRef.current.values()) {
      ctrl.abort();
    }
    chatControllersRef.current.clear();
    setActiveChatIds([]);
    setCore("inattivo");
  }, []);

  const clearChatError = useCallback((conversationId: string) => {
    setChatErrors((prev) => {
      if (!(conversationId in prev)) return prev;
      const next = { ...prev };
      delete next[conversationId];
      return next;
    });
  }, []);

  const sendChatMessage = useCallback(
    async (text: string, targetConversationId?: string) => {
      const content = text.trim();
      if (!content) return false;
      const conversation =
        conversationsRef.current.find(
          (c) => c.id === (targetConversationId ?? activeConversationRef.current),
        ) ?? conversationsRef.current[0];
      if (!conversation) return false;
      const id = conversation.id;
      if (chatControllersRef.current.has(id)) return false;

      if (voice.isVoiceActive) {
        await voice.interrupt();
      }

      const currentSettings = settingsRef.current;
      const nonEmpty = conversation.messages.filter((m) => m.content.trim().length > 0);
      const selectedHistory =
        currentSettings.chatHistoryWindow > 0
          ? nonEmpty.slice(-currentSettings.chatHistoryWindow)
          : nonEmpty;
      const history = selectedHistory.map((m) => ({ role: m.role, content: m.content }));

      const abort = new AbortController();
      chatControllersRef.current.set(id, abort);
      setActiveChatIds(Array.from(chatControllersRef.current.keys()));
      clearChatError(id);
      setCore("elaborazione");

      setConversations((prev) =>
        prev.map((c) =>
          c.id === id && c.messages.length === 0 ? { ...c, title: content.slice(0, 35) } : c,
        ),
      );
      upsertMessage(id, {
        id: crypto.randomUUID(),
        role: "user",
        content,
        time: new Date().toISOString(),
      });
      const replyId = crypto.randomUUID();
      let replyContent = "";
      let replyMeta: ChatStreamMeta | undefined;
      upsertMessage(id, {
        id: replyId,
        role: "assistant",
        content: "",
        time: new Date().toISOString(),
      });

      try {
        if (currentSettings.adapter === "http" && currentSettings.offline) {
          throw new Error(
            "Disattiva la modalità offline e autorizza la connessione nelle Impostazioni.",
          );
        }
        const adapter =
          currentSettings.adapter === "demo"
            ? new MockAdapter()
            : new HttpAdapter(currentSettings.endpoint);

        for await (const chunk of adapter.stream(content, abort.signal, {
          conversationId: id,
          history,
          inputMode: "text",
          temperature: currentSettings.temperature,
          numCtx: currentSettings.context,
          onMeta: (modelMeta) => {
            replyMeta = modelMeta;
            patchMessage(id, replyId, { modelMeta });
          },
        })) {
          replyContent += chunk;
          setCore("conversazione");
          patchMessage(id, replyId, { content: replyContent, modelMeta: replyMeta });
        }

        if (abort.signal.aborted && !replyContent) {
          patchMessage(id, replyId, { content: "Generazione interrotta." });
          pushActivityNote({
            kind: "chat",
            status: "interrupted",
            title: "Risposta interrotta",
            detail: content.slice(0, 80),
            route: "/conversazione",
            conversationId: id,
          });
        } else {
          const title =
            conversation.title === "Nuova conversazione"
              ? content.slice(0, 35)
              : conversation.title;
          pushActivityNote({
            kind: "chat",
            status: "succeeded",
            title: `Risposta completata: ${title}`,
            detail: replyContent.slice(0, 90) || "Risposta disponibile in Conversazione.",
            route: "/conversazione",
            conversationId: id,
          });
          if (typeof window !== "undefined" && window.location.pathname !== "/conversazione") {
            toast.success(`JARVIS ha risposto in «${title}»`);
          }
        }
        if (chatControllersRef.current.size <= 1) setCore("inattivo");
        return true;
      } catch (e) {
        if (!abort.signal.aborted) {
          const message = e instanceof Error ? e.message : "Connessione non disponibile.";
          setChatErrors((prev) => ({ ...prev, [id]: message }));
          patchMessage(id, replyId, {
            content: "Nessuna risposta ricevuta. Verifica la connessione al backend locale.",
          });
          pushActivityNote({
            kind: "chat",
            status: "error",
            title: "Errore risposta chat",
            detail: message,
            route: "/conversazione",
            conversationId: id,
          });
          setCore("errore");
          if (typeof window !== "undefined" && window.location.pathname !== "/conversazione") {
            toast.error(`Errore chat: ${message}`);
          }
        }
        return false;
      } finally {
        if (chatControllersRef.current.get(id) === abort) {
          chatControllersRef.current.delete(id);
        }
        setActiveChatIds(Array.from(chatControllersRef.current.keys()));
      }
    },
    [clearChatError, patchMessage, pushActivityNote, upsertMessage, voice],
  );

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

  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;

  const refreshGlobalActivity = useCallback(async () => {
    const current = settingsRef.current;
    if (current.adapter !== "http" || current.offline) {
      setKillSwitch(null);
      setProactiveEvents([]);
      setUnreadCount(0);
      setPersistentTasks([]);
      setSpecialistAgents([]);
      setPendingApprovals([]);
      return;
    }
    try {
      const [ksRes, peRes, tasksRes, agentsRes, apprRes] = await Promise.allSettled([
        fetchKillSwitchStatus(current.endpoint),
        fetchProactiveEvents(current.endpoint, 25),
        fetchPersistentTasks(current.endpoint),
        fetchSpecialistAgents(current.endpoint),
        fetchApprovals(current.endpoint, "pending"),
      ]);
      if (ksRes.status === "fulfilled") setKillSwitch(ksRes.value);
      if (peRes.status === "fulfilled") {
        setProactiveEvents(peRes.value.items);
        setUnreadCount(peRes.value.unread_count);
      }
      if (tasksRes.status === "fulfilled") setPersistentTasks(tasksRes.value.tasks);
      if (agentsRes.status === "fulfilled") setSpecialistAgents(agentsRes.value.agents);
      if (apprRes.status === "fulfilled") setPendingApprovals(apprRes.value.approvals);
    } catch {
      /* Silenzioso se il backend sta ripartendo */
    }
  }, []);

  const cancelBackgroundTask = useCallback(
    async (taskId: string) => {
      const current = settingsRef.current;
      if (current.adapter !== "http" || current.offline) return;
      try {
        await cancelPersistentTask(current.endpoint, taskId);
        toast.success("Task annullato.");
        pushActivityNote({
          kind: "task",
          status: "interrupted",
          title: "Task annullato",
          detail: `Task ${taskId.slice(0, 8)} fermato dal Centro attività globale.`,
          route: "/agenti",
        });
        await refreshGlobalActivity();
      } catch (err) {
        toast.error(err instanceof Error ? err.message : "Impossibile annullare il task.");
      }
    },
    [pushActivityNote, refreshGlobalActivity],
  );

  const toggleKillSwitch = useCallback(async () => {
    if (!backendReady) return;
    try {
      if (killSwitch?.active) {
        const res = await resetGlobalKillSwitch(settingsRef.current.endpoint);
        setKillSwitch(res);
        toast.success("Kill Switch disattivato.");
      } else {
        stopChatStream();
        await voice.interrupt();
        const res = await triggerGlobalKillSwitch(
          settingsRef.current.endpoint,
          "Arresto rapido da barra superiore",
        );
        setKillSwitch(res);
        toast.error("Kill Switch attivo: agenti, tool, browser, chat e ascolto fermati.");
      }
      await refreshGlobalActivity();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore Kill Switch.");
    }
  }, [backendReady, killSwitch?.active, refreshGlobalActivity, stopChatStream, voice]);

  const markAllNotificationsRead = useCallback(async () => {
    if (!backendReady) return;
    await markAllProactiveRead(settingsRef.current.endpoint);
    await refreshGlobalActivity();
  }, [backendReady, refreshGlobalActivity]);

  const syncHealthFromDesktop = useCallback(
    async (status: DesktopRuntimeStatus) => {
      setDesktopStatus(status);
      if (status.backendState !== "ready") {
        clearBackendSession();
        setBackendSessionReady(false);
        setEventsConnected(false);
        return;
      }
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
        if (
          health.backendVersion &&
          status.appVersion &&
          health.backendVersion !== status.appVersion
        ) {
          const mismatchKey = `${health.backendVersion}:${status.appVersion}`;
          if (versionMismatchWarnedRef.current !== mismatchKey) {
            versionMismatchWarnedRef.current = mismatchKey;
            const detail = `Backend attivo v${health.backendVersion} non allineato al frontend v${status.appVersion}. Riavvia l'applicazione o il backend locale.`;
            toast.warning("Disallineamento versione frontend/backend", { description: detail });
            pushActivityNote({
              kind: "task",
              status: "error",
              title: "Versione backend non allineata",
              detail,
              route: "/sistema",
            });
          }
        } else {
          versionMismatchWarnedRef.current = null;
        }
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
    [loadSettingsFromBackend, pushActivityNote],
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

  // Connessione SSE globale (sia desktop Tauri sia HTTP locale) con ri-sincronizzazione automatica.
  useEffect(() => {
    const canConnectDesktop = isTauriDesktop() && backendSessionReady;
    const canConnectWeb = !isTauriDesktop() && settings.adapter === "http" && !settings.offline;
    if (!canConnectDesktop && !canConnectWeb) return;

    const sessionInfo = getBackendSessionInfo();
    const sseEndpoint = canConnectDesktop && sessionInfo ? sessionInfo.url : settings.endpoint;

    const abortController = new AbortController();
    void connectJarvisEvents({
      endpoint: sseEndpoint,
      signal: abortController.signal,
      onConnectionChange: (connected) => {
        setEventsConnected(connected);
        if (connected) void refreshGlobalActivity();
      },
      onEvent: (event) => {
        setLastEvent(event);
        const type = event.event ?? "";
        if (
          type.startsWith("tasks.") ||
          type.startsWith("tools.") ||
          type.startsWith("permissions.") ||
          type.startsWith("proactive.") ||
          type.startsWith("kill_switch")
        ) {
          void refreshGlobalActivity();
        }
        if (type === "permissions.approval_requested") {
          toast.warning("Nuova approvazione HIGH richiesta nel Centro attività globale.");
          pushActivityNote({
            kind: "approval",
            status: "awaiting_approval",
            title: "Approvazione HIGH richiesta",
            detail: String(
              event.data?.["tool_name"] ?? "Operazione sensibile in attesa di conferma GUI.",
            ),
            route: "/sistema",
          });
        }
        if (type === "tasks.completed") {
          pushActivityNote({
            kind: "task",
            status: "succeeded",
            title: "Task completato",
            detail: String(event.data?.["title"] ?? "Un task in background è terminato."),
            route: "/agenti",
          });
        }
        if (type === "tasks.failed") {
          pushActivityNote({
            kind: "task",
            status: "error",
            title: "Task in errore",
            detail: String(event.data?.["error"] ?? "Controlla i dettagli nella sezione Agenti."),
            route: "/agenti",
          });
        }
      },
      onUnauthorized: () => {
        if (isTauriDesktop()) {
          clearBackendSession();
          setBackendSessionReady(false);
          setPollNonce((n) => n + 1);
        }
      },
    });

    return () => {
      abortController.abort();
      setEventsConnected(false);
    };
  }, [
    backendSessionReady,
    desktopStatus?.backendInstanceId,
    pushActivityNote,
    refreshGlobalActivity,
    settings.adapter,
    settings.endpoint,
    settings.offline,
  ]);

  // Refresh iniziale e leggero polling di sicurezza per lo stato globale solo quando il backend è raggiungibile.
  useEffect(() => {
    if (!backendReady) {
      setKillSwitch(null);
      setProactiveEvents([]);
      setUnreadCount(0);
      setPersistentTasks([]);
      setSpecialistAgents([]);
      setPendingApprovals([]);
      return;
    }
    void refreshGlobalActivity();
    const interval = setInterval(
      () => {
        void refreshGlobalActivity();
      },
      eventsConnected ? 15000 : 8000,
    );
    return () => clearInterval(interval);
  }, [backendReady, eventsConnected, refreshGlobalActivity]);

  const activeBackgroundTasks = useMemo(
    () => persistentTasks.filter(isTaskActive),
    [persistentTasks],
  );

  const expectedAppVersion = desktopStatus?.appVersion ?? JARVIS_APP_VERSION;
  const versionMismatch = useMemo(() => {
    const bv = backendStatus.backendVersion?.trim();
    if (!backendStatus.connected || !bv || bv === expectedAppVersion) return null;
    return {
      frontendVersion: expectedAppVersion,
      backendVersion: bv,
      message: `Disallineamento versione rilevato: frontend v${expectedAppVersion} vs backend attivo v${bv}. Riavvia l'applicazione o il backend locale per evitare incompatibilità.`,
    };
  }, [backendStatus.backendVersion, backendStatus.connected, expectedAppVersion]);

  const appUpdater = useAppUpdater(
    expectedAppVersion,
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
    activeChatIds,
    chatErrors,
    clearChatError,
    sendChatMessage,
    stopChatStream,
    voice,
    core,
    setCore,
    backendStatus,
    setBackendStatus,
    versionMismatch,
    backendSessionReady,
    eventsConnected,
    lastEvent,
    desktopStatus,
    refreshDesktopStatus,
    restartBackend,
    refreshOllama,
    killSwitch,
    toggleKillSwitch,
    proactiveEvents,
    unreadCount,
    markAllNotificationsRead,
    persistentTasks,
    activeBackgroundTasks,
    specialistAgents,
    pendingApprovals,
    activityNotes,
    refreshGlobalActivity,
    cancelBackgroundTask,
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
