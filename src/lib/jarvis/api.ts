import { z } from "zod";
import { agents, memories, tasks } from "./demo";
import { buildBackendAuthHeaders, mergeHeaders } from "./session";
import {
  emptySystem,
  validateEndpoint,
  type ChatStreamMeta,
  type ContextMode,
  type HealthStatus,
  type JarvisApi,
  type RouterMode,
  type Settings,
  type SettingsSnapshot,
  type StreamOptions,
} from "./contracts";

const VALID_ROUTER_MODES = new Set<string>(["auto", "speed", "quality", "manual"]);
const VALID_CONTEXT_MODES = new Set<string>(["full", "windowed", "chunked"]);

function safeDecodeHeader(value: string | null): string | undefined {
  if (!value) return undefined;
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export function parseChatStreamMetaHeaders(headers: Headers): ChatStreamMeta | null {
  const model = headers.get("X-Jarvis-Model")?.trim();
  if (!model) return null;
  const rawMode = headers.get("X-Jarvis-Router-Mode")?.trim().toLowerCase();
  const routerMode =
    rawMode && VALID_ROUTER_MODES.has(rawMode) ? (rawMode as RouterMode) : undefined;
  const rawTime = headers.get("X-Jarvis-Router-Time-Ms");
  const parsedTime = rawTime ? Number(rawTime) : NaN;
  const rawMemoryCount = headers.get("X-Jarvis-Memory-Count")?.trim();
  const parsedMemoryCount = rawMemoryCount ? Number(rawMemoryCount) : NaN;
  const memoryCount =
    Number.isInteger(parsedMemoryCount) && parsedMemoryCount >= 0 ? parsedMemoryCount : undefined;
  const rawContextMode = headers.get("X-Jarvis-Context-Mode")?.trim().toLowerCase();
  const contextMode =
    rawContextMode && VALID_CONTEXT_MODES.has(rawContextMode)
      ? (rawContextMode as ContextMode)
      : undefined;
  const rawChunksTotal = headers.get("X-Jarvis-Chunks-Total")?.trim();
  const parsedChunksTotal = rawChunksTotal ? Number(rawChunksTotal) : NaN;
  const chunksTotal =
    Number.isInteger(parsedChunksTotal) && parsedChunksTotal >= 1 ? parsedChunksTotal : undefined;
  const rawChunksSent = headers.get("X-Jarvis-Chunks-Sent")?.trim();
  const parsedChunksSent = rawChunksSent ? Number(rawChunksSent) : NaN;
  const chunksSent =
    Number.isInteger(parsedChunksSent) && parsedChunksSent >= 1 ? parsedChunksSent : undefined;
  const rawMessageSaved = headers.get("X-Jarvis-Message-Saved")?.trim().toLowerCase();
  const messageSaved =
    rawMessageSaved === "true" ? true : rawMessageSaved === "false" ? false : undefined;
  return {
    model,
    provider: headers.get("X-Jarvis-Provider")?.trim() || undefined,
    routerMode,
    taskCategory: headers.get("X-Jarvis-Router-Task")?.trim() || undefined,
    taskLabel: safeDecodeHeader(headers.get("X-Jarvis-Router-Task-Label")),
    reason: safeDecodeHeader(headers.get("X-Jarvis-Router-Reason")),
    fallbackUsed: headers.get("X-Jarvis-Router-Fallback") === "true",
    selectionTimeMs: Number.isFinite(parsedTime) ? parsedTime : undefined,
    ...(memoryCount !== undefined ? { memoryCount } : {}),
    ...(contextMode !== undefined ? { contextMode } : {}),
    ...(chunksTotal !== undefined ? { chunksTotal } : {}),
    ...(chunksSent !== undefined ? { chunksSent } : {}),
    ...(messageSaved !== undefined ? { messageSaved } : {}),
  };
}

interface BackendSettingsSnapshotDto {
  values?: Record<string, unknown>;
  persisted?: boolean;
  settings_path?: string | null;
  storage_dir?: string | null;
  last_error?: string | null;
  corrupt_backup_path?: string | null;
}

export function mapBackendSettingsToFrontend(raw: Record<string, unknown>): Partial<Settings> {
  const out: Partial<Settings> = {};
  if (typeof raw["endpoint"] === "string" && raw["endpoint"].trim()) {
    out.endpoint = raw["endpoint"].trim();
  }
  if (raw["adapter"] === "http" || raw["adapter"] === "mock") {
    out.adapter = raw["adapter"] === "mock" ? "demo" : "http";
  }
  if (typeof raw["offline"] === "boolean") out.offline = raw["offline"];
  if (typeof raw["internet"] === "boolean") out.internet = raw["internet"];
  if (raw["theme"] === "dark" || raw["theme"] === "light" || raw["theme"] === "system") {
    out.theme = raw["theme"] === "light" ? "chiaro" : "scuro";
  }
  if (typeof raw["model"] === "string" && raw["model"].trim()) out.model = raw["model"].trim();
  if (typeof raw["provider"] === "string" && raw["provider"].trim()) {
    out.provider = raw["provider"].trim();
  }
  if (typeof raw["temperature"] === "number" && Number.isFinite(raw["temperature"])) {
    out.temperature = raw["temperature"];
  }
  if (typeof raw["context"] === "number" && Number.isFinite(raw["context"])) {
    out.context = raw["context"];
  }
  if (typeof raw["retention"] === "number" && Number.isFinite(raw["retention"])) {
    out.retention = raw["retention"];
  }
  if (raw["logging"] === "off" || raw["logging"] === "errors" || raw["logging"] === "metadata") {
    out.logging = raw["logging"] !== "off";
  } else if (typeof raw["logging"] === "boolean") {
    out.logging = raw["logging"];
  }
  if (typeof raw["confirmations"] === "boolean") out.confirmations = raw["confirmations"];
  if (typeof raw["startup"] === "boolean") {
    out.startup = raw["startup"];
  } else if (raw["startup"] === "chat" || raw["startup"] === "memory") {
    out.startup = true;
  } else if (raw["startup"] === "home") {
    out.startup = false;
  }
  if (typeof raw["voice_language"] === "string" && raw["voice_language"].trim()) {
    out.voiceLanguage = raw["voice_language"].trim();
  }
  if (
    raw["voice_mode"] === "push_to_talk" ||
    raw["voice_mode"] === "wake_word" ||
    raw["voice_mode"] === "continuous"
  ) {
    out.voiceMode = raw["voice_mode"];
  }
  if (typeof raw["voice"] === "boolean") out.voiceEnabled = raw["voice"];
  if (typeof raw["microphone"] === "boolean") out.micEnabled = raw["microphone"];
  if (typeof raw["push_to_talk"] === "boolean") out.pushToTalkEnabled = raw["push_to_talk"];
  if (typeof raw["wake_word"] === "boolean") out.wakeWordEnabled = raw["wake_word"];
  if (
    typeof raw["wake_word_threshold"] === "number" &&
    Number.isFinite(raw["wake_word_threshold"])
  ) {
    out.wakeWordThreshold = raw["wake_word_threshold"];
  }
  if (
    typeof raw["wake_word_confirmation_frames"] === "number" &&
    Number.isFinite(raw["wake_word_confirmation_frames"])
  ) {
    out.wakeWordConfirmationFrames = Math.round(raw["wake_word_confirmation_frames"]);
  }
  if (
    typeof raw["wake_word_noise_floor"] === "number" &&
    Number.isFinite(raw["wake_word_noise_floor"])
  ) {
    out.wakeWordNoiseFloor = raw["wake_word_noise_floor"];
  }
  if (typeof raw["follow_up_window_s"] === "number" && Number.isFinite(raw["follow_up_window_s"])) {
    out.followUpWindowS = raw["follow_up_window_s"];
  }
  const voiceEngine = raw["voice_engine"];
  if (voiceEngine && typeof voiceEngine === "object" && !Array.isArray(voiceEngine)) {
    const ve = voiceEngine as Record<string, unknown>;
    if (typeof ve["stt_model"] === "string" && ve["stt_model"].trim()) {
      out.sttModel = ve["stt_model"].trim();
    }
    if (ve["device"] === "cpu" || ve["device"] === "cuda" || ve["device"] === "auto") {
      out.voiceDevice = ve["device"];
    }
  }
  if (typeof raw["tts_voice"] === "string" && raw["tts_voice"].trim()) {
    out.ttsVoice = raw["tts_voice"].trim();
    out.voice = raw["tts_voice"].trim();
  }
  if (typeof raw["tts_speed"] === "number" && Number.isFinite(raw["tts_speed"])) {
    out.ttsSpeed = raw["tts_speed"];
  }
  if (typeof raw["tts_volume"] === "number" && Number.isFinite(raw["tts_volume"])) {
    out.ttsVolume = raw["tts_volume"];
  }
  if (typeof raw["microphone_device_id"] === "string") {
    out.microphoneDeviceId = raw["microphone_device_id"];
  }
  if (
    typeof raw["voice_max_audio_seconds"] === "number" &&
    Number.isFinite(raw["voice_max_audio_seconds"])
  ) {
    out.voiceMaxAudioSeconds = raw["voice_max_audio_seconds"];
  }
  if (typeof raw["vad_threshold"] === "number" && Number.isFinite(raw["vad_threshold"])) {
    out.vadThreshold = raw["vad_threshold"];
  }
  if (typeof raw["chat_show_memory_hint"] === "boolean") {
    out.chatShowMemoryHint = raw["chat_show_memory_hint"];
  }
  if (
    typeof raw["chat_history_window"] === "number" &&
    Number.isFinite(raw["chat_history_window"])
  ) {
    out.chatHistoryWindow = raw["chat_history_window"];
  }
  return out;
}

export function mapFrontendSettingsToBackend(patch: Partial<Settings>): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  if (patch.endpoint !== undefined) out["endpoint"] = patch.endpoint;
  if (patch.adapter !== undefined) out["adapter"] = patch.adapter === "demo" ? "mock" : "http";
  if (patch.offline !== undefined) out["offline"] = patch.offline;
  if (patch.internet !== undefined) out["internet"] = patch.internet;
  if (patch.theme !== undefined) out["theme"] = patch.theme === "chiaro" ? "light" : "dark";
  if (patch.model !== undefined) out["model"] = patch.model;
  if (patch.provider !== undefined) out["provider"] = patch.provider;
  if (patch.temperature !== undefined) out["temperature"] = patch.temperature;
  if (patch.context !== undefined) out["context"] = patch.context;
  if (patch.retention !== undefined) out["retention"] = patch.retention;
  if (patch.logging !== undefined) out["logging"] = patch.logging ? "metadata" : "off";
  if (patch.confirmations !== undefined) out["confirmations"] = patch.confirmations;
  if (patch.startup !== undefined) out["startup"] = patch.startup ? "chat" : "home";
  if (patch.voiceLanguage !== undefined) out["voice_language"] = patch.voiceLanguage;
  if (patch.voiceMode !== undefined) out["voice_mode"] = patch.voiceMode;
  if (patch.voiceEnabled !== undefined) out["voice"] = patch.voiceEnabled;
  if (patch.micEnabled !== undefined) out["microphone"] = patch.micEnabled;
  if (patch.pushToTalkEnabled !== undefined) out["push_to_talk"] = patch.pushToTalkEnabled;
  if (patch.wakeWordEnabled !== undefined) out["wake_word"] = patch.wakeWordEnabled;
  if (patch.wakeWordThreshold !== undefined) {
    out["wake_word_threshold"] = patch.wakeWordThreshold;
  }
  if (patch.wakeWordConfirmationFrames !== undefined) {
    out["wake_word_confirmation_frames"] = patch.wakeWordConfirmationFrames;
  }
  if (patch.wakeWordNoiseFloor !== undefined) {
    out["wake_word_noise_floor"] = patch.wakeWordNoiseFloor;
  }
  if (patch.followUpWindowS !== undefined) out["follow_up_window_s"] = patch.followUpWindowS;
  if (patch.sttModel !== undefined || patch.voiceDevice !== undefined) {
    const enginePatch: Record<string, unknown> = {};
    if (patch.sttModel !== undefined) enginePatch["stt_model"] = patch.sttModel;
    if (patch.voiceDevice !== undefined) enginePatch["device"] = patch.voiceDevice;
    out["voice_engine"] = enginePatch;
  }
  if (patch.ttsVoice !== undefined) out["tts_voice"] = patch.ttsVoice;
  if (patch.ttsSpeed !== undefined) out["tts_speed"] = patch.ttsSpeed;
  if (patch.ttsVolume !== undefined) out["tts_volume"] = patch.ttsVolume;
  if (patch.microphoneDeviceId !== undefined) {
    out["microphone_device_id"] = patch.microphoneDeviceId;
  }
  if (patch.voiceMaxAudioSeconds !== undefined) {
    out["voice_max_audio_seconds"] = patch.voiceMaxAudioSeconds;
  }
  if (patch.vadThreshold !== undefined) out["vad_threshold"] = patch.vadThreshold;
  if (patch.chatShowMemoryHint !== undefined) {
    out["chat_show_memory_hint"] = patch.chatShowMemoryHint;
  }
  if (patch.chatHistoryWindow !== undefined) {
    out["chat_history_window"] = patch.chatHistoryWindow;
  }
  return out;
}

