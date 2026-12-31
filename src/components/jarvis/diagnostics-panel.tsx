import { useCallback, useEffect, useState } from "react";
import {
  RefreshCw,
  Trash2,
  Activity,
  Globe,
  Eye,
  ChevronDown,
  ChevronRight,
  Link2,
  Unlink,
} from "lucide-react";
import { useJarvis } from "@/lib/jarvis/store";
import {
  clearDiagnosticsTraces,
  connectBrowserCdp,
  disconnectBrowserCdp,
  fetchBrowserCdpStatus,
  fetchDiagnosticsHealthSummary,
  fetchDiagnosticsTraceDetail,
  fetchDiagnosticsTraces,
  type CdpStatusDto,
  type DiagnosticsHealthSummaryDto,
  type TraceDetailDto,
  type TraceStatsDto,
  type TraceSummaryDto,
} from "@/lib/jarvis/diagnostics-api";
import { Badge, Panel } from "./shared";

function statusTone(status: string): "success" | "amber" | "default" {
  const s = (status || "").toLowerCase();
  if (s === "succeeded" || s === "completed" || s === "ok") return "success";
  if (
    s === "failed" ||
    s === "error" ||
    s === "denied" ||
    s === "partially_completed" ||
    s === "awaiting_permission"
  ) {
    return "amber";
  }
  return "default";
}

function fmtTime(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleTimeString("it-IT", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return iso;
  }
}

