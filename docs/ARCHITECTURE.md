# Architettura

```text
Presentation: src/routes + src/components/jarvis
        |
Application: JarvisProvider (stato della sessione + backendStatus reale)
        |
Service: JarvisApi
        |-- MockAdapter (demo esplicita)
        |-- HttpAdapter (richieste su azione dell'utente, /health validato con Zod)
        |
Backend locale: backend/app (FastAPI, solo 127.0.0.1:8000)
        |-- api/v1: /health, /providers/ollama/health, /voice/health, /chat, /chat/stream
        |-- services/chat.py: ChatService (indipendente dal provider, streaming V1)
        |-- providers/base.py: interfaccia astratta ModelProvider
        |-- providers/ollama.py: OllamaProvider (HTTP REST + NDJSON streaming locale via httpx)
        |-- memory/base.py: interfaccia astratta MemoryManager (NoOpMemoryManager)
        |-- voice/: infrastruttura vocale V2 (contratti, placeholder, VoiceRegistry, VoiceService)
        |
Ollama locale (127.0.0.1:11434) -> modello AI locale
```

Configurazione frontend: `defaultSettings`, `VITE_JARVIS_API_URL` (con fallback sicuro a `http://localhost:8000`), pagina Impostazioni. Non viene usato `localStorage`, `IndexedDB` o un database cloud: conversazioni e memorie sono solo di sessione finché non verrà introdotto SQLite nel backend.

Configurazione backend: `backend/app/config.py` (`pydantic-settings`, prefisso `JARVIS_`, file opzionale `backend/.env` escluso da Git), incluse le impostazioni `JARVIS_VOICE_*` (disabilitate di default, dispositivo `cpu`).

## Vincolo dello stack frontend
Il progetto usa TanStack Start e Router sopra React, TypeScript e Vite (non una SPA Vite pura). `vite.config.ts` utilizza i plugin aperti e Nitro (`node-server`) con porta `3000`. Il pacchetto `@lovable.dev/vite-tanstack-config` è stato rimosso. Per il futuro client desktop **Tauri 2** andrà pianificata la modalità di build statica/SPA.

## Porte di integrazione
- `contracts.ts`: DTO, stati di disponibilità reali (`SystemReadiness`) e interfaccia `JarvisApi`.
- `api.ts`: adapter demo e HTTP con validazione runtime Zod su `/health` e supporto opzionale a `conversation_id` / `history`.
- `platform.ts`: `PlatformPort`, con capacità native web disabilitate.
- `store.tsx`: stato applicativo della sessione e stato verificato del backend (`backendStatus`).
- `backend/app/providers/base.py`: contratto `ModelProvider` per aggiungere futuri runtime (es. `llama.cpp`) senza riscrivere il Core.
- `backend/app/memory/base.py`: contratto `MemoryManager` (attivo `NoOpMemoryManager` in Fase 1, zero persistenza) predisposto per il futuro Personal Memory System descritto in [MEMORY_ARCHITECTURE.md](MEMORY_ARCHITECTURE.md).
- `backend/app/voice/base.py`: contratti `SpeechToTextProvider`, `TextToSpeechProvider`, `VoiceActivityDetector` e `VoiceSessionManager` gestiti tramite `VoiceRegistry` e `VoiceService` (solo placeholder disabilitati in V2; dettagli in [VOICE_ARCHITECTURE.md](VOICE_ARCHITECTURE.md)).

## Stati reali dell'interfaccia
Il nucleo passa a elaborazione/conversazione durante l'invio, inattivo dopo fine/stop, errore per una richiesta fallita. Lo stato del backend nella barra superiore, in Dashboard, Conversazione e Sistema riflette soltanto l'esito dell'ultima verifica reale (`backend_unreachable`, `ollama_unreachable`, `model_missing`, `model_ready`). Ascolto vocale, agenti operativi e telemetria hardware restano disabilitati/non disponibili.
