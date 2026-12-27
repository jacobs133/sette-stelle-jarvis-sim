import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";

export type RiskLevel = "low" | "medium" | "high";
export type PolicyDecision = "allow" | "ask" | "deny";

export interface PermissionPolicyDto {
  id: string;
  scope: string;
  agent_id: string | null;
  risk_level: RiskLevel;
  decision: PolicyDecision;
  allowlist: string[];
  requires_confirmation: boolean;
  rate_limit_per_min: number;
  description: string;
  updated_at: string;
}

export interface PermissionGrantDto {
  id: string;
  scope: string;
  target_pattern: string;
  agent_id: string | null;
  risk_level: "low" | "medium";
  decision: string;
  session_id: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string;
  granted_by: string;
  note: string | null;
  max_uses: number | null;
  uses_count: number;
}

export interface ApprovalDto {
  id: string;
  task_id: string | null;
  agent_id: string;
  scope: string;
  tool_name: string;
  operation_key: string;
  risk_level: RiskLevel;
  target_summary: string;
  args_redacted: Record<string, unknown>;
  diff_preview: string | null;
  reason: string;
  tainted: boolean;
  status: string;
  decision: string | null;
  decided_at: string | null;
  decided_by: string | null;
  approval_channel: string | null;
  decision_note: string | null;
  expires_at: string | null;
  consumed_at: string | null;
  created_at: string;
}

export interface PermissionStatusDto {
  internet_enabled: boolean;
  approval_ttl_seconds: number;
  default_confirmations: boolean;
  allowed_roots: string[];
  denied_paths: string[];
  policy_count: number;
  active_grant_count: number;
  pending_approval_count: number;
}

export interface PathCheckResultDto {
  allowed: boolean;
  raw_path: string;
  canonical_path: string | null;
  mode: string;
  reason: string;
  violation_code: string | null;
  matched_root: string | null;
  warnings: string[];
}

