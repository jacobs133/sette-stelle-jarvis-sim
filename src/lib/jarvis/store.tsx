import { createContext, useContext, useState, type ReactNode } from "react";
import { defaultSettings } from "./api";
import { memories as initialMemories, tasks as initialTasks } from "./demo";
import {
  initialBackendStatus,
  type Memory,
  type Task,
  type Settings,
  type CoreState,
  type HealthStatus,
} from "./contracts";
export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  time: string;
}
export interface Conversation {
  id: string;
  title: string;
  messages: Message[];
}
function useJarvisState() {
  const [memories, setMemories] = useState<Memory[]>(initialMemories);
  const [tasks, setTasks] = useState<Task[]>(initialTasks);
  const [settings, setSettings] = useState<Settings>(defaultSettings);
  const [conversations, setConversations] = useState<Conversation[]>([
    { id: "initial", title: "Nuova conversazione", messages: [] },
  ]);
  const [activeConversation, setActiveConversation] = useState("initial");
  const [core, setCore] = useState<CoreState>("inattivo");
  const [backendStatus, setBackendStatus] = useState<HealthStatus>(initialBackendStatus);
  return {
    memories,
    setMemories,
    tasks,
    setTasks,
    settings,
    setSettings,
    conversations,
    setConversations,
    activeConversation,
    setActiveConversation,
    core,
    setCore,
    backendStatus,
    setBackendStatus,
  };
}
const Context = createContext<ReturnType<typeof useJarvisState> | null>(null);
export function JarvisProvider({ children }: { children: ReactNode }) {
  const state = useJarvisState();
  return <Context.Provider value={state}>{children}</Context.Provider>;
}
export function useJarvis() {
  const value = useContext(Context);
  if (!value) throw new Error("Contesto JARVIS non disponibile");
  return value;
}
export const i18n = {
  it: {
    app: "JARVIS",
    demo: "Modalità demo",
    unavailable: "Non disponibile",
    configured: "Configurato · non operativo",
  },
};
export function pageHead(title: string) {
  const description = "JARVIS — centro di comando personale, privato e local-first.";
  return {
    meta: [
      { title: `${title} · JARVIS` },
      { name: "description", content: description },
      { property: "og:title", content: `${title} · JARVIS` },
      { property: "og:description", content: description },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary" },
    ],
  };
}
