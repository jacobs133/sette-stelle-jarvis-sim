import { useCallback, useEffect, useState } from "react";
import { Monitor, RefreshCw, ShieldAlert, Globe, AppWindow } from "lucide-react";
import { useJarvis } from "@/lib/jarvis/store";
import { fetchComputerStatus, type ComputerStatusDto } from "@/lib/jarvis/autonomy-api";
import { Panel, Badge } from "./shared";

export function ComputerActivityPanel() {
  const { settings, backendSessionReady } = useJarvis();
  const [status, setStatus] = useState<ComputerStatusDto | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const load = useCallback(async () => {
    if (!canQuery) {
      setStatus(null);
      setError("");
      return;
    }
    setLoading(true);
    setError("");
    try {
      const res = await fetchComputerStatus(settings.endpoint);
      setStatus(res);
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
              </div>
              <div className="rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center gap-2 font-medium">
                  <ShieldAlert size={14} /> Approvazioni HIGH in attesa
                </div>
                <p className="mt-1 text-sm font-semibold">{status.pending_approvals}</p>
              </div>
            </div>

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
          </>
        )}
      </div>
    </Panel>
  );
}
