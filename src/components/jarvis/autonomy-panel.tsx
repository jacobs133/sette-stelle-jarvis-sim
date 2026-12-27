import { useCallback, useEffect, useState } from "react";
import { Wrench, Globe, ShieldAlert, RefreshCw, RotateCcw } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  closeIsolatedBrowser,
  fetchToolInvocations,
  fetchToolsCatalog,
  fetchWebStatus,
  resetGlobalKillSwitch,
  triggerGlobalKillSwitch,
  type KillSwitchStatusDto,
  type ToolCatalogItemDto,
  type ToolInvocationDto,
  type WebStatusDto,
} from "@/lib/jarvis/autonomy-api";
import { Panel, Badge } from "./shared";

export function AutonomyPanel() {
  const { settings, backendSessionReady } = useJarvis();
  const [tab, setTab] = useState<"tools" | "web" | "history">("tools");
  const [tools, setTools] = useState<ToolCatalogItemDto[]>([]);
  const [invocations, setInvocations] = useState<ToolInvocationDto[]>([]);
  const [webStatus, setWebStatus] = useState<WebStatusDto | null>(null);
  const [killSwitch, setKillSwitch] = useState<KillSwitchStatusDto | null>(null);
  const [loading, setLoading] = useState(false);

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const load = useCallback(async () => {
    if (!canQuery) return;
    setLoading(true);
    try {
      const [cat, inv, web] = await Promise.all([
        fetchToolsCatalog(settings.endpoint),
        fetchToolInvocations(settings.endpoint, 25),
        fetchWebStatus(settings.endpoint),
      ]);
      setTools(cat.tools);
      setKillSwitch(cat.kill_switch);
      setInvocations(inv.items);
      setWebStatus(web);
    } catch {
      /* backend offline o in riavvio */
    } finally {
      setLoading(false);
    }
  }, [canQuery, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleKillToggle() {
    if (!canQuery) return;
    try {
      if (killSwitch?.active) {
        const res = await resetGlobalKillSwitch(settings.endpoint);
        setKillSwitch(res);
        toast.success("Kill Switch disattivato: operazioni ripristinate.");
      } else {
        const res = await triggerGlobalKillSwitch(
          settings.endpoint,
          "Arresto di emergenza da pannello Sistema",
        );
        setKillSwitch(res);
        toast.error("Kill Switch attivo: agenti, tool, browser e ascolto fermati.");
      }
      await load();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Errore Kill Switch.");
    }
  }

  return (
    <Panel
      title="Strumenti, Web & Kill Switch"
      extra={
        canQuery ? (
          <div className="flex items-center gap-2">
            <button
              type="button"
              className={`button ${killSwitch?.active ? "primary" : "outlined"}`}
              onClick={() => void handleKillToggle()}
            >
              {killSwitch?.active ? <RotateCcw size={14} /> : <ShieldAlert size={14} />}
              {killSwitch?.active ? "Ripristina Kill Switch" : "Kill Switch globale"}
            </button>
            <button
              type="button"
              className="button outlined"
              onClick={() => void load()}
              disabled={loading}
            >
              <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna
            </button>
          </div>
        ) : undefined
      }
    >
      {!canQuery ? (
        <div className="empty-state">
          Collega il backend locale per consultare tool registrati, browser isolato e Kill Switch
          globale.
        </div>
      ) : (
        <div className="space-y-4">
          <div className="filters">
            <button
              className={`filter ${tab === "tools" ? "selected" : ""}`}
              onClick={() => setTab("tools")}
            >
              <Wrench size={13} className="mr-1 inline" /> Tool ({tools.length})
            </button>
            <button
              className={`filter ${tab === "web" ? "selected" : ""}`}
              onClick={() => setTab("web")}
            >
              <Globe size={13} className="mr-1 inline" /> Web & Browser isolato
            </button>
            <button
              className={`filter ${tab === "history" ? "selected" : ""}`}
              onClick={() => setTab("history")}
            >
              Invocazioni recenti ({invocations.length})
            </button>
          </div>

          {killSwitch?.active && (
            <div className="rounded-md border border-red-500/50 bg-red-500/10 p-3 text-xs">
              <strong>Kill Switch attivo</strong> —{" "}
              {killSwitch.reason ?? "Arresto di emergenza in corso"}. Nessun tool, agente o ascolto
              può essere avviato finché non ripristini manualmente.
            </div>
          )}

          {tab === "tools" && (
            <div className="space-y-2">
              {tools.map((tool) => (
                <div
                  key={tool.name}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 bg-background/40 p-2.5 text-xs"
                >
                  <div>
                    <strong>{tool.name}</strong> <span className="muted">— {tool.title}</span>
                    <p className="muted mt-0.5">{tool.description}</p>
                    {!tool.availability.available && tool.availability.reason && (
                      <p className="mt-0.5 text-amber-400">{tool.availability.reason}</p>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Badge
                      tone={
                        tool.risk_level === "high"
                          ? "danger"
                          : tool.risk_level === "medium"
                            ? "amber"
                            : "default"
                      }
                    >
                      {tool.risk_level.toUpperCase()}
                    </Badge>
                    <Badge tone={tool.availability.available ? "success" : "amber"}>
                      {tool.availability.available ? "Disponibile" : "Non disp."}
                    </Badge>
                  </div>
                </div>
              ))}
            </div>
          )}

          {tab === "web" && webStatus && (
            <div className="space-y-3 text-xs">
              <div className="system-row">
                <span>Accesso a Internet</span>
                <Badge tone={webStatus.internet_enabled ? "amber" : "success"}>
                  {webStatus.internet_enabled
                    ? "Abilitato (controllato)"
                    : "Disabilitato per default"}
                </Badge>
              </div>
              <div className="system-row">
                <span>Provider ricerca SearXNG</span>
                <Badge tone={webStatus.search.configured ? "success" : "default"}>
                  {webStatus.search.configured ? "Configurato" : "Opzionale / assente"}
                </Badge>
              </div>
              {webStatus.search.reason && <p className="muted">{webStatus.search.reason}</p>}
              <div className="system-row">
                <span>Browser isolato ({webStatus.browser.browser_kind ?? "non rilevato"})</span>
                <Badge tone={webStatus.browser.available ? "success" : "amber"}>
                  {webStatus.browser.available ? "Pronto" : "Non disponibile"}
                </Badge>
              </div>
              <p className="muted">
                Profilo dedicato: {webStatus.browser.profile_dir ?? "n/d"} (isolato dalle sessioni
                personali).
              </p>
              {webStatus.browser.reason && (
                <p className="text-amber-400">{webStatus.browser.reason}</p>
              )}
              {webStatus.browser.session_open && (
                <button
                  className="button outlined"
                  onClick={() => {
                    void closeIsolatedBrowser(settings.endpoint).then(() => {
                      toast.success("Browser isolato chiuso.");
                      void load();
                    });
                  }}
                >
                  Chiudi sessione browser
                </button>
              )}
            </div>
          )}

          {tab === "history" && (
            <div className="space-y-2 text-xs">
              {invocations.length === 0 ? (
                <p className="muted">Nessuna invocazione tool registrata in operations.db.</p>
              ) : (
                invocations.map((inv) => (
                  <div
                    key={inv.id}
                    className="rounded-md border border-border/60 bg-background/40 p-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <strong>
                        {inv.tool_name} <span className="muted">({inv.agent_id})</span>
                      </strong>
                      <div className="flex items-center gap-1.5">
                        <Badge
                          tone={
                            inv.status === "succeeded"
                              ? "success"
                              : inv.status === "awaiting_approval"
                                ? "amber"
                                : "danger"
                          }
                        >
                          {inv.status}
                        </Badge>
                        {inv.tainted && <Badge tone="amber">tainted</Badge>}
                      </div>
                    </div>
                    {inv.output_summary && <p className="muted mt-1">{inv.output_summary}</p>}
                    {inv.error && <p className="connection-result mt-1">{inv.error}</p>}
                  </div>
                ))
              )}
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}