export function DiagnosticsPanel() {
  const { settings, backendSessionReady } = useJarvis();
  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const [traces, setTraces] = useState<TraceSummaryDto[]>([]);
  const [stats, setStats] = useState<TraceStatsDto | null>(null);
  const [health, setHealth] = useState<DiagnosticsHealthSummaryDto | null>(null);
  const [cdp, setCdp] = useState<CdpStatusDto | null>(null);
  const [filterMode, setFilterMode] = useState<"all" | "errors">("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<TraceDetailDto | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [cdpUrl, setCdpUrl] = useState("http://127.0.0.1:9222");
  const [cdpMessage, setCdpMessage] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    if (!canQuery) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const [traceRes, healthRes, cdpRes] = await Promise.all([
        fetchDiagnosticsTraces(settings.endpoint, {
          limit: 40,
          hasError: filterMode === "errors" ? true : undefined,
        }),
        fetchDiagnosticsHealthSummary(settings.endpoint),
        fetchBrowserCdpStatus(settings.endpoint),
      ]);
      setTraces(traceRes.traces);
      setStats(traceRes.stats);
      setHealth(healthRes);
      setCdp(cdpRes);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Errore lettura diagnostica.");
    } finally {
      setLoading(false);
    }
  }, [canQuery, filterMode, settings.endpoint]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const toggleDetail = async (requestId: string) => {
    if (selectedId === requestId) {
      setSelectedId(null);
      setDetail(null);
      return;
    }
    setSelectedId(requestId);
    setDetail(null);
    if (!canQuery) return;
    try {
      const res = await fetchDiagnosticsTraceDetail(settings.endpoint, requestId);
      setDetail(res.trace);
    } catch (err) {
      setErrorMsg(
        err instanceof Error ? err.message : "Impossibile caricare i dettagli della traccia.",
      );
    }
  };

  const handleClear = async () => {
    if (!canQuery) return;
    try {
      await clearDiagnosticsTraces(settings.endpoint);
      setSelectedId(null);
      setDetail(null);
      await refresh();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Impossibile svuotare le tracce.");
    }
  };

  const handleConnectCdp = async () => {
    if (!canQuery) return;
    setCdpMessage(null);
    try {
      const res = await connectBrowserCdp(settings.endpoint, cdpUrl.trim(), true);
      setCdpMessage(
        res.ok ? `Collegato via CDP (${res.endpoint ?? cdpUrl}).` : res.error || res.status,
      );
      await refresh();
    } catch (err) {
      setCdpMessage(err instanceof Error ? err.message : "Errore connessione CDP.");
    }
  };

  const handleDisconnectCdp = async () => {
    if (!canQuery) return;
    setCdpMessage(null);
    try {
      await disconnectBrowserCdp(settings.endpoint);
      setCdpMessage("Sessione CDP scollegata. Il browser personale è rimasto aperto.");
      await refresh();
    } catch (err) {
      setCdpMessage(err instanceof Error ? err.message : "Errore disconnessione CDP.");
    }
  };

  const perceptionVision = Boolean(health?.perception?.vision_localizer_configured);
  const browserMode = String(cdp?.browser_mode ?? health?.browser?.browser_mode ?? "none");

  return (
    <Panel title="Diagnostica & Tracing Esecutivo (v0.6.0)">
      {!canQuery ? (
        <div className="empty-state">
          Collega il backend locale per ispezionare tracce strutturate, stato vision e collegamento
          browser CDP.
        </div>
      ) : (
        <div className="space-y-4 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Badge tone="default">
                <Activity size={12} className="mr-1 inline" /> Tracce: {stats?.total_traces ?? 0}
              </Badge>
              <Badge tone={stats && stats.errors > 0 ? "amber" : "success"}>
                Errori: {stats?.errors ?? 0}
              </Badge>
              <Badge tone={perceptionVision ? "success" : "amber"}>
                <Eye size={12} className="mr-1 inline" /> Vision:{" "}
                {perceptionVision ? "collegata" : "non configurata"}
              </Badge>
              <Badge tone={browserMode === "cdp_attached" ? "success" : "default"}>
                <Globe size={12} className="mr-1 inline" /> Browser: {browserMode}
              </Badge>
              <Badge tone={health?.orchestrator_attached ? "success" : "amber"}>
                Orchestrator: {health?.orchestrator_attached ? "connesso" : "assente"}
              </Badge>
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className={`button ${filterMode === "all" ? "primary" : "outlined"}`}
                onClick={() => setFilterMode("all")}
              >
                Tutte
              </button>
              <button
                type="button"
                className={`button ${filterMode === "errors" ? "primary" : "outlined"}`}
                onClick={() => setFilterMode("errors")}
              >
                Solo errori
              </button>
              <button
                type="button"
                className="button outlined"
                disabled={loading}
                onClick={() => void refresh()}
              >
                <RefreshCw size={13} className={loading ? "animate-spin" : ""} /> Aggiorna
              </button>
              <button type="button" className="button outlined" onClick={() => void handleClear()}>
                <Trash2 size={13} /> Pulisci
              </button>
            </div>
          </div>

          <div className="rounded-md border border-border/60 bg-background/30 p-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <strong>Collegamento Browser Chrome/Edge (CDP opt-in loopback)</strong>
                <p className="muted mt-0.5">
                  JARVIS non accede al profilo personale senza consenso esplicito. Avvia il browser
                  con <code>--remote-debugging-port=9222</code> e premi Collega.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <input
                  type="text"
                  value={cdpUrl}
                  onChange={(e) => setCdpUrl(e.target.value)}
                  className="rounded border border-border bg-background px-2 py-1 text-xs"
                  aria-label="Endpoint CDP locale"
                  disabled={Boolean(cdp?.attached)}
                />
                {cdp?.attached ? (
                  <button
                    type="button"
                    className="button outlined"
                    onClick={() => void handleDisconnectCdp()}
                  >
                    <Unlink size={13} /> Scollega CDP
                  </button>
                ) : (
                  <button
                    type="button"
                    className="button primary"
                    onClick={() => void handleConnectCdp()}
                  >
                    <Link2 size={13} /> Collega browser
                  </button>
                )}
              </div>
            </div>
            {cdpMessage && <p className="muted mt-2">{cdpMessage}</p>}
          </div>

          {errorMsg && <div className="demo-notice">{errorMsg}</div>}

          {traces.length === 0 ? (
            <div className="empty-state">
              Nessuna traccia registrata. Invia una richiesta in Conversazione per osservare
              l&apos;intero ciclo di esecuzione.
            </div>
          ) : (
            <div className="space-y-2">
              {traces.map((tr) => {
                const isOpen = selectedId === tr.request_id;
                return (
                  <div
                    key={tr.request_id}
                    className="rounded-md border border-border/60 bg-background/40 text-xs"
                  >
                    <button
                      type="button"
                      className="flex w-full items-center justify-between gap-3 p-3 text-left"
                      onClick={() => void toggleDetail(tr.request_id)}
                    >
                      <div className="flex min-w-0 items-center gap-2">
                        {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                        <Badge tone={statusTone(tr.final_status)}>{tr.final_status}</Badge>
                        <span className="truncate font-medium">
                          {tr.user_preview || `Richiesta ${tr.request_id.slice(0, 8)}`}
                        </span>
                      </div>
                      <div className="muted flex shrink-0 items-center gap-3">
                        {tr.selected_model && <span>{tr.selected_model}</span>}
                        {tr.tools_used.length > 0 && <span>{tr.tools_used.join(", ")}</span>}
                        <span>{tr.event_count} ev</span>
                        <span>{fmtTime(tr.started_at)}</span>
                      </div>
                    </button>
                    {isOpen && (
                      <div className="border-t border-border/50 p-3">
                        {!detail ? (
                          <p className="muted">Caricamento timeline...</p>
                        ) : (
                          <div className="space-y-2">
                            <p className="muted font-mono text-[11px]">
                              request_id={detail.request_id}
                              {detail.task_id ? ` · task_id=${detail.task_id}` : ""}
                            </p>
                            {detail.events.map((ev) => (
                              <div
                                key={ev.event_id}
                                className="rounded border border-border/40 bg-background/50 p-2"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex items-center gap-2">
                                    <Badge tone={statusTone(ev.status)}>{ev.event_type}</Badge>
                                    <span className="font-mono text-[11px]">{ev.component}</span>
                                    <span>{ev.summary}</span>
                                  </div>
                                  <span className="muted font-mono text-[11px]">
                                    {ev.duration_ms !== null ? `${ev.duration_ms} ms · ` : ""}
                                    {fmtTime(ev.timestamp)}
                                  </span>
                                </div>
                                {Object.keys(ev.data).length > 0 && (
                                  <pre className="muted mt-1 overflow-x-auto text-[10px]">
                                    {JSON.stringify(ev.data, null, 2)}
                                  </pre>
                                )}
                              </div>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </Panel>
  );
}
