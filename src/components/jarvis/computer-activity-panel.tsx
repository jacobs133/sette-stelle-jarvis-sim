import { useCallback, useEffect, useState } from "react";
import { Monitor, RefreshCw, ShieldAlert, Globe, AppWindow, Clock, X } from "lucide-react";
import { useJarvis } from "@/lib/jarvis/store";
import {
  cancelScheduledItem,
  fetchComputerStatus,
  fetchScheduledItems,
  type ComputerStatusDto,
  type ScheduledItemDto,
} from "@/lib/jarvis/autonomy-api";
import { Panel, Badge } from "./shared";

const SCHEDULED_KIND_LABELS: Record<string, string> = {
  timer: "Timer",
  reminder: "Promemoria",
  download_watch: "Download",
  task_monitor: "Monitor",
};

export function ComputerActivityPanel() {
  const { settings, backendSessionReady } = useJarvis();
  const [status, setStatus] = useState<ComputerStatusDto | null>(null);
  const [scheduled, setScheduled] = useState<ScheduledItemDto[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const load = useCallback(async () => {
    if (!canQuery) {
      setStatus(null);
      setScheduled([]);
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const [res, schedRes] = await Promise.all([
        fetchComputerStatus(settings.endpoint),
        fetchScheduledItems(settings.endpoint, "scheduled", 20).catch(() => ({ items: [] })),
      ]);
      setStatus(res);
      setScheduled(schedRes.items ?? []);
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Impossibile leggere lo stato Computer Activity.",
      );
    } finally {
      setLoading(false);
    }
  }, [canQuery, settings.endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleCancelScheduled(itemId: string) {
    try {
      await cancelScheduledItem(settings.endpoint, itemId);
      setScheduled((prev) => prev.filter((item) => item.id !== itemId));
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Impossibile annullare il monitoraggio pianificato.",
      );
    }
  }

  const availableTools = status ? status.tools.filter((t) => t.available).length : 0;

  return (
    <Panel
      title="Computer Activity & Automazione PC (reale)"
      extra={
        <button
          className="button outlined"
          onClick={() => void load()}
          disabled={!canQuery || loading}
        >
          <RefreshCw size={13} className={loading ? "animate-spin" : ""} /> Aggiorna
        </button>
      }
    >
      <div className="space-y-4 p-4">
        {!canQuery && (
          <p className="muted text-xs">
            Backend non connesso: stato degli adattatori PC non disponibile.
          </p>
        )}
        {error && (
          <p className="connection-result text-xs" role="alert">
            {error}
          </p>
        )}
        {status && (
          <>
            <div className="grid gap-3 md:grid-cols-4">
              <div className="rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-2 font-medium">
                  <Monitor size={14} /> Piattaforma
                </div>
                <p className="mt-1 text-sm font-semibold">{status.platform}</p>
                {status.perception_available !== undefined && (
                  <p className="muted mt-0.5">
                    Percezione UIA: {status.perception_available ? "attiva" : "solo Windows"}
                  </p>
                )}
                {status.perception && (
                  <p className="muted mt-0.5">
                    Monitor: {status.perception.monitor_count ?? 0} · Memoria schermo:{" "}
                    {status.perception.screen_memory_count ?? 0}
                    {status.perception.dpi_scaling
                      ? ` · DPI ${status.perception.dpi_scaling}x`
                      : ""}
                  </p>
                )}
              </div>
              <div className="rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-2 font-medium">
                  <AppWindow size={14} /> App rilevate
                </div>
                <p className="mt-1 text-sm font-semibold">{status.discovered_apps_count}</p>
              </div>
              <div className="rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-2 font-medium">
                  <Globe size={14} /> Browser isolato
                </div>
                <p className="mt-1">
                  <Badge tone={status.browser.available ? "success" : "amber"}>
                    {status.browser.available ? "Disponibile" : "Non disponibile"}
                  </Badge>
                </p>
                {(status.browser.tabs_count !== undefined ||
                  status.browser.downloads_count !== undefined) && (
                  <p className="muted mt-1">
                    Schede: {status.browser.tabs_count ?? 0} · Download:{" "}
                    {status.browser.downloads_count ?? 0}
                  </p>
                )}
              </div>
              <div className="rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-2 font-medium">
                  <ShieldAlert size={14} /> Approvazioni HIGH in attesa
                </div>
                <p className="mt-1 text-sm font-semibold">{status.pending_approvals}</p>
                <p className="muted mt-0.5">
                  Timer/Monitor attivi: {status.scheduled_count ?? scheduled.length}
                </p>
              </div>
            </div>

            {scheduled.length > 0 && (
              <div>
                <h4 className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide">
                  <Clock size={13} /> Timer, promemoria e monitoraggi attivi ({scheduled.length})
                </h4>
                <div className="space-y-2">
                  {scheduled.map((item) => (
                    <div
                      key={item.id}
                      className="flex items-center justify-between gap-2 rounded-md border border-border/50 bg-background/30 p-2 text-xs"
                    >
                      <div>
                        <strong>{item.title}</strong>
                        <span className="ml-2">
                          <Badge tone="cyan">{SCHEDULED_KIND_LABELS[item.kind] ?? item.kind}</Badge>
                        </span>
                        {item.due_at && (
                          <p className="muted mt-0.5">
                            Scadenza: {new Date(item.due_at).toLocaleString("it-IT")}
                          </p>
                        )}
                      </div>
                      <button
                        type="button"
                        className="icon-button"
                        aria-label={`Annulla ${item.title}`}
                        onClick={() => void handleCancelScheduled(item.id)}
                      >
                        <X size={14} />
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div>
              <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide">
                Disponibilità strumenti ({availableTools} / {status.tools.length})
              </h4>
              <div className="grid gap-2 md:grid-cols-2">
                {status.tools.map((tool) => (
                  <div
                    key={tool.name}
                    className="flex items-start justify-between gap-2 rounded-md border border-border/50 bg-background/30 p-2 text-xs"
                  >
                    <div>
                      <strong>{tool.title}</strong>
                      <p className="muted">{tool.name}</p>
                      <p className="muted mt-0.5">{tool.reason}</p>
                    </div>
                    <Badge tone={tool.available ? "success" : "amber"}>
                      {tool.available ? "Attivo" : "Non disp."}
                    </Badge>
                  </div>
                ))}
              </div>
            </div>
            {status.app_adapters && status.app_adapters.length > 0 && (
              <div>
                <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide">
                  Adattatori applicativi ({status.app_adapters.length})
                </h4>
                <div className="grid gap-2 md:grid-cols-2">
                  {status.app_adapters.map((adapter) => (
                    <div
                      key={adapter.app_id}
                      className="flex items-start justify-between gap-2 rounded-md border border-border/50 bg-background/30 p-2 text-xs"
                    >
                      <div>
                        <strong>{adapter.display_name}</strong>
                        <p className="muted mt-0.5">
                          Azioni: {adapter.supported_actions.slice(0, 5).join(", ")}
                        </p>
                        {adapter.draft_only && (
                          <p className="muted mt-0.5">Solo bozza locale (invio manuale)</p>
                        )}
                      </div>
                      <Badge tone={adapter.availability.available ? "success" : "amber"}>
                        {adapter.availability.available ? "Pronto" : "Solo Win"}
                      </Badge>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}
