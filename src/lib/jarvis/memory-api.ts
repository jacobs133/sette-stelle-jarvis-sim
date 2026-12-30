import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";

export type V4MemoryKind =
  | "personal"
  | "preference"
  | "project"
  | "conversational"
  | "semantic"
  | "temporal"
  | "procedural"
  | "episodic"
  | "working";

export type V4EpistemicStatus =
  "stated_fact" | "preference" | "inference" | "hypothesis" | "temporary";

export type V4SensitivityLevel = "normal" | "sensitive" | "restricted";
export type V4MemoryStatus = "active" | "superseded" | "archived" | "deleted";
export type V4LinkRelation =
  "related_to" | "supports" | "contradicts" | "supersedes" | "part_of_project" | "derived_from";

export interface MemoryItemDto {
  id: string;
  kind: V4MemoryKind;
  title: string;
  content: string;
  source: string;
  epistemic_status: V4EpistemicStatus;
  confidence: number;
  importance: number;
  sensitivity: V4SensitivityLevel;
  status: V4MemoryStatus;
  project_id: string | null;
  conversation_id: string | null;
  source_message_id: string | null;
  supersedes_id: string | null;
  superseded_by_id: string | null;
  valid_from: string | null;
  valid_until: string | null;
  event_date: string | null;
  tags: string[];
  access_count: number;
  last_accessed_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  score: number | null;
  match_reason: string | null;
}

export interface MemoryLinkDto {
  id: string;
  source_id: string;
  target_id: string;
  relation: V4LinkRelation;
  weight: number;
  reason: string | null;
  created_at: string | null;
}

export interface MemoryPolicyDto {
  auto_learn_enabled: boolean;
  auto_learn_categories: Record<V4MemoryKind, boolean>;
  auto_extract_episodic?: boolean | undefined;
  extraction_segment_chars?: number | undefined;
  allow_sensitive_auto_save: boolean;
  allow_sensitive_in_prompt: boolean;
  save_conversations: boolean;
  max_context_chars: number;
  embedding_model: string;
  backup_retention: number;
}

export interface MemoryIntegrityDto {
  memory_db: string;
  conversations_db: string;
  ok: boolean;
  schema_version: number;
  fts5_enabled: boolean;
}

export interface ExtractionStatsDto {
  total?: number;
  completed?: number;
  pending?: number;
  failed?: number;
  skipped?: number;
  [key: string]: unknown;
}

export interface MemoryStatsDto {
  data_dir: string;
  memory_db_path: string;
  conversations_db_path: string;
  backups_dir: string;
  total_active: number;
  total_superseded: number;
  total_links: number;
  total_embeddings: number;
  total_conversations: number;
  by_kind: Record<string, number>;
  fts5_enabled: boolean;
  embedding: { model: string; neural: boolean; mode: string };
  integrity: MemoryIntegrityDto;
  backup_count: number;
  extraction_stats?: ExtractionStatsDto | undefined;
}

export interface MemoryBackupItemDto {
  name: string;
  size_bytes: number;
  modified_ts: number;
  modified_at: string;
}

export interface StoredConversationDto {
  id: string;
  title: string;
  project_id: string | null;
  topics: string[];
  message_count: number;
  created_at: string;
  updated_at: string;
}

export interface StoredMessageDto {
  id: string;
  conversation_id: string;
  role: string;
  content: string;
  provider: string | null;
  model: string | null;
  created_at: string;
  input_mode?: "text" | "voice" | string | undefined;
  seq?: number | undefined;
  extraction_status?: string | undefined;
  extraction_attempts?: number | undefined;
  extraction_error?: string | null | undefined;
  extracted_count?: number | undefined;
  extracted_at?: string | null | undefined;
}

export interface MemoryCreateDto {
  kind: V4MemoryKind;
  title: string;
  content: string;
  source?: string | undefined;
  epistemic_status?: V4EpistemicStatus | undefined;
  confidence?: number | undefined;
  importance?: number | undefined;
  sensitivity?: V4SensitivityLevel | undefined;
  project_id?: string | null | undefined;
  valid_until?: string | null | undefined;
  event_date?: string | null | undefined;
  tags?: string[] | undefined;
}

