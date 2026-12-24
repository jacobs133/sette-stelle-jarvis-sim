# Decisioni tecnologiche
## In uso
- React 19 + TypeScript: componenti e contratti standard.
- Vite 8 + Tailwind CSS 4: sviluppo e tema semantico, senza font o CSS remoti.
- TanStack Start/Router: imposto dal template disponibile. Scostamento dichiarato rispetto alla SPA Vite richiesta; routing per file e SSR, nessun servizio hosted obbligatorio.
- Lucide React: icone; SVG/CSS per il Core, senza media remoti o motori 3D.
- Radix UI: dialog, select e switch accessibili; Sonner: notifiche.
- react-markdown + remark-gfm: Markdown e blocchi codice, senza HTML raw.
- Vitest + Testing Library: test; Playwright usato per verifiche browser nell'ambiente di lavoro.
- Nitro: output server Node standalone e output della piattaforma; non è il backend AI Python.

## Dipendenze aggiunte
react-markdown 10.1.0 e remark-gfm 4.0.1. React, TypeScript, Vite, Tailwind, Lucide, Radix, Sonner, TanStack, Nitro e test runner erano nel template. Il package di configurazione della preview resta solo per compatibilità con l'editor; la configurazione standalone non lo importa.

## Non in uso
Tauri, Python, FastAPI, WebSocket, Ollama, llama.cpp, Whisper.cpp, SQLite, database vettoriale e cifratura: tecnologie future documentate, nessun servizio falso implementato. Nessuna dipendenza cloud AI/database introdotta.
