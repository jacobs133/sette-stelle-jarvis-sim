import { Link, useRouterState } from "@tanstack/react-router";
import {
  LayoutDashboard,
  MessageSquare,
  BrainCircuit,
  Network,
  ListTodo,
  Cpu,
  Settings,
  ShieldCheck,
  PanelLeftClose,
  Menu,
  ChevronRight,
  Command,
  WifiOff,
  Bell,
  ShieldAlert,
  RotateCcw,
  Mic,
  Activity,
  X,
  AlertTriangle,
} from "lucide-react";
import { useEffect, useState, type ReactNode } from "react";
import { useJarvis } from "@/lib/jarvis/store";
import { computeTaskProgress, countActiveAgents } from "@/lib/jarvis/activity";
import { JARVIS_APP_VERSION } from "@/lib/jarvis/version";
import { DesktopStatusBanner } from "./desktop-status-banner";
import { UpdaterBanner } from "./updater-banner";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";

export const navigation = [
  { to: "/", label: "Dashboard", icon: LayoutDashboard },
  { to: "/conversazione", label: "Conversazione", icon: MessageSquare },
  { to: "/memoria", label: "Memoria", icon: BrainCircuit },
  { to: "/agenti", label: "Agenti", icon: Network },
  { to: "/attivita", label: "Attività", icon: ListTodo },
  { to: "/sistema", label: "Sistema", icon: Cpu },
  { to: "/impostazioni", label: "Impostazioni", icon: Settings },
] as const;

