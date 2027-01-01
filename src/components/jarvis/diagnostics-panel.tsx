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
  fetchDiagnosticsFullReport,
  fetchDiagnosticsHealthSummary,
  fetchDiagnosticsTraceDetail,
  fetchDiagnosticsTraces,
  type CdpStatusDto,
  type DiagnosticsHealthSummaryDto,
  type FullDiagnosticsReportDto,
  type TraceDetailDto,
  type TraceStatsDto,
  type TraceSummaryDto,
} from "@/lib/jarvis/diagnostics-api";
import { JARVIS_APP_VERSION } from "@/lib/jarvis/version";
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
  const { settings, backendSessionReady, desktopStatus } = useJarvis();
  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;
  const frontendVersion = desktopStatus?.appVersion ?? JARVIS_APP_VERSION;

  const [traces, setTraces] = useState<TraceSummaryDto[]>([]);
  const [stats, setStats] = useState<TraceStatsDto | null>(null);
  const [health, setHealth] = useState<DiagnosticsHealthSummaryDto | null>(null);
  const [fullReport, setFullReport] = useState<FullDiagnosticsReportDto | null>(null);
  const [fullLoading, setFullLoading] = useState(false);
  const [cdp, setCdp] = useState<CdpStatusDto | null>(null);
  const [filterMode, setFilterMode] = useState<"all" | "errors">("all");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<TraceDetailDto | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [cdpUrl, setCdpUrl] = useState("http://127.0.0.1:9222");
  const [cdpMessage, setCdpMessage] = useState<string | null>(null);

  const runFullDiagnostics = useCallback(async () => {
    if (!canQuery) return;
    setFullLoading(true);
    setErrorMsg(null);
    try {
      const report = await fetchDiagnosticsFullReport(settings.endpoint, frontendVersion);
      setFullReport(report);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Errore esecuzione diagnostica completa.");
    } finally {
      setFullLoading(false);
    }
  }, [canQuery, frontendVersion, settings.endpoint]);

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
    <Panel title={`Diagnostica & Tracing Esecutivo (v${frontendVersion})`}>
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

          <div className="rounded-md border border-border/60 bg-background/30 p-3 text-xs">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <strong>Diagnostica operativa completa (13 sottosistemi · 5 livelli)</strong>
                <p className="muted mt-0.5">
                  {fullReport
                    ? `Ultimo controllo: ${fmtTime(fullReport.checked_at)} · Backend v${fullReport.backend_version} · Frontend v${fullReport.frontend_version ?? frontendVersion}`
                    : "Verifica reale di Ollama, modelli, Tool Registry, dipendenze, compatibilità versioni e sottosistemi."}
                </p>
              </div>
              <button
                type="button"
                className="button primary"
                disabled={fullLoading}
                onClick={() => void runFullDiagnostics()}
              >
                <RefreshCw size={13} className={fullLoading ? "animate-spin" : ""} /> Esegui
                diagnostica completa
              </button>
            </div>

            {fullReport && (
              <div className="mt-3 space-y-3">
                {fullReport.version_match === false && (
                  <div className="demo-notice">
                    {fullReport.version_mismatch_detail ??
                      `Disallineamento versione: backend v${fullReport.backend_version} vs frontend v${fullReport.frontend_version}.`}
                  </div>
                )}

                <div className="flex flex-wrap gap-2">
                  <Badge tone={fullReport.version_match === false ? "amber" : "success"}>
                    Versioni:{" "}
                    {fullReport.version_match === false
                      ? `MISMATCH (be v${fullReport.backend_version} / fe v${fullReport.frontend_version})`
                      : `OK v${fullReport.backend_version}`}
                  </Badge>
                  <Badge tone={fullReport.ollama.available ? "success" : "amber"}>
                    Ollama:{" "}
                    {fullReport.ollama.available
                      ? `attivo (${fullReport.ollama.installed_models.length} modelli)`
                      : "non raggiungibile"}
                  </Badge>
                  <Badge tone={fullReport.tool_registry.total_tools > 0 ? "success" : "amber"}>
                    Tool Registry: {fullReport.tool_registry.total_tools} tool
                  </Badge>
                  <Badge tone={fullReport.task_orchestrator.loaded ? "success" : "amber"}>
                    Orchestrator:{" "}
                    {fullReport.task_orchestrator.loaded
                      ? `${fullReport.task_orchestrator.active_tasks_count ?? 0} task attivi`
                      : "assente"}
                  </Badge>
                  {fullReport.missing_dependencies.core.length > 0 && (
                    <Badge tone="amber">
                      Core mancanti: {fullReport.missing_dependencies.core.join(", ")}
                    </Badge>
                  )}
                  {fullReport.missing_dependencies.optional.length > 0 && (
                    <Badge tone="default">
                      Opzionali mancanti: {fullReport.missing_dependencies.optional.join(", ")}
                    </Badge>
                  )}
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                      <tr className="border-b border-border/50 text-muted-foreground">
                        <th className="py-1 pr-2">Sottosistema</th>
                        <th className="px-2 py-1">Impl.</th>
                        <th className="px-2 py-1">Caric.</th>
                        <th className="px-2 py-1">Disp.</th>
                        <th className="px-2 py-1">Test.</th>
                        <th className="px-2 py-1">Verif.</th>
                        <th className="py-1 pl-2">Note / errori</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(fullReport.subsystems).map(([name, info]) => (
                        <tr key={name} className="border-b border-border/30">
                          <td className="py-1 pr-2 font-mono">{name}</td>
                          <td className="px-2 py-1">{info.implemented ? "✓" : "—"}</td>
                          <td className="px-2 py-1">{info.loaded ? "✓" : "—"}</td>
                          <td className="px-2 py-1">{info.available ? "✓" : "—"}</td>
                          <td className="px-2 py-1">{info.tested ? "✓" : "—"}</td>
                          <td className="px-2 py-1">{info.operationally_verified ? "✓" : "—"}</td>
                          <td className="muted py-1 pl-2">
                            {info.error ||
                              (info.missing_deps && info.missing_deps.length > 0
                                ? `Mancanti: ${info.missing_deps.join(", ")}`
                                : "ok")}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="muted text-[11px]">
                  <strong>Componenti:</strong>{" "}
                  {Object.entries(fullReport.component_versions)
                    .map(([k, v]) => `${k}=${v ?? "mancante"}`)
                    .join(" · ")}
                </div>
                <p className="muted text-[11px]">{fullReport.non_verified_reason_note}</p>
              </div>
            )}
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
