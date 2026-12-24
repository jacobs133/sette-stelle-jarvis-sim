import type { Agent, Memory, Task } from "./contracts";
export const agents: Agent[] = [
  {
    name: "Main Agent",
    description: "Coordina le richieste e il contesto della conversazione.",
    permissions: ["Conversazione", "Lettura memoria"],
  },
  {
    name: "Research Agent",
    description: "Ricerca e organizza informazioni, solo con autorizzazione.",
    permissions: ["Ricerca Internet (da autorizzare)"],
  },
  {
    name: "Coding Agent",
    description: "Analizza, scrive e verifica codice.",
    permissions: ["Lettura codice"],
  },
  {
    name: "Computer Agent",
    description: "Interagisce con le applicazioni della workstation.",
    permissions: ["Nessun permesso nativo"],
  },
  {
    name: "File Agent",
    description: "Organizza file e cartelle negli spazi autorizzati.",
    permissions: ["Nessun accesso ai file"],
  },
  {
    name: "System Agent",
    description: "Monitora risorse e disponibilità dei servizi locali.",
    permissions: ["Telemetria (non disponibile)"],
  },
  {
    name: "Planning Agent",
    description: "Scompone gli obiettivi in attività verificabili.",
    permissions: ["Pianificazione"],
  },
  {
    name: "Verification Agent",
    description: "Verifica risultati e criteri di completamento.",
    permissions: ["Verifica"],
  },
];
export const memories: Memory[] = [
  {
    id: "m1",
    title: "Architettura del progetto JARVIS",
    content:
      "Frontend modulare e backend Python indipendente. Nessun servizio AI cloud obbligatorio.",
    category: "Semantic",
    source: "Esempio dimostrativo",
    created: "2026-12-24T16:30:00",
    modified: "2026-12-24T16:30:00",
  },
  {
    id: "m2",
    title: "Contesto della sessione",
    content: "Esplorazione del centro di comando e delle funzionalità del frontend.",
    category: "Working",
    source: "Esempio dimostrativo",
    created: "2026-12-24T17:00:00",
    modified: "2026-12-24T17:00:00",
  },
  {
    id: "m3",
    title: "Prima configurazione",
    content: "Esempio di un evento passato: definizione dei principi local-first.",
    category: "Episodic",
    source: "Esempio dimostrativo",
    created: "2026-12-23T10:00:00",
    modified: "2026-12-23T10:00:00",
  },
  {
    id: "m4",
    title: "Verifica prima dell’esecuzione",
    content: "Richiedere una conferma prima di modificare o eliminare informazioni.",
    category: "Procedural",
    source: "Esempio dimostrativo",
    created: "2026-12-22T09:00:00",
    modified: "2026-12-22T09:00:00",
  },
];
export const tasks: Task[] = [
  {
    id: "t1",
    title: "Analisi della struttura del progetto",
    agent: "Coding Agent",
    status: "In corso",
    priority: "Alta",
    detail: "Scenario dimostrativo. Nessun processo è in esecuzione.",
  },
  {
    id: "t2",
    title: "Organizzazione della memoria",
    agent: "Main Agent",
    status: "In attesa",
    priority: "Media",
    detail: "Scenario dimostrativo, in attesa di un backend reale.",
  },
  {
    id: "t3",
    title: "Verifica dei requisiti di sicurezza",
    agent: "Verification Agent",
    status: "Completata",
    priority: "Alta",
    detail: "Esempio di cronologia, non è stata eseguita una verifica autonoma.",
  },
  {
    id: "t4",
    title: "Connessione al modello locale",
    agent: "System Agent",
    status: "Fallita",
    priority: "Bassa",
    detail: "Esempio: servizio locale non disponibile.",
  },
];