export interface AuditEventDto {
  id: string;
  event_type: string;
  severity: string;
  actor: string;
  task_id: string | null;
  target_summary: string | null;
  outcome: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface AuditSummaryDto {
  total: number;
  by_severity: Record<string, number>;
  by_outcome: Record<string, number>;
  recent_violations: number;
  append_only: boolean;
}

export interface ResourceLeaseDto {
  id: string;
  resource: string;
  workload: string;
  priority: number;
  owner: string;
  model: string | null;
  vram_reserved_gb: number;
  recommended_num_ctx: number | null;
  acquired_at: string;
  expires_at: string;
  status: string;
  released_at: string | null;
  release_reason: string | null;
}

export interface ResourcesStatusDto {
  resource: string;
  hardware: {
    gpu_name: string | null;
    gpu_vendor: string | null;
    gpu_percent: number | null;
    vram_total_gb: number | null;
    vram_used_gb: number | null;
    vram_available_gb: number | null;
    ram_total_gb: number | null;
    ram_used_gb: number | null;
    ram_available_gb: number | null;
    cpu_percent: number | null;
    detection_source: string;
    notes: string[];
  };
  budget: {
    safety_margin_gb: number;
    reserved_by_leases_gb: number;
    ollama_resident_estimated_gb: number;
    estimated_free_for_new_lease_gb: number | null;
    default_ttl_seconds: number;
    default_wait_timeout_seconds: number;
    max_concurrent_heavy_leases: number;
  };
  priorities: Record<string, number>;
  ollama_loaded_models: Array<{ model: string; estimated_vram_gb: number }>;
  last_ollama_sync: string | null;
  active_leases: ResourceLeaseDto[];
  queue: Array<{
    workload: string;
    priority: number;
    owner: string;
    model: string | null;
    requested_vram_gb: number;
    enqueued_at: string;
  }>;
  extensible_resources: Array<{
    kind: string;
    status: string;
    description: string;
  }>;
}

function buildUrl(endpoint: string, path: string): string {
  const clean = endpoint.trim().replace(/\/+$/, "");
  if (!validateEndpoint(clean)) {
    throw new Error("Endpoint backend locale non valido.");
  }
  return `${clean}${path}`;
}

async function requestJson<T>(endpoint: string, path: string, init: RequestInit = {}): Promise<T> {
  const url = buildUrl(endpoint, path);
  const headers = mergeHeaders(
    {
      Accept: "application/json",
      ...(init.body ? { "Content-Type": "application/json" } : {}),
      ...buildBackendAuthHeaders(url),
    },
    init.headers,
  );
  const response = await fetch(url, {
    ...init,
    signal: init.signal ?? AbortSignal.timeout(8000),
    credentials: "omit",
    headers,
  });
  if (!response.ok) {
    let message = `Errore HTTP ${response.status}`;
    try {
      const data = (await response.json()) as { detail?: string; error?: string };
      message = data.detail || data.error || message;
    } catch {
      // Mantiene messaggio HTTP predefinito.
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export function fetchPermissionsStatus(endpoint: string): Promise<PermissionStatusDto> {
  return requestJson<PermissionStatusDto>(endpoint, "/api/v1/permissions/status");
}

export function fetchPermissionPolicies(
  endpoint: string,
): Promise<{ policies: PermissionPolicyDto[]; total: number }> {
  return requestJson(endpoint, "/api/v1/permissions/policies");
}

export function updatePermissionPolicy(
  endpoint: string,
  scope: string,
  body: {
    decision: PolicyDecision;
    requires_confirmation?: boolean;
    rate_limit_per_min?: number;
  },
): Promise<{ policy: PermissionPolicyDto }> {
  return requestJson(endpoint, `/api/v1/permissions/policies/${encodeURIComponent(scope)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
}

export function fetchPermissionGrants(
  endpoint: string,
  includeInactive = false,
): Promise<{ grants: PermissionGrantDto[]; total: number }> {
  return requestJson(
    endpoint,
    `/api/v1/permissions/grants?include_inactive=${includeInactive ? "true" : "false"}`,
  );
}

export function revokePermissionGrant(
  endpoint: string,
  grantId: string,
): Promise<{ revoked: boolean; grant_id: string }> {
  return requestJson(endpoint, `/api/v1/permissions/grants/${encodeURIComponent(grantId)}`, {
    method: "DELETE",
  });
}

export function revokeAllPermissionGrants(endpoint: string): Promise<{ revoked_count: number }> {
  return requestJson(endpoint, "/api/v1/permissions/grants/revoke-all", { method: "POST" });
}

export function fetchApprovals(
  endpoint: string,
  status?: string,
): Promise<{ approvals: ApprovalDto[]; total: number }> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return requestJson(endpoint, `/api/v1/permissions/approvals${qs}`);
}

export function decideApproval(
  endpoint: string,
  approvalId: string,
  payload: { approve: boolean; allow_always?: boolean; note?: string },
): Promise<{ approval: ApprovalDto }> {
  return requestJson(
    endpoint,
    `/api/v1/permissions/approvals/${encodeURIComponent(approvalId)}/decision`,
    {
      method: "POST",
      body: JSON.stringify({ ...payload, channel: "ui" }),
    },
  );
}

export function checkPathGuard(
  endpoint: string,
  path: string,
  mode: "read" | "write" | "delete" | "list" = "read",
): Promise<PathCheckResultDto> {
  return requestJson(endpoint, "/api/v1/permissions/path-check", {
    method: "POST",
    body: JSON.stringify({ path, mode }),
  });
}

export function fetchAuditEvents(
  endpoint: string,
  params: { limit?: number; severity?: string; search?: string } = {},
): Promise<{ events: AuditEventDto[]; count: number; append_only: boolean }> {
  const sp = new URLSearchParams();
  if (params.limit) sp.set("limit", String(params.limit));
  if (params.severity && params.severity !== "all") sp.set("severity", params.severity);
  if (params.search?.trim()) sp.set("search", params.search.trim());
  const qs = sp.toString();
  return requestJson(endpoint, `/api/v1/audit/events${qs ? `?${qs}` : ""}`);
}

export function fetchAuditSummary(endpoint: string): Promise<AuditSummaryDto> {
  return requestJson(endpoint, "/api/v1/audit/summary");
}

export function fetchResourcesStatus(endpoint: string): Promise<ResourcesStatusDto> {
  return requestJson(endpoint, "/api/v1/resources/status");
}

export function fetchResourceLeases(
  endpoint: string,
): Promise<{ active: ResourceLeaseDto[]; history: ResourceLeaseDto[] }> {
  return requestJson(endpoint, "/api/v1/resources/leases?include_history=true&limit=25");
}

export function releaseResourceLease(
  endpoint: string,
  leaseId: string,
): Promise<{ released: boolean; lease_id: string }> {
  return requestJson(endpoint, `/api/v1/resources/leases/${encodeURIComponent(leaseId)}/release`, {
    method: "POST",
  });
}
