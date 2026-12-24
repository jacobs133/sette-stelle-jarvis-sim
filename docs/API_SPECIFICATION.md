# Specifica API — v1 (Fase 1 implementata)

Base locale: `http://127.0.0.1:8000` (configurabile nel frontend tramite `VITE_JARVIS_API_URL`, predefinito `http://localhost:8000`). Prefisso: `/api/v1`. Formato: JSON UTF-8 (eccetto `/chat/stream` di compatibilità). Nessuna credenziale nell'URL.

## Endpoint implementati nel backend Python (`backend/`)

| Metodo | Percorso | Stato | Risposta / uso |
| --- | --- | --- | --- |
| `GET` | `/api/v1/health` | **Implementato (Fase 1)** | Stato reale del backend, Ollama e modello: `{ connected, status, message, backend_version, provider, model, ollama_available, model_available, installed_models, checked_at }` |
| `GET` | `/api/v1/providers/ollama/health` | **Implementato (Fase 1)** | Verifica dettagliata di Ollama: `{ provider, status, available, model_available, configured_model, installed_models, message, checked_at }` |
| `POST` | `/api/v1/chat` | **Implementato (Fase 1)** | Risposta JSON completa (non-streaming) con `conversation_id`, `message_id`, `role`, `reply`, `provider`, `model`, `duration_ms`, `streamed: false` |
| `POST` | `/api/v1/chat/stream` | **Implementato (Streaming reale V1)** | Streaming incrementale reale da Ollama (NDJSON `POST /api/chat` con `stream: true`) inoltrato in `text/plain; charset=utf-8` per piena compatibilità con `HttpAdapter.stream()`; restituisce header `X-Jarvis-Streamed: true` |
| `GET` | `/api/v1/voice/health` | **Implementato (Infrastruttura V2)** | Stato reale del sottosistema vocale (`disabled`, `unconfigured`, `degraded`, `ready`, `error`), stato dettagliato di `stt`, `tts`, `vad`, provider selezionati, capacità realmente disponibili (`[]` in V2) ed eventuali errori di inizializzazione |

## Stati di disponibilità (`status`)

| Stato | Significato |
| --- | --- |
| `backend_unreachable` | Gestito dal frontend quando la richiesta HTTP fallisce o la modalità offline è attiva |
| `backend_ready` | Backend operativo (verifica generica senza stato dettagliato del provider) |
| `ollama_unreachable` | Backend operativo, ma Ollama non risponde su `JARVIS_OLLAMA_URL` |
| `model_missing` | Ollama raggiungibile, ma il modello configurato non è installato (`installed_models` elenca quelli presenti) |
| `model_ready` | Backend operativo, Ollama raggiungibile e modello configurato pronto |

## Contratto conversazionale (`ChatRequest`)

```json
{
  "conversation_id": "conv-123 (opzionale, generato dal server se omesso)",
  "message": "Ciao JARVIS",
  "history": [
    { "role": "system", "content": "..." },
    { "role": "user", "content": "..." },
    { "role": "assistant", "content": "..." }
  ],
  "model": null
}
```

- `conversation_id` accetta solo lettere, numeri, `-` e `_` (max 100 caratteri).
- `message` è obbligatorio (1–10.000 caratteri non vuoti).
- `history` è opzionale e predisposta per conversazioni multi-turno prima dell'introduzione di SQLite.
- Campi extra non previsti vengono rifiutati (`HTTP 422`).
- Il parametro `model` è disabilitato di default (`JARVIS_ALLOW_MODEL_OVERRIDE=false`).

## Streaming reale (V1) e futura evoluzione SSE / TTS

### Comportamento attuale di `POST /api/v1/chat/stream`

- Utilizza lo streaming NDJSON nativo di Ollama (`POST /api/chat` con `stream: true`) tramite `OllamaProvider.stream()` e `ChatService.stream_message()`.
- Trasmette il testo incrementale visibile in `text/plain; charset=utf-8` (compatibile senza modifiche con `HttpAdapter.stream()` del frontend).
- **Header di risposta:**
  - `X-Jarvis-Conversation-Id`: identificativo conversazione
  - `X-Jarvis-Message-Id`: identificativo messaggio assistente
  - `X-Jarvis-Provider`: provider locale attivo (es. `ollama`)
  - `X-Jarvis-Model`: modello configurato (es. `qwen3.5:27b`)
  - `X-Jarvis-Streamed: true`
  - `X-Accel-Buffering: no`
  - `Cache-Control: no-store`
