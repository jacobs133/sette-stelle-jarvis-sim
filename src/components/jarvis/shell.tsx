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
} from "lucide-react";
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  fetchKillSwitchStatus,
  fetchProactiveEvents,
  markAllProactiveRead,
  resetGlobalKillSwitch,
  triggerGlobalKillSwitch,
  type KillSwitchStatusDto,
  type ProactiveEventDto,
} from "@/lib/jarvis/autonomy-api";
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
  const [killSwitch, setKillSwitch] = useState<KillSwitchStatusDto | null>(null);
  const [proactiveEvents, setProactiveEvents] = useState<ProactiveEventDto[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const { settings, backendStatus, desktopStatus, appUpdater } = useJarvis();
  const backendReady = settings.adapter === "http" && !settings.offline && backendStatus.connected;

  const refreshShellState = useCallback(async () => {
    if (!backendReady) {
      setKillSwitch(null);
      setProactiveEvents([]);
      setUnreadCount(0);
      return;
    }
    try {
      const [ks, pe] = await Promise.all([
        fetchKillSwitchStatus(settings.endpoint),
        fetchProactiveEvents(settings.endpoint, 20),
      ]);
      setKillSwitch(ks);
      setProactiveEvents(pe.items);
      setUnreadCount(pe.unread_count);
    } catch {
      /* Silenzioso se il backend sta ripartendo */
    }
  }, [backendReady, settings.endpoint]);

  useEffect(() => {
    setReady(true);
    void refreshShellState();
  }, [refreshShellState]);

  async function handleKillSwitchToggle() {
    if (!backendReady) return;
    try {
      if (killSwitch?.active) {
        const res = await resetGlobalKillSwitch(settings.endpoint);
        setKillSwitch(res);
        toast.success("Kill Switch disattivato.");
      } else {
        const res = await triggerGlobalKillSwitch(
          settings.endpoint,
          "Arresto rapido da barra superiore",
        );
        setKillSwitch(res);
        toast.error("Kill Switch attivo: agenti, tool, browser e ascolto fermati.");
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore Kill Switch.");
    }
  }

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
            <span>JARVIS v{desktopStatus?.appVersion ?? "0.4.0"}</span>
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
                onClick={() => void handleKillSwitchToggle()}
                title={
                  killSwitch?.active
                    ? "Ripristina operazioni"
                    : "Arresta immediatamente agenti, tool, browser e voce"
                }
              >
                {killSwitch?.active ? <RotateCcw size={13} /> : <ShieldAlert size={13} />}
                {killSwitch?.active ? "Ripristina" : "Stop"}
              </button>
            )}
            <button
              className="icon-button notification"
              aria-label="Notifiche"
              onClick={() => {
                setNotice(true);
                void refreshShellState();
              }}
            >
              <Bell size={17} />
              {unreadCount > 0 && <i />}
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
            v{desktopStatus?.appVersion ?? "0.4.0"}
          </span>
        </footer>
      </div>
      <Dialog open={notice} onOpenChange={setNotice}>
        <DialogContent>
          <DialogTitle>Centro notifiche</DialogTitle>
          <DialogDescription>Stato reale ed eventi locali di JARVIS</DialogDescription>
          <div className="notification-card">
            <WifiOff size={22} />
            <div>
              <strong>
                {backendStatus.connected ? backendBadgeLabel : "Backend non collegato"}
              </strong>
              <p>
                {backendStatus.connected
                  ? backendStatus.message
                  : "Connetti il backend locale per ricevere notifiche proattive reali e approvazioni."}
              </p>
            </div>
          </div>
          {proactiveEvents.length > 0 ? (
            <div className="space-y-2">
              {proactiveEvents.slice(0, 8).map((ev) => (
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
                <button
                  className="button outlined"
                  onClick={() => {
                    void markAllProactiveRead(settings.endpoint).then(() => refreshShellState());
                  }}
                >
                  Segna tutte come lette ({unreadCount})
                </button>
              )}
            </div>
          ) : (
            <p className="muted">Nessun evento proattivo recente.</p>
          )}
        </DialogContent>
      </Dialog>
    </div>
  );
}