export const MEMORY_KIND_LABELS: Record<V4MemoryKind, string> = {
  personal: "Personale",
  preference: "Preferenze",
  project: "Progetti",
  conversational: "Conversazionale",
  semantic: "Semantica",
  temporal: "Temporale",
  procedural: "Procedurale",
  episodic: "Episodica",
  working: "Working",
};

export const EPISTEMIC_LABELS: Record<V4EpistemicStatus, string> = {
  stated_fact: "Fatto dichiarato",
  preference: "Preferenza",
  inference: "Deduzione",
  hypothesis: "Ipotesi",
  temporary: "Temporaneo",
};

export const LINK_RELATION_LABELS: Record<V4LinkRelation, string> = {
  related_to: "Correlato a",
  supports: "Supporta",
  contradicts: "Aggiorna / contraddice",
  supersedes: "Sostituisce",
  part_of_project: "Parte del progetto",
  derived_from: "Derivato da",
};

function baseUrl(endpoint: string): string {
  if (!validateEndpoint(endpoint)) {
    throw new Error("Indirizzo backend non valido.");
  }
  return `${endpoint.replace(/\/$/, "")}/api/v1/memory`;
}

async function readError(response: Response, fallback: string): Promise<string> {
  try {
    const data = (await response.json()) as { detail?: unknown; error?: unknown };
    if (typeof data.detail === "string" && data.detail.trim()) return data.detail.trim();
    if (typeof data.error === "string" && data.error.trim()) return data.error.trim();
  } catch {
    /* Ignora body non JSON */
  }
  return fallback;
}

async function requestJson<T>(
  endpoint: string,
  path: string,
  init?: RequestInit,
  fallback = "Operazione memoria non riuscita.",
): Promise<T> {
  const url = `${baseUrl(endpoint)}${path}`;
  const response = await fetch(url, {
    ...init,
    credentials: "omit",
    signal: init?.signal ?? AbortSignal.timeout(10000),
    headers: mergeHeaders(
      {
        "Content-Type": "application/json",
        ...buildBackendAuthHeaders(url),
      },
      init?.headers,
    ),
  });
  if (!response.ok) {
    throw new Error(await readError(response, fallback));
  }
  return (await response.json()) as T;
}

export function fetchMemoryStats(endpoint: string): Promise<MemoryStatsDto> {
  return requestJson<MemoryStatsDto>(endpoint, "/stats");
}

export function fetchMemoryItems(
  endpoint: string,
  params: {
    q?: string | undefined;
    kind?: V4MemoryKind | undefined;
    includeSuperseded?: boolean | undefined;
    includeSensitive?: boolean | undefined;
  } = {},
): Promise<MemoryItemDto[]> {
  const qs = new URLSearchParams();
  if (params.q?.trim()) qs.set("q", params.q.trim());
  if (params.kind) qs.set("kind", params.kind);
  qs.set("include_superseded", String(params.includeSuperseded ?? true));
  qs.set("include_sensitive", String(params.includeSensitive ?? true));
  return requestJson<MemoryItemDto[]>(endpoint, `/items?${qs.toString()}`);
}

