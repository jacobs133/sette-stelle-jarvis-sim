import { z } from "zod";
import { agents, memories, tasks } from "./demo";
import {
  emptySystem,
  validateEndpoint,
  type ChatStreamMeta,
  type HealthStatus,
  type JarvisApi,
  type RouterMode,
  type Settings,
  type StreamOptions,
} from "./contracts";

const VALID_ROUTER_MODES = new Set<string>(["auto", "speed", "quality", "manual"]);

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
  };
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
    const response = await fetch(`${this.endpoint.replace(/\/$/, "")}/api/v1${path}`, {
      ...init,
      signal: init?.signal ?? AbortSignal.timeout(5000),
      headers: { "Content-Type": "application/json" },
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
  settings() {
    return this.request<Partial<Settings>>("/settings");
  }
  async saveSettings(value: Settings) {
    await this.request("/settings", { method: "PUT", body: JSON.stringify(value) });
  }
  async *stream(message: string, signal: AbortSignal, options?: StreamOptions) {
    const body: Record<string, unknown> = { message };
    if (options?.conversationId) body["conversation_id"] = options.conversationId;
    if (options?.history?.length) body["history"] = options.history;
    if (options?.model) body["model"] = options.model;
    if (options?.inputMode) body["input_mode"] = options.inputMode;

    const response = await fetch(`${this.endpoint.replace(/\/$/, "")}/api/v1/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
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
  context: 4096,
  microphone: "Non collegato",
  voice: "Non configurata",
  wakeWord: "Jarvis",
  retention: 30,
  logging: false,
  confirmations: true,
  startup: false,
};
