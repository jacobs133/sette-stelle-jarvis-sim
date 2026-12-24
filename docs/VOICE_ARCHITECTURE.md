# Architettura Vocale di JARVIS (Fase V2)

Questo documento definisce le fondamenta architetturali locali dell'infrastruttura vocale (`backend/app/voice/`), la separazione tra ciò che è implementato in **V2** e ciò che resta per **V3/V4**, e l'analisi di compatibilità per Windows 11 / Python 3.14.4.

## Stato per fase

| Fase | Ambito | Stato |
| --- | --- | --- |
| **V1** | Streaming reale NDJSON da Ollama (`OllamaProvider.stream()`, `ChatService.stream_message()`, `POST /api/v1/chat/stream`) | Implementata |
| **V2** | Contratti astratti, provider disabilitati espliciti, `VoiceRegistry`, `VoiceService`, configurazione `JARVIS_VOICE_*`, `GET /api/v1/voice/health`, test e documentazione | **Implementata** |
| **V3** | Push-to-Talk, STT reale (`faster-whisper`), collegamento a `ChatService.stream_message()`, TTS reale (`Piper`) | Solo predisposta |
| **V4** | Conversazione continua, VAD reale (`Silero VAD ONNX`), WebSocket, interruzione vocale (barge-in) | Solo predisposta |

## Componenti implementati in `backend/app/voice/`

- `base.py`:
  - Formati audio **solo in memoria** (`AudioFormat`, `AudioBuffer` su `bytes`, nessun percorso filesystem).
  - Interfacce astratte: `VoiceComponent`, `SpeechToTextProvider`, `TextToSpeechProvider` (con `synthesize` e `synthesize_stream`), `VoiceActivityDetector` (con `detect` e `reset`), `VoiceSessionManager`.
- `disabled.py`:
  - Placeholder espliciti (`DisabledSpeechToTextProvider`, `DisabledTextToSpeechProvider`, `DisabledVoiceActivityDetector`, `DisabledVoiceSessionManager`).
  - Dichiarano sempre `available=False`, `initialized=False`, `configured=False` e sollevano `FeatureNotImplementedError` (`HTTP 501`) se invocati.
- `registry.py`:
  - `VoiceRegistry` basato su istanza (**nessun singleton globale**).
  - `build_default_voice_registry()` restituisce un nuovo registry con soli provider `"disabled"`.
  - L'assenza di un provider richiesto lancia `VoiceProviderNotFoundError` (`voice_<kind>_provider_missing`).
- `schemas.py`:
  - Modelli Pydantic `VoiceComponentHealthResponse` e `VoiceHealthResponse` (`extra="forbid"`).
- `service.py`:
  - `VoiceService` iniettato via `create_app(..., voice_registry=..., voice_service=...)`.
  - Se `JARVIS_VOICE_ENABLED=false`, mantiene tutti i componenti disabilitati senza errori.
  - Se un provider configurato manca o fallisce in inizializzazione, non blocca l'avvio del backend e riporta lo stato reale in `GET /api/v1/voice/health`.
  - `aclose()` viene invocato automaticamente nel `lifespan` di FastAPI allo spegnimento, isolando eventuali eccezioni per chiudere sempre tutti i componenti.

## Isolamento rispetto al resto del backend

- `ChatService`, `MemoryManager` e lo streaming V1 **non** sono stati modificati.
- Le future integrazioni V3/V4 consumeranno `ChatService.stream_message()` (`ChatStream`) senza riscrivere il core conversazionale.

## Strategia CPU vs GPU (RTX 4090 24 GB)

Poiché `qwen3.5:27b` occupa già una porzione rilevante dei 24 GB di VRAM sulla RTX 4090, la configurazione predefinita di `JARVIS_VOICE_DEVICE` è **`cpu`**. STT, VAD e TTS sono progettati per partire su CPU (sfruttando Intel i9-14900KS e 128 GB DDR5), lasciando la GPU dedicata al modello LLM fino a misurazioni dedicate.

## Compatibilità Windows 11 + Python 3.14.4

> **Nota di onestà tecnica:** tutte le verifiche seguenti sono **documentali** (PyPI / GitHub / fonti pubbliche). **Nessuna** delle tre librerie è stata ancora installata o testata su Windows 11 + Python 3.14.4.

