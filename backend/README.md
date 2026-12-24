# JARVIS Backend (Fase 1)

Backend Python locale e indipendente per JARVIS, basato su **FastAPI** e su un'architettura `ModelProvider` collegata a **Ollama**.

In questa fase il backend:
- ascolta **esclusivamente** su `127.0.0.1:8000` (solo macchina locale);
- verifica lo stato reale di Ollama, del modello configurato e dell'infrastruttura vocale (V2);
- gestisce conversazioni con streaming reale NDJSON da Ollama (V1) e cancellazione lato server;
- accetta già `conversation_id` e `history` con ruoli `system`, `user`, `assistant` senza ancora salvare nulla su SQLite;
- non esegue comandi di sistema, non modifica file e non scrive prompt o risposte nei log.

## Avvio rapido su Windows 11 (PowerShell)

### 1. Prerequisiti
- Python 3.11 o superiore (`python --version`)
- [Ollama](https://ollama.com/) installato e avviato

Scarica un modello locale (esempio leggero per il primo test, oppure `qwen2.5:14b` ottimo per RTX 4090 24 GB VRAM):

```powershell
ollama pull llama3.1:8b
```

Verifica che Ollama risponda:

```powershell
ollama list
```

### 2. Creazione ambiente virtuale e installazione dipendenze

Apri PowerShell nella cartella principale del repository e poi entra in `backend`:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
```

*(Se PowerShell blocca `Activate.ps1`, esegui una volta: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.)*

### 3. Configurazione locale

```powershell
Copy-Item .env.example .env
```

Controlla `JARVIS_OLLAMA_MODEL` in `backend/.env` e assicurati che corrisponda a un modello presente in `ollama list`.

### 4. Test automatici e controllo codice

```powershell
pytest
ruff check .
```

### 5. Avvio del backend

```powershell
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Documentazione interattiva locale: `http://127.0.0.1:8000/docs`

### 6. Verifica rapida da terminale

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/providers/ollama/health
```

## Collegamento con il frontend

1. In una **seconda** finestra PowerShell, dalla radice del progetto:
   ```powershell
   npm install
   npm run dev
   ```
2. Apri `http://localhost:3000` nel browser.
3. Vai in **Impostazioni**:
   - **Indirizzo backend:** `http://127.0.0.1:8000` (oppure `http://localhost:8000`)
   - **Adapter:** `HTTP (backend reale)`
   - Disattiva **Modalità offline**
   - Premi **Verifica connessione** (vedrai lo stato reale di backend, Ollama e modello)
   - Premi **Salva impostazioni**
4. Vai in **Conversazione** e invia un messaggio reale a JARVIS.

## Endpoint disponibili (`/api/v1`)
- `GET /api/v1/health` — stato reale di backend, Ollama e modello configurato
- `GET /api/v1/providers/ollama/health` — dettaglio specifico del provider Ollama e lista modelli installati
- `POST /api/v1/chat` — risposta JSON completa (`conversation_id`, `message_id`, `role`, `reply`, `provider`, `model`, `duration_ms`, `streamed`)
- `POST /api/v1/chat/stream` — streaming reale NDJSON da Ollama (V1) inoltrato in `text/plain` con header `X-Jarvis-Streamed: true` e cancellazione lato server
- `GET /api/v1/voice/health` — stato reale dell'infrastruttura vocale locale V2 (`disabled`, `unconfigured`, `degraded`, `ready`, `error`)
