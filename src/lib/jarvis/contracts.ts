export type CoreState = "inattivo" | "ascolto" | "elaborazione" | "conversazione" | "errore";
export type Category = "Working" | "Episodic" | "Semantic" | "Procedural";
export interface Memory {
  id: string;
  title: string;
  content: string;
  category: Category;
  source: string;
  created: string;
  modified: string;
}
export interface Task {
  id: string;
  title: string;
  agent: string;
  status: "In corso" | "In attesa" | "Completata" | "Fallita" | "Annullata";
  priority: "Alta" | "Media" | "Bassa";
  detail: string;
}
export interface Agent {
  name: string;
  description: string;
  permissions: string[];
}
export interface SystemStatus {
  backend: boolean;
  model: string | null;
  cpu: number | null;
  gpu: number | null;
  ram: number | null;
  vram: number | null;
  storage: number | null;
}
export interface Settings {
  endpoint: string;
  adapter: "demo" | "http";
  offline: boolean;
  internet: boolean;
  theme: "scuro" | "chiaro";
  model: string;
  provider: string;
  temperature: number;
  context: number;
  microphone: string;
  voice: string;
  wakeWord: string;
  retention: number;
  logging: boolean;
  confirmations: boolean;
  startup: boolean;
  voiceLanguage: string;
  voiceMode: "push_to_talk" | "wake_word" | "continuous";
  voiceEnabled: boolean;
  micEnabled: boolean;
  pushToTalkEnabled: boolean;
  wakeWordEnabled: boolean;
  wakeWordThreshold: number;
  wakeWordConfirmationFrames: number;
  wakeWordNoiseFloor: number;
  followUpWindowS: number;
  sttModel: string;
  voiceDevice: "cpu" | "cuda" | "auto";
  ttsVoice: string;
  ttsSpeed: number;
  ttsVolume: number;
  microphoneDeviceId: string;
  voiceMaxAudioSeconds: number;
  vadThreshold: number;
  chatShowMemoryHint: boolean;
  chatHistoryWindow: number;
}
export interface SettingsSnapshot {
  values: Partial<Settings>;
  persisted: boolean;
  settingsPath: string | null;
  storageDir: string | null;
  lastError: string | null;
  corruptBackupPath: string | null;
}
export type SystemReadiness =
  "backend_unreachable" | "backend_ready" | "ollama_unreachable" | "model_missing" | "model_ready";
export type ChatRole = "system" | "user" | "assistant";
export interface ChatHistoryMessage {
  role: ChatRole;
  content: string;
}
export type RouterMode = "auto" | "speed" | "quality" | "manual";
export type InputMode = "text" | "voice";
export type ContextMode = "full" | "windowed" | "chunked";
export interface ChatStreamMeta {
  model: string;
  provider?: string | undefined;
  routerMode?: RouterMode | undefined;
  taskCategory?: string | undefined;
  taskLabel?: string | undefined;
  reason?: string | undefined;
  fallbackUsed?: boolean | undefined;
  selectionTimeMs?: number | undefined;
  memoryCount?: number | undefined;
  contextMode?: ContextMode | undefined;
  chunksTotal?: number | undefined;
  chunksSent?: number | undefined;
  messageSaved?: boolean | undefined;
}
export interface StreamOptions {
  conversationId?: string | undefined;
  history?: ChatHistoryMessage[] | undefined;
  model?: string | undefined;
  inputMode?: InputMode | undefined;
  temperature?: number | undefined;
  numCtx?: number | undefined;
  onMeta?: ((meta: ChatStreamMeta) => void) | undefined;
}
export interface HealthStatus {
  connected: boolean;
  status?: SystemReadiness | undefined;
  message: string;
  backendVersion?: string | undefined;
  provider?: string | undefined;
  model?: string | null | undefined;
  ollamaAvailable?: boolean | undefined;
  modelAvailable?: boolean | undefined;
  installedModels?: string[] | undefined;
  checkedAt?: string | undefined;
}
export interface JarvisApi {
  readonly simulated: boolean;
  health(): Promise<HealthStatus>;
  system(): Promise<SystemStatus>;
  tasks(): Promise<Task[]>;
  agents(): Promise<Agent[]>;
  memories(): Promise<Memory[]>;
  settings(): Promise<Partial<Settings>>;
  saveSettings(value: Settings): Promise<void>;
  stream(message: string, signal: AbortSignal, options?: StreamOptions): AsyncIterable<string>;
}
export const initialBackendStatus: HealthStatus = {
  connected: false,
  status: "backend_unreachable",
  message: "Backend non ancora verificato.",
};
export const emptySystem: SystemStatus = {
  backend: false,
  model: null,
  cpu: null,
  gpu: null,
  ram: null,
  vram: null,
  storage: null,
};
export function cancelTask(task: Task): Task {
  return task.status === "In corso" || task.status === "In attesa"
    ? { ...task, status: "Annullata" }
    : task;
}
export function validateEndpoint(value: string): boolean {
  try {
    const u = new URL(value);
    return (
      ["http:", "https:"].includes(u.protocol) && !u.username && !u.password && !u.search && !u.hash
    );
  } catch {
    return false;
  }
}
