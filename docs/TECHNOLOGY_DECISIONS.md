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

## In uso nel backend (`backend/`)
- Python (>= 3.11; target locale Windows 11 Python 3.14.4) + FastAPI + Pydantic v2 / `pydantic-settings` + `httpx`.
- Ollama locale (`127.0.0.1:11434`, modello configurato localmente dall'utente, es. `qwen3.5:27b`) con streaming reale NDJSON (V1).
- Infrastruttura vocale astratta V2 (`backend/app/voice/`): nessuna libreria audio o motore STT/TTS/VAD installato in questa fase.

## Tecnologie vocali candidate (non installate — dettagli in `VOICE_ARCHITECTURE.md`)
- **STT (V3):** `faster-whisper` (MIT) + `CTranslate2` (MIT), inizialmente su CPU (`JARVIS_VOICE_DEVICE=cpu`) per preservare la VRAM RTX 4090 dedicata a `qwen3.5:27b`. Compatibilità Windows CPython 3.14 verificata solo a livello documentale, non ancora testata localmente.
- **VAD (V4):** `Silero VAD` (`silero_vad.onnx`, MIT) eseguito con `onnxruntime` (MIT) **senza PyTorch**.
- **TTS (V3):** `Piper` come eseguibile standalone locale (`rhasspy/piper` archiviato MIT vs `OHF-Voice/piper1-gpl` attivo GPL-3.0-or-later con `espeak-ng` integrato).

## Non ancora in uso
Tauri 2, WebSocket, SSE strutturato, llama.cpp, SQLite, database vettoriale, cifratura e motori vocali reali (`faster-whisper`, `onnxruntime`, `Piper`). Nessuna dipendenza cloud AI/database introdotta.
