import { useCallback, useEffect, useState } from "react";
import {
  CheckCircle2,
  Cpu,
  FolderLock,
  History,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  XCircle,
} from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  checkPathGuard,
  decideApproval,
  fetchApprovals,
  fetchAuditEvents,
  fetchAuditSummary,
  fetchPermissionGrants,
  fetchPermissionPolicies,
  fetchResourceLeases,
  releaseResourceLease,
  revokeAllPermissionGrants,
  revokePermissionGrant,
  updatePermissionPolicy,
  type ApprovalDto,
  type AuditEventDto,
  type AuditSummaryDto,
  type PathCheckResultDto,
  type PermissionGrantDto,
  type PermissionPolicyDto,
  type PolicyDecision,
  type ResourceLeaseDto,
  type ResourcesStatusDto,
} from "@/lib/jarvis/permissions-api";
import { Badge, Panel, date as formatDate } from "./shared";

type TabId = "permissions" | "resources" | "audit" | "pathguard";

function riskTone(risk: string): string {
  if (risk === "high") return "red";
  if (risk === "medium") return "amber";
  return "success";
}

function severityTone(sev: string): string {
  if (sev === "critical" || sev === "error") return "red";
  if (sev === "warning") return "amber";
  return "default";
}

export function GovernancePanel({
  resourcesStatus,
  onResourcesRefresh,
}: {
  resourcesStatus: ResourcesStatusDto | null;
  onResourcesRefresh: () => Promise<void>;
}) {
  const { settings, backendSessionReady, lastEvent } = useJarvis();
  const [tab, setTab] = useState<TabId>("permissions");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [policies, setPolicies] = useState<PermissionPolicyDto[]>([]);
  const [grants, setGrants] = useState<PermissionGrantDto[]>([]);
  const [approvals, setApprovals] = useState<ApprovalDto[]>([]);
  const [leasesHistory, setLeasesHistory] = useState<ResourceLeaseDto[]>([]);
  const [auditEvents, setAuditEvents] = useState<AuditEventDto[]>([]);
  const [auditSummary, setAuditSummary] = useState<AuditSummaryDto | null>(null);
  const [auditSeverity, setAuditSeverity] = useState<string>("all");
  const [auditSearch, setAuditSearch] = useState("");

  const [probePath, setProbePath] = useState("");
  const [probeMode, setProbeMode] = useState<"read" | "write" | "delete" | "list">("read");
  const [probeResult, setProbeResult] = useState<PathCheckResultDto | null>(null);

  const canQuery = settings.adapter === "http" && !settings.offline && backendSessionReady;

  const refreshAll = useCallback(async () => {
    if (!canQuery) return;
    setLoading(true);
    setError("");
    try {
      const [polRes, grantRes, appRes, leaseRes, audRes, sumRes] = await Promise.all([
        fetchPermissionPolicies(settings.endpoint),
        fetchPermissionGrants(settings.endpoint, false),
        fetchApprovals(settings.endpoint),
        fetchResourceLeases(settings.endpoint),
        fetchAuditEvents(settings.endpoint, {
          limit: 60,
          severity: auditSeverity,
          search: auditSearch,
        }),
        fetchAuditSummary(settings.endpoint),
      ]);
      setPolicies(polRes.policies);
      setGrants(grantRes.grants);
      setApprovals(appRes.approvals);
      setLeasesHistory(leaseRes.history);
      setAuditEvents(audRes.events);
      setAuditSummary(sumRes);
      await onResourcesRefresh();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Impossibile caricare permessi, risorse e audit log.",
      );
    } finally {
      setLoading(false);
    }
  }, [auditSearch, auditSeverity, canQuery, onResourcesRefresh, settings.endpoint]);

  useEffect(() => {
    void refreshAll();
  }, [refreshAll]);

  // Aggiorna in tempo reale quando arrivano eventi di sicurezza o lease via SSE (F1 EventBus).
  useEffect(() => {
    if (!lastEvent || !canQuery) return;
    if (lastEvent.event.startsWith("security.") || lastEvent.event === "resources.lease_changed") {
      void refreshAll();
    }
  }, [canQuery, lastEvent, refreshAll]);

  const handlePolicyDecision = async (scope: string, decision: PolicyDecision) => {
    try {
      await updatePermissionPolicy(settings.endpoint, scope, { decision });
      toast.success(`Policy "${scope}" aggiornata.`);
      await refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Aggiornamento policy rifiutato.");
    }
  };

  const handleRevokeGrant = async (grantId: string) => {
    try {
      await revokePermissionGrant(settings.endpoint, grantId);
      toast.success("Grant revocato immediatamente.");
      await refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Impossibile revocare il grant.");
    }
  };

  const handleRevokeAll = async () => {
    try {
      const res = await revokeAllPermissionGrants(settings.endpoint);
      toast.success(`Revocati ${res.revoked_count} grant attivi.`);
      await refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Impossibile revocare i grant.");
    }
  };

  const handleApprovalDecision = async (approvalId: string, approve: boolean) => {
    try {
      await decideApproval(settings.endpoint, approvalId, { approve });
      toast.success(
        approve ? "Operazione approvata (singola esecuzione)." : "Operazione rifiutata.",
      );
      await refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Impossibilità registrare la decisione.");
    }
  };

  const handleReleaseLease = async (leaseId: string) => {
    try {
      await releaseResourceLease(settings.endpoint, leaseId);
      toast.success("Lease GPU rilasciata.");
      await refreshAll();
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Impossibile rilasciare la lease.");
    }
  };

  const handlePathCheck = async () => {
    if (!probePath.trim()) return;
    try {
      const res = await checkPathGuard(settings.endpoint, probePath.trim(), probeMode);
      setProbeResult(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "Verifica Path Guard fallita.");
    }
  };

  const pendingApprovals = approvals.filter((a) => a.status === "pending");

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-2">
          <button
            type="button"
            className={`button ${tab === "permissions" ? "primary" : "outlined"}`}
            onClick={() => setTab("permissions")}
          >
            <ShieldCheck size={15} /> Autorizzazioni{" "}
            {pendingApprovals.length > 0 ? `(${pendingApprovals.length})` : ""}
          </button>
          <button
            type="button"
            className={`button ${tab === "resources" ? "primary" : "outlined"}`}
            onClick={() => setTab("resources")}
          >
            <Cpu size={15} /> GPU & Lease ({resourcesStatus?.active_leases.length ?? 0})
          </button>
          <button
            type="button"
            className={`button ${tab === "audit" ? "primary" : "outlined"}`}
            onClick={() => setTab("audit")}
          >
            <History size={15} /> Audit Log ({auditSummary?.total ?? 0})
          </button>
          <button
            type="button"
            className={`button ${tab === "pathguard" ? "primary" : "outlined"}`}
            onClick={() => setTab("pathguard")}
          >
            <FolderLock size={15} /> Path Guard
          </button>
        </div>
        <button
          type="button"
          className="button outlined"
          disabled={loading || !canQuery}
          onClick={() => void refreshAll()}
        >
          <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna
        </button>
      </div>

      {!canQuery ? (
        <Panel title="Sicurezza e Risorse (F2)">
          <div className="empty-state">
            Collega il backend locale autenticato per consultare autorizzazioni, lease GPU e audit
            log reale.
          </div>
        </Panel>
      ) : null}

      {error ? (
        <div className="demo-notice">
          <ShieldAlert size={16} /> {error}
        </div>
      ) : null}

      {canQuery && tab === "permissions" ? (
        <div className="space-y-4">
          <Panel
            title={`Conferme pendenti (${pendingApprovals.length})`}
            extra={
              <Badge tone={pendingApprovals.length > 0 ? "amber" : "success"}>
                {pendingApprovals.length > 0 ? "Azione richiesta" : "Nessuna attesa"}
              </Badge>
            }
          >
            {pendingApprovals.length === 0 ? (
              <div className="empty-state">Nessuna operazione in attesa di conferma esplicita.</div>
            ) : (
              <div className="space-y-3 p-4">
                {pendingApprovals.map((item) => (
                  <div key={item.id} className="rounded-lg border border-border/60 p-3 space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge tone={riskTone(item.risk_level)}>
                          {item.risk_level.toUpperCase()}
                        </Badge>
                        <strong>{item.tool_name}</strong>
                        {item.tainted ? <Badge tone="red">Dati esterni (tainted)</Badge> : null}
                      </div>
                      <span className="muted text-xs">{formatDate(item.created_at)}</span>
                    </div>
                    <div className="text-sm">{item.target_summary}</div>
                    <div className="muted text-xs">{item.reason}</div>
                    {item.risk_level === "high" ? (
                      <div className="text-xs text-amber-400">
                        Operazione HIGH: approvazione monouso solo da interfaccia grafica (mai
                        vocale né permanente).
                      </div>
                    ) : null}
                    <div className="flex gap-2 pt-1">
                      <button
                        type="button"
                        className="button primary"
                        onClick={() => void handleApprovalDecision(item.id, true)}
                      >
                        <CheckCircle2 size={14} /> Approva una volta
                      </button>
                      <button
                        type="button"
                        className="button outlined"
                        onClick={() => void handleApprovalDecision(item.id, false)}
                      >
                        <XCircle size={14} /> Rifiuta
                      </button>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Panel>

          <div className="content-grid">
            <Panel
              title={`Grant attivi (${grants.length})`}
              extra={
                grants.length > 0 ? (
                  <button
                    type="button"
                    className="button outlined text-xs"
                    onClick={() => void handleRevokeAll()}
                  >
                    <Trash2 size={13} /> Revoca tutti
                  </button>
                ) : (
                  <Badge tone="muted">0 attivi</Badge>
                )
              }
            >
              {grants.length === 0 ? (
                <div className="empty-state">
                  Nessun grant temporaneo attivo. Le operazioni sensibili restano bloccate finché
                  non le autorizzi.
                </div>
              ) : (
                <div className="space-y-2 p-4">
                  {grants.map((g) => (
                    <div
                      key={g.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/50 p-2.5"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <Badge tone={riskTone(g.risk_level)}>{g.risk_level.toUpperCase()}</Badge>
                          <span className="font-medium text-sm">{g.scope}</span>
                        </div>
                        <div className="muted text-xs truncate">{g.target_pattern}</div>
                        <div className="muted text-xs">
                          Usi: {g.uses_count}
                          {g.max_uses ? `/${g.max_uses}` : ""} · Scade:{" "}
                          {g.expires_at ? formatDate(g.expires_at) : "Sessione"}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="button outlined text-xs"
                        onClick={() => void handleRevokeGrant(g.id)}
                      >
                        Revoca
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </Panel>

            <Panel title="Policy deterministiche per scope">
              <div className="space-y-2 p-4">
                {policies.map((p) => {
                  const highScope = p.risk_level === "high";
                  return (
                    <div
                      key={p.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/50 p-2.5"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <span className="font-medium text-sm">{p.scope}</span>
                          <Badge tone={riskTone(p.risk_level)}>{p.risk_level.toUpperCase()}</Badge>
                        </div>
                        <div className="muted text-xs">{p.description}</div>
                      </div>
                      <div className="flex gap-1">
                        {(["allow", "ask", "deny"] as PolicyDecision[]).map((dec) => {
                          const disabled = highScope && dec === "allow";
                          const active = p.decision === dec;
                          return (
                            <button
                              key={dec}
                              type="button"
                              disabled={disabled}
                              title={
                                disabled
                                  ? "Gli scope HIGH non possono essere impostati su auto-allow."
                                  : `Imposta policy ${dec}`
                              }
                              className={`button text-xs ${active ? "primary" : "outlined"}`}
                              onClick={() => void handlePolicyDecision(p.scope, dec)}
                            >
                              {dec}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  );
                })}
              </div>
            </Panel>
          </div>
        </div>
      ) : null}

      {canQuery && tab === "resources" && resourcesStatus ? (
        <div className="content-grid">
          <Panel title="Lease GPU / CPU attive">
            {resourcesStatus.active_leases.length === 0 ? (
              <div className="empty-state">Nessuna lease attiva al momento.</div>
            ) : (
              <div className="space-y-2 p-4">
                {resourcesStatus.active_leases.map((lease) => (
                  <div
                    key={lease.id}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/50 p-2.5"
                  >
                    <div>
                      <div className="flex items-center gap-2">
                        <Badge tone="success">{lease.workload}</Badge>
                        <strong className="text-sm">{lease.model ?? lease.owner}</strong>
                      </div>
                      <div className="muted text-xs">
                        VRAM riservata: {lease.vram_reserved_gb.toFixed(1)} GB · Priorità:{" "}
                        {lease.priority}
                        {lease.recommended_num_ctx
                          ? ` · num_ctx: ${lease.recommended_num_ctx}`
                          : ""}
                      </div>
                    </div>
                    <button
                      type="button"
                      className="button outlined text-xs"
                      onClick={() => void handleReleaseLease(lease.id)}
                    >
                      Rilascia
                    </button>
                  </div>
                ))}
              </div>
            )}
          </Panel>

          <Panel title="Budget VRAM & Modelli residenti Ollama">
            <div className="system-row">
              <span>Margine sicurezza VRAM</span>
              <strong>{resourcesStatus.budget.safety_margin_gb.toFixed(1)} GB</strong>
            </div>
            <div className="system-row">
              <span>Riservata da lease attive</span>
              <strong>{resourcesStatus.budget.reserved_by_leases_gb.toFixed(1)} GB</strong>
            </div>
            <div className="system-row">
              <span>Stimata residente Ollama</span>
              <strong>{resourcesStatus.budget.ollama_resident_estimated_gb.toFixed(1)} GB</strong>
            </div>
            <div className="system-row">
              <span>Disponibile per nuova lease</span>
              <strong>
                {resourcesStatus.budget.estimated_free_for_new_lease_gb !== null
                  ? `${resourcesStatus.budget.estimated_free_for_new_lease_gb.toFixed(1)} GB`
                  : "Non disponibile"}
              </strong>
            </div>
            <div className="system-row">
              <span>Richieste in coda</span>
              <strong>{resourcesStatus.queue.length}</strong>
            </div>
            {resourcesStatus.ollama_loaded_models.length > 0 ? (
              <div className="p-4 pt-2 space-y-1">
                <div className="muted text-xs font-medium">Modelli residenti in VRAM:</div>
                {resourcesStatus.ollama_loaded_models.map((m) => (
                  <div key={m.model} className="text-xs flex justify-between">
                    <span>{m.model}</span>
                    <span className="muted">~{m.estimated_vram_gb.toFixed(1)} GB</span>
                  </div>
                ))}
              </div>
            ) : null}
          </Panel>

          <Panel title="Storico recente lease" className="lg:col-span-2">
            {leasesHistory.length === 0 ? (
              <div className="empty-state">Nessuna lease conclusa registrata finora.</div>
            ) : (
              <div className="space-y-1.5 p-4 max-h-64 overflow-y-auto">
                {leasesHistory.slice(0, 15).map((lease) => (
                  <div
                    key={lease.id}
                    className="flex flex-wrap items-center justify-between gap-2 text-xs border-b border-border/30 pb-1.5"
                  >
                    <div className="flex items-center gap-2">
                      <Badge tone={lease.status === "expired" ? "amber" : "default"}>
                        {lease.status}
                      </Badge>
                      <span>{lease.workload}</span>
                      <span className="muted">{lease.model ?? lease.owner}</span>
                    </div>
                    <span className="muted">
                      {lease.vram_reserved_gb.toFixed(1)} GB · {lease.release_reason ?? "—"}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </Panel>
        </div>
      ) : null}

      {canQuery && tab === "audit" ? (
        <Panel
          title="Audit Log append-only (operations.db)"
          extra={
            <div className="flex items-center gap-2">
              <Badge tone="success">Append-only</Badge>
              {auditSummary && auditSummary.recent_violations > 0 ? (
                <Badge tone="amber">Bloccati: {auditSummary.recent_violations}</Badge>
              ) : null}
            </div>
          }
        >
          <div className="flex flex-wrap gap-2 p-4 pb-2">
            <input
              type="text"
              className="flex-1 min-w-48 rounded-md border border-border bg-background px-3 py-1.5 text-sm"
              placeholder="Cerca evento, risorsa o esito..."
              value={auditSearch}
              onChange={(e) => setAuditSearch(e.target.value)}
            />
            <select
              className="rounded-md border border-border bg-background px-3 py-1.5 text-sm"
              value={auditSeverity}
              onChange={(e) => setAuditSeverity(e.target.value)}
            >
              <option value="all">Tutte le severità</option>
              <option value="info">Info</option>
              <option value="warning">Warning</option>
              <option value="error">Error</option>
              <option value="critical">Critical</option>
            </select>
          </div>
          {auditEvents.length === 0 ? (
            <div className="empty-state">Nessun evento audit corrispondente ai filtri.</div>
          ) : (
            <div className="space-y-1.5 p-4 pt-2 max-h-96 overflow-y-auto">
              {auditEvents.map((ev) => (
                <div
                  key={ev.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-border/40 px-3 py-2 text-xs"
                >
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone={severityTone(ev.severity)}>{ev.severity}</Badge>
                      <strong className="text-sm">{ev.event_type}</strong>
                      <span className="muted">→ {ev.outcome}</span>
                    </div>
                    {ev.target_summary ? (
                      <div className="muted truncate">{ev.target_summary}</div>
                    ) : null}
                  </div>
                  <div className="text-right muted whitespace-nowrap">
                    <div>{ev.actor}</div>
                    <div>{formatDate(ev.created_at)}</div>
                  </div>
                </div>
              ))}
            </div>
          )}
        </Panel>
      ) : null}

      {canQuery && tab === "pathguard" ? (
        <Panel title="Verifica Path Guard (sola simulazione, zero accesso file)">
          <div className="space-y-3 p-4">
            <p className="muted text-xs">
              Controlla se un percorso assoluto è autorizzato dalla allowlist, bloccato dalla
              denylist o respinto per traversal, UNC, ADS NTFS o symlink/junction.
            </p>
            <div className="flex flex-wrap gap-2">
              <input
                type="text"
                className="flex-1 min-w-56 rounded-md border border-border bg-background px-3 py-1.5 text-sm"
                placeholder="Es. C:\Users\Nome\Documents\note.txt"
                value={probePath}
                onChange={(e) => setProbePath(e.target.value)}
              />
              <select
                className="rounded-md border border-border bg-background px-3 py-1.5 text-sm"
                value={probeMode}
                onChange={(e) =>
                  setProbeMode(e.target.value as "read" | "write" | "delete" | "list")
                }
              >
                <option value="read">read</option>
                <option value="list">list</option>
                <option value="write">write</option>
                <option value="delete">delete</option>
              </select>
              <button
                type="button"
                className="button primary"
                onClick={() => void handlePathCheck()}
              >
                Verifica percorso
              </button>
            </div>
            {probeResult ? (
              <div className="rounded-lg border border-border/60 p-3 space-y-1 text-sm">
                <div className="flex items-center gap-2">
                  <Badge tone={probeResult.allowed ? "success" : "red"}>
                    {probeResult.allowed ? "CONSENTITO" : "BLOCCATO"}
                  </Badge>
                  {probeResult.violation_code ? (
                    <span className="muted text-xs">{probeResult.violation_code}</span>
                  ) : null}
                </div>
                <div>{probeResult.reason}</div>
                {probeResult.canonical_path ? (
                  <div className="muted text-xs">Canonical: {probeResult.canonical_path}</div>
                ) : null}
              </div>
            ) : null}
          </div>
        </Panel>
      ) : null}
    </div>
  );
}