### 1. `faster-whisper` + `CTranslate2` (STT)
- **Compatibilità:** teorica / parzialmente documentata su PyPI; **NON testata localmente**.
- **Wheel Windows CPython 3.14:** `ctranslate2` pubblica wheel `cp314` / `win_amd64` (inclusi fix di `pybind11` >= 2.13.6 per sicurezza allocatore CPython 3.14). Dipendenze chiave di `faster-whisper`: `ctranslate2`, `av` (PyAV con FFmpeg integrato), `onnxruntime`, `huggingface-hub`, `tokenizers`.
- **Dipendenze native / DLL:** Microsoft Visual C++ Redistributable (`vc_redist.x64.exe`); per uso **GPU** servono anche runtime CUDA 12 / cuBLAS / cuDNN 9 nel `PATH` (evitabili partendo su CPU).
- **Licenze:** `faster-whisper` (**MIT**), `CTranslate2` (**MIT**).
- **Problemi conosciuti:**
  - possibili crash di allocatore con versioni vecchie di `ctranslate2` / `pybind11` su 3.14;
  - blocchi Windows Defender / Smart App Control su DLL native (`WinError 4551`);
  - segnalazioni preliminari di incompatibilità minori (es. `SpeechTimestampsMap` in combinazioni specifiche con 3.14);
  - se mancasse una wheel `cp314` per una dipendenza come `av`, `pip` tenterebbe una compilazione C/C++ destinata a fallire senza toolchain MSVC.
- **Integrazione consigliata (V3):** wrapper dietro `SpeechToTextProvider` in modalità CPU (`int8`), scaricando il modello solo esplicitamente e operando su `AudioBuffer` in memoria.

### 2. Silero VAD tramite `onnxruntime` (senza PyTorch)
- **Compatibilità:** alta a livello teorico/documentale; **NON testata localmente**.
- **Wheel Windows CPython 3.14:** `onnxruntime` pubblica wheel ufficiali `cp314-win_amd64` su PyPI (es. >= `1.29.0`, incluse release successive come `1.32.0`). Non richiede PyTorch né `torchaudio`.
- **Dipendenze native / DLL:** MSVC Redistributable x64 (runtime C++ interno di `onnxruntime`).
- **Licenze:** Silero VAD e modello `silero_vad.onnx` (**MIT**), ONNX Runtime (**MIT**).
- **Problemi conosciuti:** nessun blocco architetturale grave noto su CPU; verificare in V4 che `silero_vad.onnx` sia gestito con versione fissa (v5/compatibilità `sample_rate` 8000/16000 Hz e lunghezza frame).
- **Integrazione consigliata (V4):** wrapper leggero dietro `VoiceActivityDetector` usando direttamente `onnxruntime` + `numpy` sul file `silero_vad.onnx`, con buffer circolari in memoria.

### 3. Piper TTS come eseguibile standalone
- **Compatibilità:** indipendente dalla versione Python (nessuna wheel `cp314` necessaria); **NON testata localmente**.
- **Stato dei repository:**
  - `rhasspy/piper` (archiviato, **MIT**): distribuisce i pacchetti standalone Windows (`piper_windows_amd64.zip` con `piper.exe`, `espeak-ng.dll`, `espeak-ng-data`).
  - `OHF-Voice/piper1-gpl` (attivo, **GPL-3.0-or-later**): integra `espeak-ng` (GPL) e privilegia distribuzione Python (`piper-tts`) o build da sorgente `libpiper` rispetto agli zip standalone Windows precompilati.
- **Dipendenze native / DLL:** `espeak-ng.dll` e cartella `espeak-ng-data`, più runtime ONNX/MSVC integrati nella build Windows scelta.
- **Licenze:** attenzione alla distinzione **MIT** (vecchio `rhasspy/piper`) vs **GPL-3.0-or-later** (`OHF-Voice/piper1-gpl` + `espeak-ng`). Per uso personale e locale non ci sono ostacoli, ma va mantenuto separato come processo locale se in futuro si volessero vincoli di licenza diversi; verificare sempre anche la licenza del singolo file voce `.onnx` italiano.
- **Problemi conosciuti:** assenza di aggiornamenti su `rhasspy/piper` e potenziale necessità di compilazione o verifica dei pacchetti per `OHF-Voice/piper1-gpl` standalone su Windows.
- **Integrazione consigliata (V3):** wrapper dietro `TextToSpeechProvider` che invoca il binario locale esplicitamente configurato in modalità CPU, passando testo via `stdin` (mai in riga di comando/shell) e leggendo audio PCM direttamente da `stdout` in memoria (nessun file WAV temporaneo su disco).

## Sicurezza e privacy
- Audio previsto **solo in memoria** (`AudioBuffer`).
- Nessuna registrazione audio su disco, nessuna trascrizione o testo vocale nei log.
- Nessun servizio cloud obbligatorio.
- Backend vincolato esclusivamente a `127.0.0.1` / loopback.