const readinessSchema = z.enum([
  "backend_unreachable",
  "backend_ready",
  "ollama_unreachable",
  "model_missing",
  "model_ready",
]);

const healthResponseSchema = z.object({
  connected: z.boolean(),
  status: readinessSchema.optional(),
  message: z.string(),
  backend_version: z.string().optional(),
  provider: z.string().optional(),
  model: z.string().nullable().optional(),
  ollama_available: z.boolean().optional(),
  model_available: z.boolean().optional(),
  installed_models: z.array(z.string()).optional(),
  checked_at: z.string().optional(),
});

async function extractBackendError(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: unknown };
    if (typeof payload.error === "string" && payload.error.trim()) return payload.error.trim();
  } catch {
    /* Non-JSON body: keep safe fallback message. */
  }
  return fallback;
}

export class MockAdapter implements JarvisApi {
  readonly simulated = true;
  async health(): Promise<HealthStatus> {
    return {
      connected: false,
      status: "backend_unreachable",
      message: "Modalità demo: nessun backend collegato.",
    };
  }
  async system() {
    return { ...emptySystem };
  }
  async tasks() {
    return tasks.map((t) => ({ ...t }));
  }
  async agents() {
    return agents.map((a) => ({ ...a }));
  }
  async memories() {
    return memories.map((m) => ({ ...m }));
  }
  async settings() {
    return {};
  }
  async saveSettings(_value: Settings) {
    /* The application context owns session configuration. */
  }
  async *stream(_message: string, signal: AbortSignal, _options?: StreamOptions) {
    const text =
      '**Risposta dimostrativa**\n\nL’interfaccia di JARVIS è pronta. Non sono un modello AI attivo: questa risposta verifica soltanto la visualizzazione in streaming.\n\nIl futuro backend Python collegherà il tuo modello locale, mantenendo i dati sotto il tuo controllo.\n\n```python\n# Punto di integrazione futuro\nbackend = "http://localhost:8000"\n```';
    for (const part of text.match(/.{1,14}|\n/g) ?? []) {
      if (signal.aborted) return;
      await new Promise<void>((resolve) => {
        const finish = () => {
          clearTimeout(timer);
          signal.removeEventListener("abort", finish);
          resolve();
        };
        const timer = setTimeout(finish, 25);
        signal.addEventListener("abort", finish, { once: true });
      });
      if (signal.aborted) return;
      yield part;
    }
  }
}
export class HttpAdapter implements JarvisApi {
  readonly simulated = false;
  constructor(private endpoint: string) {
    if (!validateEndpoint(endpoint)) throw new Error("Indirizzo backend non valido.");
  }
  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const url = `${this.endpoint.replace(/\/$/, "")}/api/v1${path}`;
    const response = await fetch(url, {
      ...init,
      signal: init?.signal ?? AbortSignal.timeout(5000),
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
      throw new Error(
        await extractBackendError(response, `Servizio non disponibile (${response.status}).`),
      );
    }
    return (await response.json()) as T;
  }
  async health(): Promise<HealthStatus> {
    const raw = await this.request<unknown>("/health");
    const parsed = healthResponseSchema.safeParse(raw);
    if (!parsed.success) {
      throw new Error("Risposta di stato del backend non valida.");
    }
    const data = parsed.data;
    return {
      connected: data.connected,
      status: data.status ?? (data.connected ? "backend_ready" : "backend_unreachable"),
      message: data.message,
      backendVersion: data.backend_version,
      provider: data.provider,
      model: data.model,
      ollamaAvailable: data.ollama_available,
      modelAvailable: data.model_available,
      installedModels: data.installed_models,
      checkedAt: data.checked_at,
    };
  }
  system() {
    return this.request<Awaited<ReturnType<JarvisApi["system"]>>>("/system");
  }
  tasks() {
    return this.request<Awaited<ReturnType<JarvisApi["tasks"]>>>("/tasks");
  }
  agents() {
    return this.request<Awaited<ReturnType<JarvisApi["agents"]>>>("/agents");
  }
  memories() {
    return this.request<Awaited<ReturnType<JarvisApi["memories"]>>>("/memories");
  }
  async settingsSnapshot(): Promise<SettingsSnapshot> {
    const raw = await this.request<BackendSettingsSnapshotDto>("/settings");
    const values = raw?.values && typeof raw.values === "object" ? raw.values : {};
    return {
      values: mapBackendSettingsToFrontend(values),
      persisted: raw?.persisted === true,
      settingsPath: typeof raw?.settings_path === "string" ? raw.settings_path : null,
      storageDir: typeof raw?.storage_dir === "string" ? raw.storage_dir : null,
      lastError: typeof raw?.last_error === "string" ? raw.last_error : null,
      corruptBackupPath:
        typeof raw?.corrupt_backup_path === "string" ? raw.corrupt_backup_path : null,
    };
  }
  async saveSettingsSnapshot(patch: Partial<Settings>): Promise<SettingsSnapshot> {
    const raw = await this.request<BackendSettingsSnapshotDto>("/settings", {
      method: "PUT",
      body: JSON.stringify({ values: mapFrontendSettingsToBackend(patch) }),
    });
    const values = raw?.values && typeof raw.values === "object" ? raw.values : {};
    return {
      values: mapBackendSettingsToFrontend(values),
      persisted: raw?.persisted === true,
      settingsPath: typeof raw?.settings_path === "string" ? raw.settings_path : null,
      storageDir: typeof raw?.storage_dir === "string" ? raw.storage_dir : null,
      lastError: typeof raw?.last_error === "string" ? raw.last_error : null,
      corruptBackupPath:
        typeof raw?.corrupt_backup_path === "string" ? raw.corrupt_backup_path : null,
    };
  }
  async settings(): Promise<Partial<Settings>> {
    const snap = await this.settingsSnapshot();
    return snap.values;
  }
  async saveSettings(value: Settings) {
    await this.saveSettingsSnapshot(value);
  }
  async *stream(message: string, signal: AbortSignal, options?: StreamOptions) {
    const body: Record<string, unknown> = { message };
    if (options?.conversationId) body["conversation_id"] = options.conversationId;
    if (options?.history?.length) body["history"] = options.history;
    if (options?.model) body["model"] = options.model;
    if (options?.inputMode) body["input_mode"] = options.inputMode;
    if (typeof options?.temperature === "number" && Number.isFinite(options.temperature)) {
      body["temperature"] = options.temperature;
    }
    if (typeof options?.numCtx === "number" && Number.isFinite(options.numCtx)) {
      body["num_ctx"] = Math.round(options.numCtx);
    }

    const url = `${this.endpoint.replace(/\/$/, "")}/api/v1/chat/stream`;
    const response = await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...buildBackendAuthHeaders(url),
      },
      body: JSON.stringify(body),
      signal,
      credentials: "omit",
    });
    if (!response.ok) {
      throw new Error(await extractBackendError(response, "Generazione locale non disponibile."));
    }
    const meta = parseChatStreamMetaHeaders(response.headers);
    if (meta) options?.onMeta?.(meta);
    if (!response.body) throw new Error("Risposta vuota dal backend locale.");
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) break;
        yield decoder.decode(chunk.value, { stream: true });
      }
      const tail = decoder.decode();
      if (tail) yield tail;
    } finally {
      await reader.cancel();
      reader.releaseLock();
    }
  }
}
export function resolveDefaultEndpoint(rawValue: string | undefined): string {
  const cleaned = rawValue?.trim() ?? "";
  return cleaned || "http://localhost:8000";
}
export const defaultSettings: Settings = {
  endpoint: resolveDefaultEndpoint(import.meta.env["VITE_JARVIS_API_URL"]),
  adapter: "demo",
  offline: true,
  internet: false,
  theme: "scuro",
  model: "Non configurato",
  provider: "Ollama",
  temperature: 0.7,
  context: 8192,
  microphone: "Non collegato",
  voice: "it_IT-paola-medium",
  wakeWord: "Jarvis",
  retention: 90,
  logging: false,
  confirmations: true,
  startup: false,
  voiceLanguage: "it",
  voiceMode: "push_to_talk",
  voiceEnabled: false,
  micEnabled: true,
  pushToTalkEnabled: true,
  wakeWordEnabled: false,
  wakeWordThreshold: 0.35,
  wakeWordConfirmationFrames: 2,
  wakeWordNoiseFloor: 0.008,
  followUpWindowS: 18,
  sttModel: "small",
  voiceDevice: "cpu",
  ttsVoice: "it_IT-paola-medium",
  ttsSpeed: 1.0,
  ttsVolume: 1.0,
  microphoneDeviceId: "",
  voiceMaxAudioSeconds: 30,
  vadThreshold: 0.5,
  chatShowMemoryHint: true,
  chatHistoryWindow: 0,
};