export function createMemoryItem(
  endpoint: string,
  payload: MemoryCreateDto,
): Promise<MemoryItemDto> {
  return requestJson<MemoryItemDto>(endpoint, "/items", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateMemoryItem(
  endpoint: string,
  id: string,
  payload: Partial<MemoryCreateDto> & { status?: V4MemoryStatus },
): Promise<MemoryItemDto> {
  return requestJson<MemoryItemDto>(endpoint, `/items/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export function deleteMemoryItem(endpoint: string, id: string): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(endpoint, `/items/${encodeURIComponent(id)}`, {
    method: "DELETE",
  });
}

export function deleteMemoryCategory(
  endpoint: string,
  kind: V4MemoryKind,
): Promise<{ deleted: number; kind: string }> {
  return requestJson<{ deleted: number; kind: string }>(
    endpoint,
    `/categories/${encodeURIComponent(kind)}`,
    { method: "DELETE" },
  );
}

export function fetchMemoryLinks(endpoint: string, memoryId?: string): Promise<MemoryLinkDto[]> {
  const qs = memoryId ? `?memory_id=${encodeURIComponent(memoryId)}` : "";
  return requestJson<MemoryLinkDto[]>(endpoint, `/links${qs}`);
}

export function createMemoryLink(
  endpoint: string,
  payload: {
    source_id: string;
    target_id: string;
    relation: V4LinkRelation;
    reason?: string | undefined;
  },
): Promise<MemoryLinkDto> {
  return requestJson<MemoryLinkDto>(endpoint, "/links", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteMemoryLink(endpoint: string, linkId: string): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(endpoint, `/links/${encodeURIComponent(linkId)}`, {
    method: "DELETE",
  });
}

export function fetchMemoryPolicy(endpoint: string): Promise<MemoryPolicyDto> {
  return requestJson<MemoryPolicyDto>(endpoint, "/policy");
}

export function updateMemoryPolicy(
  endpoint: string,
  patch: Partial<MemoryPolicyDto>,
): Promise<MemoryPolicyDto> {
  return requestJson<MemoryPolicyDto>(endpoint, "/policy", {
    method: "POST",
    body: JSON.stringify(patch),
  });
}

export function fetchMemoryBackups(
  endpoint: string,
): Promise<{ backups_dir: string; items: MemoryBackupItemDto[] }> {
  return requestJson<{ backups_dir: string; items: MemoryBackupItemDto[] }>(endpoint, "/backups");
}

export function createMemoryBackup(
  endpoint: string,
): Promise<{ created: string; items: MemoryBackupItemDto[] }> {
  return requestJson<{ created: string; items: MemoryBackupItemDto[] }>(endpoint, "/backups", {
    method: "POST",
  });
}

export function restoreMemoryBackup(
  endpoint: string,
  backupName: string,
): Promise<{ restored: string; integrity: MemoryIntegrityDto }> {
  return requestJson<{ restored: string; integrity: MemoryIntegrityDto }>(
    endpoint,
    "/backups/restore",
    {
      method: "POST",
      body: JSON.stringify({ backup_name: backupName }),
    },
  );
}

export function exportMemoryData(endpoint: string): Promise<Record<string, unknown>> {
  return requestJson<Record<string, unknown>>(endpoint, "/export?include_conversations=true");
}

export function importMemoryData(
  endpoint: string,
  payload: Record<string, unknown>,
  replace: boolean,
): Promise<{ imported_memories: number; imported_links: number; imported_messages: number }> {
  return requestJson(endpoint, "/import", {
    method: "POST",
    body: JSON.stringify({ payload, replace }),
  });
}

export function wipeAllMemoryData(
  endpoint: string,
  includeConversations: boolean,
): Promise<{ deleted_memories: number }> {
  return requestJson(
    endpoint,
    `/all?confirm=true&include_conversations=${String(includeConversations)}`,
    { method: "DELETE" },
  );
}

export function fetchStoredConversations(endpoint: string): Promise<StoredConversationDto[]> {
  return requestJson<StoredConversationDto[]>(endpoint, "/conversations");
}

export function fetchStoredConversationMessages(
  endpoint: string,
  conversationId: string,
): Promise<StoredMessageDto[]> {
  return requestJson<StoredMessageDto[]>(
    endpoint,
    `/conversations/${encodeURIComponent(conversationId)}/messages`,
  );
}

export function deleteStoredConversation(
  endpoint: string,
  conversationId: string,
): Promise<{ deleted: boolean }> {
  return requestJson<{ deleted: boolean }>(
    endpoint,
    `/conversations/${encodeURIComponent(conversationId)}`,
    { method: "DELETE" },
  );
}

export function getExtractionStatus(endpoint: string): Promise<ExtractionStatsDto> {
  return requestJson<ExtractionStatsDto>(endpoint, "/extractions/status");
}

export function retryExtractions(
  endpoint: string,
  limit = 50,
): Promise<{
  retried: number;
  completed: number;
  failed: number;
  memories_saved: number;
  [key: string]: unknown;
}> {
  return requestJson(endpoint, `/extractions/retry?limit=${encodeURIComponent(String(limit))}`, {
    method: "POST",
    signal: AbortSignal.timeout(30000),
  });
}

export type ExperienceKind =
  "error" | "success" | "correction" | "preference_rule" | "workaround" | "proposal";

export type ExperienceScopeType =
  "permanent" | "preference" | "situational" | "occasional" | "unverified";

export interface ExperienceRecordDto {
  id: string;
  kind: ExperienceKind;
  situation: string;
  goal: string;
  actions: string[];
  tools_used: string[];
  outcome_status: string;
  observed_result: string;
  error_summary: string;
  identified_cause: string;
  solution: string;
  component: string;
  confidence: number;
  evidence_count: number;
  success_count: number;
  failure_count: number;
  environment_scope: string;
  limitations: string;
  scope_type: ExperienceScopeType;
  epistemic_status: string;
  sensitivity: string;
  status: string;
  created_at: string;
  updated_at: string;
  score?: number | null | undefined;
  match_reason?: string | null | undefined;
}

export interface StrategyStatsDto {
  tool_name: string;
  context_key: string;
  environment_scope: string;
  success_count: number;
  failure_count: number;
  reliability: number;
  last_error: string;
  preferred_alternative: string;
  updated_at: string;
}

export interface ImprovementProposalDto {
  id: string;
  category: string;
  title: string;
  description: string;
  rationale: string;
  source_experience_id: string | null;
  risk_level: string;
  status: string;
  auto_applicable: boolean;
  created_at: string;
  updated_at: string;
}

export interface ExperienceStatsDto {
  total_active: number;
  by_kind: Record<string, number>;
  strategy_entries: number;
  pending_proposals: number;
  fts5_enabled: boolean;
  auto_modify_enabled: boolean;
}

export const EXPERIENCE_KIND_LABELS: Record<ExperienceKind, string> = {
  error: "Errore osservato",
  success: "Successo verificato",
  correction: "Correzione utente",
  preference_rule: "Preferenza operativa",
  workaround: "Soluzione alternativa",
  proposal: "Proposta",
};

export const EXPERIENCE_SCOPE_LABELS: Record<ExperienceScopeType, string> = {
  permanent: "Permanente",
  preference: "Preferenza",
  situational: "Situazionale",
  occasional: "Occasionale",
  unverified: "Da verificare",
};

export function fetchExperiences(
  endpoint: string,
  params: {
    q?: string | undefined;
    kind?: ExperienceKind | undefined;
    limit?: number | undefined;
  } = {},
): Promise<ExperienceRecordDto[]> {
  const qs = new URLSearchParams();
  if (params.q) qs.set("q", params.q);
  if (params.kind) qs.set("kind", params.kind);
  qs.set("limit", String(params.limit ?? 100));
  return requestJson<ExperienceRecordDto[]>(endpoint, `/experiences?${qs.toString()}`);
}

export function fetchExperienceStats(endpoint: string): Promise<ExperienceStatsDto> {
  return requestJson<ExperienceStatsDto>(endpoint, "/experiences/stats");
}

export function fetchStrategyStats(endpoint: string): Promise<StrategyStatsDto[]> {
  return requestJson<StrategyStatsDto[]>(endpoint, "/experiences/strategies");
}

export function updateExperienceItem(
  endpoint: string,
  id: string,
  patch: {
    solution?: string | undefined;
    limitations?: string | undefined;
    identified_cause?: string | undefined;
    scope_type?: ExperienceScopeType | undefined;
    status?: string | undefined;
  },
): Promise<ExperienceRecordDto> {
  return requestJson<ExperienceRecordDto>(endpoint, `/experiences/${encodeURIComponent(id)}`, {
    method: "PATCH",
    body: JSON.stringify(patch),
  });
}

export function deleteExperienceItem(
  endpoint: string,
  id: string,
): Promise<{ deleted: boolean; id: string }> {
  return requestJson<{ deleted: boolean; id: string }>(
    endpoint,
    `/experiences/${encodeURIComponent(id)}`,
    { method: "DELETE" },
  );
}

export function fetchImprovementProposals(endpoint: string): Promise<ImprovementProposalDto[]> {
  return requestJson<ImprovementProposalDto[]>(endpoint, "/experiences/proposals");
}

export function deleteImprovementProposal(
  endpoint: string,
  propId: string,
): Promise<{ deleted: boolean; id: string }> {
  return requestJson<{ deleted: boolean; id: string }>(
    endpoint,
    `/experiences/proposals/${encodeURIComponent(propId)}`,
    { method: "DELETE" },
  );
}
