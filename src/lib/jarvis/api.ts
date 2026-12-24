import { agents, memories, tasks } from "./demo";
import { emptySystem, validateEndpoint, type JarvisApi, type Settings } from "./contracts";
export class MockAdapter implements JarvisApi {
  readonly simulated = true;
  async health() {
    return { connected: false, message: "Mode demo: nessun backend collegato." };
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
  async *stream(_message: string, signal: AbortSignal) {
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
    if (!response.ok) throw new Error(`Servizio non disponibile (${response.status}).`);
    return (await response.json()) as T;
  }
  health() {
    return this.request<Awaited<ReturnType<JarvisApi["health"]>>>("/health");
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
  async *stream(message: string, signal: AbortSignal) {
    const response = await fetch(`${this.endpoint.replace(/\/$/, "")}/api/v1/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
      signal,
      credentials: "omit",
    });
    if (!response.ok || !response.body) throw new Error("Streaming non disponibile.");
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
export const defaultSettings: Settings = {
  endpoint: import.meta.env["VITE_JARVIS_API_URL"] ?? "http://localhost:8000",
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
