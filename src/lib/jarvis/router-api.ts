import { validateEndpoint, type InputMode, type RouterMode } from "./contracts";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";

export interface HardwareSnapshotDto {
  ram_total_gb: number | null;
  ram_used_gb: number | null;
  ram_available_gb: number | null;
  cpu_percent: number | null;
  gpu_name: string | null;
  gpu_vendor: string | null;
  gpu_percent: number | null;
  vram_total_gb: number | null;
  vram_used_gb: number | null;
  vram_available_gb: number | null;
  detection_source: string;
  notes: string[];
  captured_at: string;
}

export interface ModelProfileDto {
  name: string;
  provider: string;
  model_id: string | null;
  family: string;
  size_bytes: number | null;
  parameter_billions: number | null;
  quantization: string | null;
  estimated_vram_gb: number;
  context_length: number;
  loaded_in_vram: boolean;
  available: boolean;
  capabilities: string[];
  quality_tier: number;
  speed_tier: number;
  reasoning_tier: number;
  coding_tier: number;
  multimodal: boolean;
  supports_tools: boolean;
  unavailable_reason: string | null;
}

export interface ModelCandidateScoreDto {
  model: string;
  total_score: number;
  task_fit: number;
  quality_score: number;
  reasoning_score: number;
  context_fit: number;
  hardware_fit: number;
  latency_score: number;
  stickiness_bonus: number;
  loaded_in_vram: boolean;
  estimated_vram_gb: number;
  fits_vram: boolean | null;
  fits_ram: boolean | null;
  disqualified: boolean;
  note: string;
}

export interface TaskClassificationDto {
  category: string;
  category_label: string;
  complexity: number;
  requires_reasoning: boolean;
  requires_code: boolean;
  context_chars: number;
  input_mode: InputMode;
  memory_items_count: number;
  confidence: number;
  signals: string[];
}

export interface RoutingDecisionDto {
  selected_model: string;
  provider: string;
  mode: RouterMode;
  classification: TaskClassificationDto;
  reason: string;
  selection_time_ms: number;
  fallback_models: string[];
  candidates: ModelCandidateScoreDto[];
  fallback_used: boolean;
  fallback_reason: string | null;
  manual_model_unavailable: boolean;
  decided_at: string;
}

export interface RouterConfigDto {
  enabled: boolean;
  mode: RouterMode;
  manual_model: string | null;
  speed_quality_bias: number;
  keep_loaded_preference: boolean;
  stickiness_margin: number;
  allow_manual_fallback: boolean;
  voice_prefer_speed: boolean;
  persisted: boolean;
}

export interface RouterConfigUpdateDto {
  enabled?: boolean | undefined;
  mode?: RouterMode | undefined;
  manual_model?: string | null | undefined;
  speed_quality_bias?: number | undefined;
  keep_loaded_preference?: boolean | undefined;
  stickiness_margin?: number | undefined;
  allow_manual_fallback?: boolean | undefined;
  voice_prefer_speed?: boolean | undefined;
}

export interface RoutingLogEntryDto {
  id: string;
  timestamp: string;
  task_category: string;
  task_category_label: string;
  complexity: number;
  input_mode: InputMode;
  mode: RouterMode;
  selected_model: string;
  provider: string;
  alternatives: string[];
  reason: string;
  selection_time_ms: number;
  fallback_used: boolean;
  fallback_reason: string | null;
  vram_available_gb: number | null;
  ram_available_gb: number | null;
  gpu_percent: number | null;
  cpu_percent: number | null;
  memory_items_count: number;
}

export interface RouterStatusDto {
  config: RouterConfigDto;
  ollama_available: boolean;
  discovery_error: string | null;
  models: ModelProfileDto[];
  hardware: HardwareSnapshotDto;
  last_decision: RoutingDecisionDto | null;
  last_used_model: string | null;
  checked_at: string;
}

export interface RouterModelsDto {
  ollama_available: boolean;
  error: string | null;
  models: ModelProfileDto[];
  checked_at: string;
}

