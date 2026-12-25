# JARVIS V3 – Assistente vocale locale interrompibile

Documentazione operativa del sottosistema vocale locale di JARVIS (Push-to-Talk interrompibile) integrato nell'app desktop Windows con Tauri 2.

## Architettura

- **Frontend (`src/lib/jarvis/voice-audio.ts`, `src/hooks/use-voice-assistant.ts`):**
  - Acquisizione microfono in memoria tramite Web Audio API (`getUserMedia`, ricampionamento a 16 kHz mono `pcm_s16le`, nessun file su disco).
  - Invio binario diretto a `POST /api/v1/voice/transcribe` (nessun overhead base64).
  - La trascrizione entra nel flusso esistente `HttpAdapter.stream()` → `ChatService.stream_message()` → Ollama `qwen3.5:27b` senza duplicarne la logica.
  - `SentenceStreamSplitter` spezza lo stream testuale in frasi naturali italiane (saltando blocchi di codice e simboli Markdown).
  - `ProgressiveAudioPlayer` riproduce ogni frase restituita in WAV da `POST /api/v1/voice/speak` **appena disponibile**, mentre Qwen continua a generare la risposta.
  - **Interruzione rigorosa basata su epoch:** premendo di nuovo il microfono mentre JARVIS elabora o parla, la coda audio viene svuotata, tutti i nodi Web Audio vengono fermati (`stop(0)`), le richieste STT/LLM/TTS vengono annullate tramite `AbortController`, viene inviato `POST /api/v1/voice/interrupt` al backend e parte immediatamente una nuova registrazione.

- **Backend (`backend/app/voice/providers/`):**
  - `FasterWhisperSttProvider`: **faster-whisper** locale su **CPU `int8`** (modello predefinito `small`), zero VRAM sottratta a `qwen3.5:27b` su RTX 4090.
  - `SileroVadProvider`: **Silero VAD ONNX** su **CPU via `onnxruntime`** (1 thread, senza PyTorch), filtra i clip silenziosi prima di impegnare Whisper.
  - `PiperTtsProvider`: **Piper** locale su CPU. Supporta sia il binario standalone `piper.exe` (in `%LOCALAPPDATA%\JARVIS\voice_models\piper\` o `JARVIS_VOICE_PIPER_BIN`) sia il pacchetto `piper-tts` (`OHF-Voice/piper1-gpl`), con cancellazione immediata del subprocess attivo.
  - `LocalVoiceSessionManager`: gestione turni in memoria con token `asyncio.Event` per invalidare subito i turni obsoleti.
  - **Privacy e sicurezza:** nessuna registrazione audio permanente, nessun contenuto di trascrizioni o risposte nei log, nessun servizio cloud obbligatorio.

## Configurazione iniziale dei modelli (una tantum, poi offline)

L'installer Windows **non include modelli AI o file `.onnx` pesanti**. Dopo aver aperto JARVIS:

1. Vai in **Impostazioni → Voce locale (V3)**.
2. Scarica una volta i modelli desiderati nella cartella persistente `%LOCALAPPDATA%\JARVIS\voice_models\`:
   - `Silero VAD (ONNX)` (~2 MB)
   - `Paola · Italiano (Medium)` (`it_IT-paola-medium`, ~63 MB) e/o `Riccardo · Italiano (Leggera)` (~29 MB)
   - `Whisper small (int8 · consigliato)` (~465 MB) — oppure `tiny`, `base`, `medium`.
3. Attiva lo switch **Attiva assistente vocale locale**.
4. Da questo momento il sistema funziona completamente offline e le impostazioni vengono salvate in `%LOCALAPPDATA%\JARVIS\settings\voice.json` (preservate anche dopo gli aggiornamenti dell'app).

## Compatibilità Windows 11, Python 3.13/3.14 e PyInstaller

- **PyPI wheels:** `faster-whisper`, `ctranslate2`, `onnxruntime`, `numpy` e `piper-tts` dispongono di wheel ufficiali Windows x64 per Python 3.13 e 3.14.
- **Zero PyTorch:** Silero VAD gira tramite `onnxruntime` CPU puro sul file `silero_vad.onnx` (~2 MB).
- **Installer CI:** `.github/workflows/windows-release.yml` installa `./backend[desktop,voice]` per includere i runtime Python nel bundle PyInstaller `--onedir` **senza includere alcun modello**.
- **WebView2:** `src-tauri/tauri.conf.json` consente `media-src 'self' blob: data:` e `worker-src 'self' blob:` nella CSP mantenendo bloccati gli host esterni. Su Windows 11, WebView2 richiede il consenso microfono al primo utilizzo.

## Endpoint API aggiunti

| Metodo | Endpoint | Scopo |
| --- | --- | --- |
| `GET` | `/api/v1/voice/health` | Stato reale STT, TTS e VAD (invariato da V2) |
| `POST` | `/api/v1/voice/transcribe` | Trascrizione in memoria di PCM `s16le` binario |
| `POST` | `/api/v1/voice/speak` | Sintesi vocale in `audio/wav` in memoria |
| `POST` | `/api/v1/voice/interrupt` | Cancellazione immediata del turno vocale attivo |
| `GET/POST` | `/api/v1/voice/config` | Lettura e salvataggio persistente in `settings/voice.json` |
| `GET` | `/api/v1/voice/models` | Catalogo modelli e stato installazione locale |
| `POST` | `/api/v1/voice/models/install` | Download esplicito una tantum in `voice_models/` |

## Verifica manuale consigliata su Windows 11

Poiché questo ambiente di sviluppo non dispone di Windows, microfono, altoparlanti né Ollama locale, verifica su Windows 11 dopo l'installazione del nuovo `.exe`:

1. Consenti l'accesso al microfono in WebView2 / Impostazioni privacy di Windows.
2. Scarica `silero_vad`, `it_IT-paola-medium` e `Whisper small` da **Impostazioni → Voce locale (V3)** e attiva la voce.
3. Apri **Conversazione**, premi il pulsante microfono, parla in italiano, premi di nuovo per inviare e verifica la riproduzione progressiva.
4. Mentre JARVIS sta parlando, premi di nuovo il microfono e verifica che la voce precedente si interrompa all'istante senza mai ripartire.
