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
}
export interface JarvisApi {
  readonly simulated: boolean;
  health(): Promise<{ connected: boolean; message: string }>;
  system(): Promise<SystemStatus>;
  tasks(): Promise<Task[]>;
  agents(): Promise<Agent[]>;
  memories(): Promise<Memory[]>;
  settings(): Promise<Partial<Settings>>;
  saveSettings(value: Settings): Promise<void>;
  stream(message: string, signal: AbortSignal): AsyncIterable<string>;
}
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
