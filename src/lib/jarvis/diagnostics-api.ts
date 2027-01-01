import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";

export interface TraceSummaryDto {
  request_id: string;
  task_id: string | null;
  conversation_id: string | null;
  channel: string;
  user_preview: string;
  started_at: string;
  updated_at: string;
  final_status: string;
  selected_model: string | null;
  error: string | null;
  event_count: number;
  tools_used: string[];
  has_error: boolean;
}

export interface TraceEventDto {
  event_id: string;
  event_type: string;
  timestamp: string;
  component: string;
  request_id: string;
  task_id: string | null;
  status: string;
  duration_ms: number | null;
  summary: string;
  data: Record<string, unknown>;
}

export interface TraceDetailDto extends TraceSummaryDto {
  events: TraceEventDto[];
}

export interface TraceStatsDto {
  total_traces: number;
  running: number;
  succeeded: number;
  errors: number;
  by_status: Record<string, number>;
  jsonl_enabled: boolean;
}

export interface DiagnosticsHealthSummaryDto {
  ok: boolean;
  version: string;
  tracing: TraceStatsDto;
  perception: Record<string, unknown> | null;
  browser: Record<string, unknown> | null;
  internet_enabled: boolean;
  orchestrator_attached: boolean;
  last_model_decision: {
    selected_model: string;
    mode: string;
    category: string;
    reason: string;
    fallback_used: boolean;
  } | null;
}

export interface CdpStatusDto {
  attached: boolean;
  endpoint: string | null;
  browser_mode: string;
  playwright_installed: boolean;
  opt_in_required: boolean;
  note: string;
}

async function requestJson<T>(endpoint: string, path: string, init: RequestInit = {}): Promise<T> {
  const base = validateEndpoint(endpoint);
  const res = await fetch(`${base}${path}`, {
    ...init,
    headers: mergeHeaders(
      buildBackendAuthHeaders({ "Content-Type": "application/json" }),
      init.headers,
    ),
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const body = (await res.json()) as { detail?: string; error?: string };
      msg = body.detail || body.error || msg;
    } catch {
      // ignore invalid JSON error payload
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export async function fetchDiagnosticsTraces(
  endpoint: string,
  params: { limit?: number; hasError?: boolean; status?: string } = {},
): Promise<{ ok: boolean; count: number; traces: TraceSummaryDto[]; stats: TraceStatsDto }> {
  const q = new URLSearchParams();
  q.set("limit", String(params.limit ?? 40));
  if (typeof params.hasError === "boolean") q.set("has_error", String(params.hasError));
  if (params.status) q.set("status", params.status);
  return requestJson(endpoint, `/api/v1/diagnostics/traces?${q.toString()}`);
}

export async function fetchDiagnosticsTraceDetail(
  endpoint: string,
  requestId: string,
): Promise<{ ok: boolean; trace: TraceDetailDto }> {
  return requestJson(endpoint, `/api/v1/diagnostics/traces/${encodeURIComponent(requestId)}`);
}

export async function clearDiagnosticsTraces(
  endpoint: string,
): Promise<{ ok: boolean; removed: number }> {
  return requestJson(endpoint, "/api/v1/diagnostics/traces", { method: "DELETE" });
}

export async function fetchDiagnosticsHealthSummary(
  endpoint: string,
): Promise<DiagnosticsHealthSummaryDto> {
  return requestJson(endpoint, "/api/v1/diagnostics/health-summary");
}

export interface FullDiagnosticsSubsystemDto {
  implemented: boolean;
  loaded: boolean;
  available: boolean;
  tested: boolean;
  operationally_verified: boolean;
  error?: string | null;
  missing_deps?: string[];
  details?: Record<string, unknown>;
}

export interface FullDiagnosticsReportDto {
  ok: boolean;
  checked_at: string;
  timestamp: string;
  version: string;
  backend_version: string;
  frontend_version: string | null;
  version_match: boolean | null;
  version_mismatch_detail: string | null;
  platform: string;
  component_versions: Record<string, string | null>;
  missing_dependencies: {
    core: string[];
    optional: string[];
  };
  errors: Record<string, string>;
  ollama: {
    available: boolean;
    endpoint: string;
    installed_models: string[];
    tool_calling_models: string[];
    error: string | null;
  };
  tool_registry: {
    loaded: boolean;
    total_tools: number;
    domains: Record<string, number>;
    alphabetical_truncation: boolean;
  };
  task_orchestrator: {
    loaded: boolean;
    live_lifecycle_wired: boolean;
    active_tasks_count: number | null;
    experience_store_attached: boolean;
  };
  subsystems: Record<string, FullDiagnosticsSubsystemDto>;
  non_verified_reason_note: string;
}

export async function fetchDiagnosticsFullReport(
  endpoint: string,
  frontendVersion?: string,
): Promise<FullDiagnosticsReportDto> {
  const q = new URLSearchParams();
  if (frontendVersion) q.set("frontend_version", frontendVersion);
  const qs = q.toString();
  return requestJson(endpoint, `/api/v1/diagnostics/full${qs ? `?${qs}` : ""}`);
}

export async function fetchBrowserCdpStatus(endpoint: string): Promise<CdpStatusDto> {
  return requestJson(endpoint, "/api/v1/web/browser/cdp/status");
}

export async function connectBrowserCdp(
  endpoint: string,
  cdpEndpointUrl: string,
  userOptIn: boolean,
): Promise<{
  ok: boolean;
  status: string;
  error?: string;
  browser_mode?: string;
  endpoint?: string;
}> {
  return requestJson(endpoint, "/api/v1/web/browser/cdp/connect", {
    method: "POST",
    body: JSON.stringify({ endpoint_url: cdpEndpointUrl, user_opt_in: userOptIn }),
  });
}

export async function disconnectBrowserCdp(
  endpoint: string,
): Promise<{ ok: boolean; status: string; browser_mode?: string }> {
  return requestJson(endpoint, "/api/v1/web/browser/cdp/disconnect", { method: "POST" });
}
