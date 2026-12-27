import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";

async function authedJson<T>(
  endpoint: string,
  path: string,
  init: { method?: string; body?: string | undefined; timeoutMs?: number } = {},
): Promise<T> {
  if (!validateEndpoint(endpoint)) {
    throw new Error("Indirizzo backend non valido.");
  }
  const url = `${endpoint.replace(/\/$/, "")}${path}`;
  const method = init.method ?? "GET";
  const baseHeaders: Record<string, string> = {};
  if (init.body !== undefined) {
    baseHeaders["Content-Type"] = "application/json";
  }
  const headers = mergeHeaders(baseHeaders, buildBackendAuthHeaders(url));
  const reqInit: RequestInit = {
    method,
    headers,
    signal: AbortSignal.timeout(init.timeoutMs ?? 12000),
    credentials: "omit",
  };
  if (init.body !== undefined) {
    reqInit.body = init.body;
  }
  const response = await fetch(url, reqInit);
  if (!response.ok) {
    let msg = `Errore backend (${response.status}).`;
    try {
      const data = (await response.json()) as { error?: unknown; detail?: unknown };
      if (typeof data.error === "string" && data.error.trim()) msg = data.error.trim();
      else if (typeof data.detail === "string" && data.detail.trim()) msg = data.detail.trim();
    } catch {
      /* body non json */
    }
    throw new Error(msg);
  }
  return (await response.json()) as T;
}

// --- F3: Tools & Global Kill Switch ---

export interface ToolCatalogItemDto {
  name: string;
  title: string;
  description: string;
  category: string;
  scope: string;
  risk_level: "low" | "medium" | "high";
  read_only: boolean;
  idempotent: boolean;
  default_timeout_s: number;
  produces_taint: string[];
  platform: string;
  availability: { available: boolean; reason: string; platform: string };
}

export interface KillSwitchStatusDto {
  active: boolean;
  reason: string | null;
  triggered_at: string | null;
  triggered_by: string | null;
  registered_hooks?: string[];
  active_subprocesses?: number;
}

export interface ToolInvocationDto {
  id: string;
  task_id: string | null;
  agent_id: string;
  tool_name: string;
  risk_level: string;
  status: string;
  output_summary: string | null;
  error: string | null;
  duration_ms: number | null;
  tainted: boolean;
  approval_id: string | null;
  created_at: string;
}

export function fetchToolsCatalog(endpoint: string) {
  return authedJson<{ tools: ToolCatalogItemDto[]; kill_switch: KillSwitchStatusDto }>(
    endpoint,
    "/api/v1/tools",
  );
}

export function fetchToolInvocations(endpoint: string, limit = 30) {
  return authedJson<{ items: ToolInvocationDto[]; count: number }>(
    endpoint,
    `/api/v1/tools/invocations?limit=${limit}`,
  );
}

export function fetchKillSwitchStatus(endpoint: string) {
  return authedJson<KillSwitchStatusDto>(endpoint, "/api/v1/tools/kill-switch");
}

export function triggerGlobalKillSwitch(endpoint: string, reason: string) {
  return authedJson<KillSwitchStatusDto>(endpoint, "/api/v1/tools/kill-switch", {
    method: "POST",
    body: JSON.stringify({ reason }),
  });
}

export function resetGlobalKillSwitch(endpoint: string) {
  return authedJson<KillSwitchStatusDto>(endpoint, "/api/v1/tools/kill-switch/reset", {
    method: "POST",
  });
}

export interface ToolInvokeResultDto {
  ok: boolean;
  tool_name: string;
  status: string;
  summary: string;
  data: unknown;
  error: string | null;
  tainted: boolean;
  approval_id: string | null;
  requires_ui_confirmation?: boolean;
  duration_ms?: number | null;
}

export function invokeTool(
  endpoint: string,
  payload: {
    tool_name: string;
    args?: Record<string, unknown>;
    approval_id?: string | null;
    reason?: string;
  },
) {
  return authedJson<ToolInvokeResultDto>(endpoint, "/api/v1/tools/invoke", {
    method: "POST",
    body: JSON.stringify({
      tool_name: payload.tool_name,
      args: payload.args ?? {},
      approval_id: payload.approval_id ?? null,
      reason: payload.reason ?? "Invocazione manuale da pannello Sistema",
    }),
    timeoutMs: 25000,
  });
}

export function fetchAllowedRoots(endpoint: string) {
  return authedJson<{ allowed_roots: string[] }>(endpoint, "/api/v1/permissions/allowed-roots");
}

export function updateAllowedRoots(endpoint: string, roots: string[]) {
  return authedJson<{ allowed_roots: string[] }>(endpoint, "/api/v1/permissions/allowed-roots", {
    method: "PUT",
    body: JSON.stringify({ roots }),
  });
}

// --- F4: Web Intelligence & Isolated Browser ---

export interface WebSearchResultDto {
  title: string;
  url: string;
  snippet: string;
  engine?: string;
}

export interface WebSearchResponseDto {
  ok: boolean;
  provider?: string;
  status?: string;
  query?: string;
  error?: string | null;
  approval_id?: string | null;
  requires_ui_confirmation?: boolean;
  tainted?: boolean;
  results: WebSearchResultDto[];
}