- **Filtro del ragionamento interno (`thinking`):** il campo `message.thinking` di Ollama viene ignorato e gli eventuali tag `<think>...</think>` vengono filtrati in modalità streaming-safe (anche se spezzati tra più chunk), evitando che il ragionamento interno raggiunga l'utente o il futuro TTS.
- **Cancellazione reale:** quando il client chiude la connessione o interrompe la generazione (`AbortController`), il backend chiude `ChatStream` e la socket HTTP verso Ollama, fermando la generazione lato modello ed evitando di registrare turni incompleti in `MemoryManager`.
- **Gestione errori:**
  - *Prima del primo chunk*: l'endpoint attende il primo chunk visibile prima di inviare `HTTP 200`, così errori di connessione, timeout, modello mancante, risposta vuota o stream invalido restituiscono ancora risposte JSON standard (`404`, `502`, `503`, `504`).
  - *Durante lo streaming (dopo `HTTP 200`)*: poiché gli header HTTP sono già stati inviati, un eventuale errore del provider registra solo metadati nei log e chiude il flusso senza esporre stack trace.
- **Riutilizzo per voce (TTS) e SSE futuro:** `ChatService.stream_message()` restituisce `ChatStream` (`conversation_id`, `message_id`, `provider`, `model`, `stream`, `aclose()`), riutilizzabile direttamente sia dal futuro endpoint SSE sia dal futuro chunker testuale per la sintesi vocale (Piper).

### Formato streaming strutturato futuro (SSE consigliato)

Per trasmettere token incrementali **ed** eventi strutturati (inclusi errori a metà flusso) sulla stessa connessione HTTP compatibile con `AbortController`:

```text
event: meta
data: {"conversation_id":"...","message_id":"...","provider":"ollama","model":"qwen3.5:27b"}

event: token
data: {"delta":"Ciao"}

event: done
data: {"duration_ms":842,"finish_reason":"stop"}

event: error
data: {"code":"provider_timeout","error":"Il modello ha superato il tempo limite."}
```

## Stato infrastruttura vocale (`GET /api/v1/voice/health` — V2)

Restituisce sempre lo stato reale senza mai dichiarare disponibile un provider placeholder:

```json
{
  "enabled": false,
  "status": "disabled",
  "mode": "push_to_talk",
  "language": "it",
  "device": "cpu",
  "sample_rate": 16000,
  "channels": 1,
  "max_session_seconds": 300,
  "max_audio_seconds": 30,
  "capabilities": [],
  "errors": [],
  "stt": { "provider": "disabled", "status": "disabled", "configured": false, "initialized": false, "available": false, "capabilities": [], "message": "...", "error_code": null },
  "tts": { "provider": "disabled", "status": "disabled", "configured": false, "initialized": false, "available": false, "capabilities": [], "message": "...", "error_code": null },
  "vad": { "provider": "disabled", "status": "disabled", "configured": false, "initialized": false, "available": false, "capabilities": [], "message": "...", "error_code": null },
  "checked_at": "2026-01-01T00:00:00Z"
}
```

## Endpoint non ancora implementati (fasi successive)

- Endpoint vocali V3/V4 (trascrizione Push-to-Talk, sintesi vocale, sessioni continue / WebSocket)
- `GET /api/v1/system` (telemetria hardware reale CPU/GPU/VRAM/RAM/Storage)
- `GET/POST/PATCH/DELETE /api/v1/memories` (richiede SQLite)
- `GET /api/v1/tasks`, `POST /api/v1/tasks/:id/cancel`
- `GET /api/v1/agents`, `GET /api/v1/agents/:id/runs`
- `GET/PUT /api/v1/settings` persistente
- CRUD `/api/v1/conversations` e WebSocket `/events`

## Errori e sicurezza

Risposte di errore uniformi: `{ "error": "Messaggio leggibile", "code": "codice_stabile", "request_id": "..." }`. Le richieste JSON nel frontend hanno timeout di 5 secondi e vengono validate a runtime su `/health` con Zod. Nessuna richiesta viene inviata automaticamente al caricamento della pagina.