export function Shell({ children }: { children: ReactNode }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const [menu, setMenu] = useState(false);
  const [notice, setNotice] = useState(false);
  const [ready, setReady] = useState(false);
  const {
    settings,
    backendStatus,
    desktopStatus,
    appUpdater,
    voice,
    conversations,
    activeChatIds,
    stopChatStream,
    setActiveConversation,
    killSwitch,
    toggleKillSwitch,
    proactiveEvents,
    unreadCount,
    markAllNotificationsRead,
    activeBackgroundTasks,
    specialistAgents,
    pendingApprovals,
    activityNotes,
    refreshGlobalActivity,
    cancelBackgroundTask,
  } = useJarvis();

  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;
  const activeAgentCount = countActiveAgents(specialistAgents);
  const totalRunningCount = activeChatIds.length + activeBackgroundTasks.length;
  const attentionCount = unreadCount + pendingApprovals.length + totalRunningCount;

  useEffect(() => {
    setReady(true);
  }, []);

  const current = navigation.find((n) => n.to === path)?.label ?? "JARVIS";
  const backendBadgeLabel =
    backendStatus.status === "model_ready"
      ? "BACKEND PRONTO"
      : backendStatus.status === "model_missing"
        ? "MODELLO MANCANTE"
        : backendStatus.status === "ollama_unreachable"
          ? "OLLAMA OFFLINE"
          : backendStatus.connected
            ? "BACKEND ONLINE"
            : "BACKEND OFFLINE";

  return (
    <div
      className={`app-shell ${settings.theme === "chiaro" ? "light-theme" : ""}`}
      data-hydrated={ready}
    >
      <aside className={`sidebar ${menu ? "open" : ""}`}>
        <Link to="/" className="brand">
          <span className="brand-mark">
            <Command size={22} />
          </span>
          <span>
            JARVIS<small>PERSONAL INTELLIGENCE</small>
          </span>
        </Link>
        <button
          className="mobile-close icon-button"
          onClick={() => setMenu(false)}
          aria-label="Chiudi navigazione"
        >
          <PanelLeftClose size={18} />
        </button>
        <div className="nav-caption">CENTRO DI COMANDO</div>
        <nav aria-label="Navigazione principale">
          {navigation.map(({ to, label, icon: Icon }) => (
            <Link
              key={to}
              to={to}
              onClick={() => setMenu(false)}
              className={`nav-item ${path === to ? "active" : ""}`}
            >
              <Icon size={18} />
              <span>{label}</span>
              {path === to && <span className="nav-dot" />}
            </Link>
          ))}
        </nav>
        <div className="sidebar-bottom">
          <div className="privacy-note">
            <ShieldCheck size={18} />
            <div>
              Il tuo spazio. I tuoi dati.<small>Privato, per definizione.</small>
            </div>
          </div>
          <div className="profile">
            <span className="avatar">J</span>
            <div>
              Workspace personale<small>Ambiente locale</small>
            </div>
            <Settings size={15} />
          </div>
          <div className="sidebar-version">
            <span>JARVIS v{desktopStatus?.appVersion ?? JARVIS_APP_VERSION}</span>
            <span>{desktopStatus ? "DESKTOP" : "FRONTEND"}</span>
          </div>
        </div>
      </aside>
      {menu && (
        <button className="menu-overlay" onClick={() => setMenu(false)} aria-label="Chiudi menu" />
      )}
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="icon-button mobile-toggle"
              aria-label="Apri navigazione"
              onClick={() => setMenu(true)}
            >
              <Menu size={20} />
            </button>
            <span>Workspace</span>
            <ChevronRight size={12} />
            <strong>{current}</strong>
          </div>
          <div className="topbar-right">
            {(voice.wakeListeningActive || voice.isVoiceActive) && (
              <button
                type="button"
                className="button outlined"
                title={
                  voice.isVoiceActive
                    ? "Voce attiva: clicca per interrompere"
                    : "Wake Word «Jarvis» in ascolto globale su tutte le pagine"
                }
                onClick={() => {
                  if (voice.isVoiceActive) {
                    void voice.interrupt();
                  } else {
                    setNotice(true);
                  }
                }}
              >
                <Mic
                  size={13}
                  className={
                    voice.voiceState === "listening" || voice.wakeListeningActive
                      ? "text-emerald-400"
                      : "text-cyan-400"
                  }
                />
                {voice.isVoiceActive ? voice.voiceLabel : "«Jarvis» attivo"}
              </button>
            )}
            <span className="offline">
              <span className="status-dot" /> Modalità locale
            </span>
            <span className="top-divider" />
            <span className="mono backend-top">
              <span
                className={`status-dot ${backendStatus.status === "model_ready" ? "" : "amber"}`}
              />{" "}
              {backendBadgeLabel}
            </span>
            {backendReady && (
              <button
                type="button"
                className={`button ${killSwitch?.active ? "primary" : "outlined"}`}
                onClick={() => void toggleKillSwitch()}
                title={
                  killSwitch?.active
                    ? "Ripristina operazioni"
                    : "Arresta immediatamente agenti, tool, browser, chat e voce"
                }
              >
                {killSwitch?.active ? <RotateCcw size={13} /> : <ShieldAlert size={13} />}
                {killSwitch?.active ? "Ripristina" : "Stop"}
              </button>
            )}
            <button
              className="icon-button notification"
              aria-label="Centro attività globale e notifiche"
              onClick={() => {
                setNotice(true);
                void refreshGlobalActivity();
              }}
            >
              {totalRunningCount > 0 ? (
                <Activity size={17} className="text-cyan-400" />
              ) : (
                <Bell size={17} />
              )}
              {attentionCount > 0 && <i />}
            </button>
          </div>
        </header>
        <DesktopStatusBanner />
        <UpdaterBanner
          updater={appUpdater.updater}
          onCheck={appUpdater.checkForUpdates}
          onDownload={appUpdater.downloadUpdate}
          onInstall={appUpdater.installUpdate}
          onDismiss={appUpdater.dismissMessage}
        />
        <main>{children}</main>
        <footer className="footer">
          <span>
            <ShieldCheck size={12} /> Nessuna connessione a servizi cloud
          </span>
          <span>
            LOCAL-FIRST <span className="tiny-dot">•</span>{" "}
            {desktopStatus ? "DESKTOP WINDOWS" : "FRONTEND WEB"} <span className="tiny-dot">•</span>{" "}
            v{desktopStatus?.appVersion ?? JARVIS_APP_VERSION}
          </span>
        </footer>
      </div>
      <Dialog open={notice} onOpenChange={setNotice}>
        <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
          <DialogTitle>Centro attività globale</DialogTitle>
          <DialogDescription>
            Conversazioni, task, agenti, approvazioni HIGH e voce attiva in background
          </DialogDescription>

          <div className="notification-card">
            <WifiOff size={22} />
            <div>
              <strong>
                {backendStatus.connected ? backendBadgeLabel : "Backend non collegato"}
              </strong>
              <p>
                {backendStatus.connected
                  ? backendStatus.message
                  : "Connetti il backend locale per task persistenti, notifiche proattive e approvazioni."}
              </p>
              <p className="muted mt-1 text-[11px]">
                Voce:{" "}
                {voice.wakeListeningActive ? "Wake Word «Jarvis» in ascolto" : voice.voiceLabel}
                {" · "}Agenti attivi: {activeAgentCount}
                {" · "}In corso: {totalRunningCount}
              </p>
            </div>
          </div>

          {activeChatIds.length > 0 && (
            <div className="space-y-2">
              <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                Conversazioni in elaborazione ({activeChatIds.length})
              </strong>
              {activeChatIds.map((chatId) => {
                const conv = conversations.find((c) => c.id === chatId);
                return (
                  <div
                    key={chatId}
                    className="flex items-center justify-between gap-2 rounded-md border border-border/60 bg-background/40 p-2 text-xs"
                  >
                    <div className="min-w-0">
                      <strong className="block truncate">{conv?.title ?? "Conversazione"}</strong>
                      <span className="muted">Streaming attivo in background</span>
                    </div>
                    <div className="flex items-center gap-1.5">
                      <Link
                        to="/conversazione"
                        className="button outlined"
                        onClick={() => {
                          setActiveConversation(chatId);
                          setNotice(false);
                        }}
                      >
                        Apri
                      </Link>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label="Ferma risposta"
                        onClick={() => stopChatStream(chatId)}
                      >
                        <X size={14} />
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {pendingApprovals.length > 0 && (
            <div className="space-y-2">
              <strong className="flex items-center gap-1.5 text-xs uppercase tracking-wide text-amber-400">
                <AlertTriangle size={13} /> Approvazioni HIGH in attesa ({pendingApprovals.length})
              </strong>
              {pendingApprovals.slice(0, 6).map((appr) => (
                <div
                  key={appr.id}
                  className="flex items-center justify-between gap-2 rounded-md border border-amber-500/40 bg-amber-500/5 p-2 text-xs"
                >
                  <div className="min-w-0">
                    <strong className="block truncate">
                      {appr.tool_name} ({appr.risk_level.toUpperCase()})
                    </strong>
                    <p className="muted truncate">{appr.target_summary}</p>
                  </div>
                  <Link to="/sistema" className="button outlined" onClick={() => setNotice(false)}>
                    Gestisci
                  </Link>
                </div>
              ))}
            </div>
          )}

          {activeBackgroundTasks.length > 0 && (
            <div className="space-y-2">
              <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                Task in background ({activeBackgroundTasks.length})
              </strong>
              {activeBackgroundTasks.map((task) => {
                const pct = computeTaskProgress(task);
                return (
                  <div
                    key={task.id}
                    className="space-y-1.5 rounded-md border border-border/60 bg-background/40 p-2 text-xs"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <strong className="truncate">{task.title}</strong>
                      <span className="muted shrink-0">
                        {task.status} · {pct}%
                      </span>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-white/10">
                      <div
                        className="h-full bg-cyan-400 transition-all"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                    <div className="flex items-center justify-between gap-2 pt-0.5">
                      <Link
                        to="/agenti"
                        className="muted underline"
                        onClick={() => setNotice(false)}
                      >
                        Vedi dettagli
                      </Link>
                      <button
                        type="button"
                        className="button outlined"
                        onClick={() => void cancelBackgroundTask(task.id)}
                      >
                        Annulla
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {activityNotes.length > 0 && (
            <div className="space-y-2">
              <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                Completati ed errori recenti
              </strong>
              {activityNotes.slice(0, 8).map((note) => (
                <div
                  key={note.id}
                  className="flex items-start justify-between gap-2 rounded-md border border-border/60 bg-background/40 p-2 text-xs"
                >
                  <div className="min-w-0">
                    <strong className={note.status === "error" ? "text-amber-400" : ""}>
                      {note.title}
                    </strong>
                    <p className="muted truncate">{note.detail}</p>
                  </div>
                  {note.route && (
                    <Link
                      to={note.route as "/conversazione" | "/agenti" | "/sistema"}
                      className="muted shrink-0 underline"
                      onClick={() => {
                        if (note.conversationId) setActiveConversation(note.conversationId);
                        setNotice(false);
                      }}
                    >
                      Apri
                    </Link>
                  )}
                </div>
              ))}
            </div>
          )}

          {proactiveEvents.length > 0 ? (
            <div className="space-y-2">
              <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                Eventi proattivi
              </strong>
              {proactiveEvents.slice(0, 6).map((ev) => (
                <div
                  key={ev.id}
                  className="rounded-md border border-border/60 bg-background/40 p-2 text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <strong>{ev.title}</strong>
                    <span className="muted">{ev.category}</span>
                  </div>
                  <p className="muted mt-1">{ev.message}</p>
                </div>
              ))}
              {unreadCount > 0 && (
                <button className="button outlined" onClick={() => void markAllNotificationsRead()}>
                  Segna tutte come lette ({unreadCount})
                </button>
              )}
            </div>
          ) : (
            totalRunningCount === 0 &&
            pendingApprovals.length === 0 &&
            activityNotes.length === 0 && (
              <p className="muted text-xs">Nessuna attività o notifica recente.</p>
            )
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