export interface WebStatusDto {
  internet_enabled: boolean;
  kill_switch_active: boolean;
  search: {
    provider: string;
    configured: boolean;
    direct_fallback_enabled?: boolean;
    base_url: string | null;
    reason: string;
  };
  browser: {
    available: boolean;
    reason: string;
    playwright_installed: boolean;
    browser_kind: string | null;
    browser_path: string | null;
    profile_dir: string | null;
    profile_isolated: boolean;
    session_open: boolean;
    current_url: string | null;
  };
}

export function fetchWebStatus(endpoint: string) {
  return authedJson<WebStatusDto>(endpoint, "/api/v1/web/status");
}

export function setInternetEnabled(endpoint: string, enabled: boolean) {
  return authedJson<WebStatusDto>(endpoint, "/api/v1/web/internet", {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}

export function configureSearxngUrl(endpoint: string, baseUrl: string) {
  return authedJson<WebStatusDto["search"]>(endpoint, "/api/v1/web/search/config", {
    method: "PUT",
    body: JSON.stringify({ base_url: baseUrl }),
  });
}

export function runWebSearch(
  endpoint: string,
  payload: { query: string; limit?: number; language?: string },
) {
  return authedJson<WebSearchResponseDto>(endpoint, "/api/v1/web/search", {
    method: "POST",
    body: JSON.stringify({
      query: payload.query,
      limit: payload.limit ?? 6,
      language: payload.language ?? "it",
    }),
    timeoutMs: 20000,
  });
}

export function closeIsolatedBrowser(endpoint: string) {
  return authedJson<{ ok: boolean; status: string }>(endpoint, "/api/v1/web/browser/close", {
    method: "POST",
  });
}

// --- F5: Multi-Agent & Persistent Tasks ---

export interface SpecialistAgentDto {
  id: string;
  name: string;
  role: string;
  description: string;
  allowed_tools: string[];
  routing_hint: string;
  max_risk_ceiling: "low" | "medium" | "high";
  handles_external_data: boolean;
  capabilities: string[];
  active_tasks: number;
  status: string;
}

export interface TaskStepDto {
  id: string;
  task_id: string;
  seq: number;
  agent_id: string;
  description: string;
  status: string;
  output_summary: string | null;
  error: string | null;
  tool_name: string | null;
  approval_id: string | null;
  tainted: boolean;
  attempts: number;
}

export interface PersistentTaskDto {
  id: string;
  title: string;
  goal: string;
  status: string;
  priority: "low" | "medium" | "high";
  origin: string;
  tainted: boolean;
  result_summary: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
  finished_at: string | null;
  steps?: TaskStepDto[];
}

export function fetchSpecialistAgents(endpoint: string) {
  return authedJson<{ agents: SpecialistAgentDto[]; count: number }>(endpoint, "/api/v1/agents");
}

export function fetchPersistentTasks(endpoint: string, status?: string) {
  const qs = status && status !== "all" ? `?status=${encodeURIComponent(status)}` : "";
  return authedJson<{ tasks: PersistentTaskDto[]; count: number }>(endpoint, `/api/v1/tasks${qs}`);
}

export function createPersistentTask(
  endpoint: string,
  payload: { title: string; goal: string; priority: "low" | "medium" | "high"; auto_run?: boolean },
) {
  return authedJson<{ task: PersistentTaskDto; steps: TaskStepDto[] }>(endpoint, "/api/v1/tasks", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function runPersistentTask(endpoint: string, taskId: string) {
  return authedJson<{ task: PersistentTaskDto; steps: TaskStepDto[] }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/run`,
    { method: "POST" },
  );
}

export function pausePersistentTask(endpoint: string, taskId: string) {
  return authedJson<{ task: PersistentTaskDto }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/pause`,
    { method: "POST" },
  );
}

export function cancelPersistentTask(endpoint: string, taskId: string) {
  return authedJson<{ task: PersistentTaskDto }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/cancel`,
    { method: "POST" },
  );
}

// --- F6: Proactive Notifications ---

export interface ProactiveEventDto {
  id: string;
  category: string;
  title: string;
  message: string;
  reason: string;
  severity: "info" | "warning" | "critical";
  status: "unread" | "read" | "dismissed";
  source: string;
  task_id: string | null;
  created_at: string;
  read_at: string | null;
}

export function fetchProactiveEvents(endpoint: string, limit = 30) {
  return authedJson<{ enabled: boolean; unread_count: number; items: ProactiveEventDto[] }>(
    endpoint,
    `/api/v1/proactive/events?limit=${limit}`,
  );
}

export function setProactiveEnabled(endpoint: string, enabled: boolean) {
  return authedJson<{ enabled: boolean }>(endpoint, "/api/v1/proactive/enabled", {
    method: "POST",
    body: JSON.stringify({ enabled }),
  });
}

export function updateProactiveEventStatus(
  endpoint: string,
  eventId: string,
  status: "read" | "dismissed",
) {
  return authedJson<{ event: ProactiveEventDto }>(
    endpoint,
    `/api/v1/proactive/events/${encodeURIComponent(eventId)}`,
    { method: "PATCH", body: JSON.stringify({ status }) },
  );
}

export function markAllProactiveRead(endpoint: string) {
  return authedJson<{ updated: number }>(endpoint, "/api/v1/proactive/events/read-all", {
    method: "POST",
  });
}