export interface RouterLogsDto {
  entries: RoutingLogEntryDto[];
  total: number;
}

export interface RouterPreviewRequestDto {
  message: string;
  history_chars?: number;
  memory_items_count?: number;
  is_memory_recall_query?: boolean;
  input_mode?: InputMode;
}

function buildRouterUrl(endpoint: string, path: string): string {
  if (!validateEndpoint(endpoint)) {
    throw new Error("Indirizzo backend non valido.");
  }
  return `${endpoint.replace(/\/$/, "")}/api/v1/router${path}`;
}

async function routerFetch<T>(
  endpoint: string,
  path: string,
  init?: RequestInit,
  fallbackError = "Operazione Model Router non disponibile.",
): Promise<T> {
  const url = buildRouterUrl(endpoint, path);
  const response = await fetch(url, {
    ...init,
    signal: init?.signal ?? AbortSignal.timeout(8000),
    headers: mergeHeaders(
      {
        "Content-Type": "application/json",
        ...buildBackendAuthHeaders(url),
      },
      init?.headers,
    ),
    credentials: "omit",
  });
  if (!response.ok) {
    let backendMessage: string | null = null;
    try {
      const payload = (await response.json()) as { error?: unknown };
      if (typeof payload.error === "string" && payload.error.trim()) {
        backendMessage = payload.error.trim();
      }
    } catch {
      /* Body non-JSON: mantiene il messaggio di fallback sicuro. */
    }
    throw new Error(backendMessage ?? `${fallbackError} (${response.status})`);
  }
  return (await response.json()) as T;
}

export function fetchRouterStatus(endpoint: string): Promise<RouterStatusDto> {
  return routerFetch<RouterStatusDto>(
    endpoint,
    "/status",
    undefined,
    "Impossibile leggere lo stato del Model Router",
  );
}

export function fetchRouterConfig(endpoint: string): Promise<RouterConfigDto> {
  return routerFetch<RouterConfigDto>(
    endpoint,
    "/config",
    undefined,
    "Impossibile leggere la configurazione del Model Router",
  );
}

export function updateRouterConfig(
  endpoint: string,
  patch: RouterConfigUpdateDto,
): Promise<RouterConfigDto> {
  return routerFetch<RouterConfigDto>(
    endpoint,
    "/config",
    { method: "POST", body: JSON.stringify(patch) },
    "Impossibile salvare la configurazione del Model Router",
  );
}

export function fetchRouterModels(endpoint: string): Promise<RouterModelsDto> {
  return routerFetch<RouterModelsDto>(
    endpoint,
    "/models",
    undefined,
    "Impossibile elencare i modelli locali",
  );
}

export function refreshRouterModels(endpoint: string): Promise<RouterStatusDto> {
  return routerFetch<RouterStatusDto>(
    endpoint,
    "/refresh",
    { method: "POST" },
    "Impossibile aggiornare la discovery dei modelli",
  );
}

export function previewRouterDecision(
  endpoint: string,
  payload: RouterPreviewRequestDto,
): Promise<RoutingDecisionDto> {
  return routerFetch<RoutingDecisionDto>(
    endpoint,
    "/preview",
    { method: "POST", body: JSON.stringify(payload) },
    "Impossibile simulare la decisione del router",
  );
}

export function fetchRouterLogs(endpoint: string, limit = 20): Promise<RouterLogsDto> {
  const safeLimit = Math.max(1, Math.min(100, Math.round(limit)));
  return routerFetch<RouterLogsDto>(
    endpoint,
    `/logs?limit=${safeLimit}`,
    undefined,
    "Impossibile leggere i log del Model Router",
  );
}

export function clearRouterLogs(endpoint: string): Promise<{ cleared: boolean; status: "ok" }> {
  return routerFetch<{ cleared: boolean; status: "ok" }>(
    endpoint,
    "/logs",
    { method: "DELETE" },
    "Impossibile svuotare i log del Model Router",
  );
}
