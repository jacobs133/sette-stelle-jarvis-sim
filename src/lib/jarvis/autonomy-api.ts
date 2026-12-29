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

export interface AgentRecentStepDto {
  task_id: string;
  task_title?: string | null;
  description: string;
  status: string;
  tool_name: string | null;
  model_used?: string | null;
  verification_status?: string | null;
  finished_at?: string | null;
}

export interface SpecialistAgentDto {
  id: string;
  name: string;
  role: string;
  description: string;
  system_prompt?: string;
  objectives?: string[];
  collaboration_rules?: string[];
  output_format?: string;
  timeout_seconds?: number;
  allowed_tools: string[];
  routing_hint: string;
  max_risk_ceiling: "low" | "medium" | "high";
  handles_external_data: boolean;
  capabilities: string[];
  active_tasks: number;
  status: string;
  current_task?: string | null;
  current_model?: string | null;
  last_activity_at?: string | null;
  last_result?: string | null;
  completed_count?: number;
  failed_count?: number;
  recent_history?: AgentRecentStepDto[];
}

export interface TaskStepDto {
  id: string;
  task_id: string;
  seq: number;
  agent_id: string;
  description: string;
  status: string;
  depends_on?: string[];
  output_summary: string | null;
  error: string | null;
  tool_name: string | null;
  approval_id: string | null;
  tainted: boolean;
  attempts: number;
  model_used?: string | null;
  reasoning_note?: string | null;
  verification_status?: string | null;
  correction_cycle?: number;
  stage?: string | null;
  evidence?: string | null;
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

export interface AgentMessageDto {
  id: string;
  task_id: string;
  step_id: string | null;
  from_agent: string;
  to_agent: string;
  message_type: string;
  summary: string;
  payload?: Record<string, unknown>;
  tainted: boolean;
  created_at: string;
}

export interface AgentHistoryItemDto {
  id: string;
  task_id: string;
  task_title?: string | null;
  seq: number;
  agent_id: string;
  description: string;
  status: string;
  tool_name: string | null;
  model_used?: string | null;
  verification_status?: string | null;
  output_summary?: string | null;
  error?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export interface StrategyDecisionDto {
  mode: "direct" | "single_specialist" | "multi_specialist" | "full_plan";
  selected_agents: string[];
  reason: string;
  parallel_groups: string[][];
  steps?: Array<Record<string, unknown>>;
}

export interface OrchestrateResponseDto {
  task: PersistentTaskDto;
  steps: TaskStepDto[];
  strategy: StrategyDecisionDto;
}

export interface TaskDetailResponseDto {
  task: PersistentTaskDto;
  steps: TaskStepDto[];
  invocations: ToolInvocationDto[];
  messages: AgentMessageDto[];
}

export interface ComputerStatusDto {
  platform: string;
  kill_switch_active: boolean;
  discovered_apps_count: number;
  discovered_apps_sample: Array<{
    id: string;
    name: string;
    source: string;
    kind: string;
    target: string;
  }>;
  browser: {
    available?: boolean;
    reason?: string;
    playwright_installed?: boolean;
    session_open?: boolean;
    current_url?: string | null;
    tabs_count?: number;
    downloads_count?: number;
  };
  tools: Array<{
    name: string;
    title: string;
    category: string;
    read_only: boolean;
    platform: string;
    available: boolean;
    reason: string;
  }>;
  pending_approvals: number;
  perception_available?: boolean;
  perception?: PerceptionStatusDto | null;
  app_adapters?: AppAdapterDto[];
  scheduled_count?: number;
}

export interface PerceptionStatusDto {
  platform?: string;
  native_uia_available: boolean;
  has_snapshot: boolean;
  latest_snapshot_id?: string | null;
  latest_window_title?: string;
  latest_content_hash?: string | null;
  dpi_scaling?: number | null;
  monitor_count?: number;
  element_count?: number;
  screen_memory_count: number;
  vision_localizer_configured?: boolean;
  scheduler?: {
    min_interval_s: number;
    max_staleness_s: number;
    last_trigger: string | null;
    seconds_since_last_capture: number | null;
  };
  local_only?: boolean;
}

export interface ScreenMemoryEntryDto {
  entry_id: string;
  recorded_at: string;
  snapshot_id: string;
  window_title: string;
  process_name: string;
  summary: string;
  user_ref: string;
  action_taken: string;
  diff_summary: string;
}

export interface AppAdapterDto {
  app_id: string;
  display_name: string;
  category: string;
  supported_actions: string[];
  verification_strategy: string;
  safety_notes: string;
  platform: string;
  max_risk_hint: string;
  draft_only: boolean;
  path_guard_required: boolean;
  availability: { available: boolean; reason: string };
}

export function computeTaskProgress(task: Pick<PersistentTaskDto, "status" | "steps">): number {
  const steps = task.steps ?? [];
  if (steps.length === 0) {
    return task.status === "completed" ? 100 : 0;
  }
  const done = steps.filter((s) => s.status === "completed" || s.status === "skipped").length;
  return Math.round((done / steps.length) * 100);
}

export function fetchSpecialistAgents(endpoint: string) {
  return authedJson<{ agents: SpecialistAgentDto[]; count: number }>(endpoint, "/api/v1/agents");
}

export function previewAgentStrategy(endpoint: string, goal: string) {
  return authedJson<{ strategy: StrategyDecisionDto }>(
    endpoint,
    "/api/v1/agents/preview-strategy",
    {
      method: "POST",
      body: JSON.stringify({ goal }),
    },
  );
}

export function orchestrateGoal(
  endpoint: string,
  payload: {
    goal: string;
    title?: string;
    priority?: "low" | "medium" | "high";
    auto_run?: boolean;
  },
) {
  return authedJson<OrchestrateResponseDto>(endpoint, "/api/v1/agents/orchestrate", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 45000,
  });
}

export function fetchAgentHistory(endpoint: string, agentId?: string, limit = 60) {
  const qs = agentId
    ? `?agent_id=${encodeURIComponent(agentId)}&limit=${limit}`
    : `?limit=${limit}`;
  return authedJson<{ history: AgentHistoryItemDto[]; count: number }>(
    endpoint,
    `/api/v1/agents/history${qs}`,
  );
}

export function fetchAgentMessages(endpoint: string, taskId?: string, limit = 80) {
  const qs = taskId ? `?task_id=${encodeURIComponent(taskId)}&limit=${limit}` : `?limit=${limit}`;
  return authedJson<{ messages: AgentMessageDto[]; count: number }>(
    endpoint,
    `/api/v1/agents/messages${qs}`,
  );
}

export function fetchComputerStatus(endpoint: string) {
  return authedJson<ComputerStatusDto>(endpoint, "/api/v1/computer/status");
}

export function fetchPersistentTasks(endpoint: string, status?: string) {
  const qs = status && status !== "all" ? `?status=${encodeURIComponent(status)}` : "";
  return authedJson<{ tasks: PersistentTaskDto[]; count: number }>(endpoint, `/api/v1/tasks${qs}`);
}

export function fetchTaskDetail(endpoint: string, taskId: string) {
  return authedJson<TaskDetailResponseDto>(endpoint, `/api/v1/tasks/${encodeURIComponent(taskId)}`);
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

export function resumePersistentTask(endpoint: string, taskId: string, approvalId?: string | null) {
  return authedJson<{ task: PersistentTaskDto; steps: TaskStepDto[] }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/resume`,
    {
      method: "POST",
      body: JSON.stringify({ approval_id: approvalId ?? null }),
    },
  );
}

export function pausePersistentTask(endpoint: string, taskId: string) {
  return authedJson<{ task: PersistentTaskDto }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/pause`,
    { method: "POST" },
  );
}

export function instructPersistentTask(
  endpoint: string,
  taskId: string,
  payload: { instruction: string; new_goal?: string | null },
) {
  return authedJson<{ task: PersistentTaskDto }>(
    endpoint,
    `/api/v1/tasks/${encodeURIComponent(taskId)}/instruct`,
    {
      method: "POST",
      body: JSON.stringify(payload),
    },
  );
}

export function fetchPerceptionStatus(endpoint: string) {
  return authedJson<PerceptionStatusDto>(endpoint, "/api/v1/computer/perception/status");
}

export function capturePerceptionSnapshot(
  endpoint: string,
  payload: { title_filter?: string; max_elements?: number; trigger?: string } = {},
) {
  return authedJson<{
    ok: boolean;
    status: string;
    reason?: string;
    snapshot: unknown;
    diff?: unknown;
  }>(endpoint, "/api/v1/computer/perception/snapshot", {
    method: "POST",
    body: JSON.stringify(payload),
    timeoutMs: 20000,
  });
}

export function fetchPerceptionHistory(endpoint: string, limit = 15) {
  return authedJson<{ items: ScreenMemoryEntryDto[]; count: number }>(
    endpoint,
    `/api/v1/computer/perception/history?limit=${limit}`,
  );
}

export function fetchAppAdapters(endpoint: string) {
  return authedJson<{ adapters: AppAdapterDto[]; count: number }>(
    endpoint,
    "/api/v1/computer/adapters",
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

export interface ScheduledItemDto {
  id: string;
  kind: "timer" | "reminder" | "download_watch" | "task_monitor" | string;
  title: string;
  status: string;
  due_at: string | null;
  created_at: string;
  fired_at: string | null;
  payload?: Record<string, unknown>;
}

export function fetchScheduledItems(endpoint: string, status?: string, limit = 50) {
  const qs = status ? `?status=${encodeURIComponent(status)}&limit=${limit}` : `?limit=${limit}`;
  return authedJson<{ items: ScheduledItemDto[] }>(endpoint, `/api/v1/proactive/scheduled${qs}`);
}

export function cancelScheduledItem(endpoint: string, itemId: string) {
  return authedJson<{ item: ScheduledItemDto }>(
    endpoint,
    `/api/v1/proactive/scheduled/${encodeURIComponent(itemId)}`,
    { method: "DELETE" },
  );
}
