# Guida di sviluppo

## Requisiti
- **Frontend:** Node.js 22+ e `npm`.
- **Backend (Fase 1):** Python 3.11+ e [Ollama](https://ollama.com/) installato in locale.

Nessun account cloud, chiave AI esterna o servizio a pagamento è necessario.

## 1. Avvio del frontend

```sh
npm install
npm run dev
```

Aprire `http://localhost:3000`.

Build e avvio locale di produzione (output Node standalone `.output/server/index.mjs`):

```sh
npm run build
npm run start
```

Test e lint frontend:

```sh
npm test
npm run lint
```

## 2. Avvio del backend Python (`backend/`)

Su Windows 11 (PowerShell), dalla cartella `backend/`:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -e ".[dev]"
Copy-Item .env.example .env
pytest
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Le istruzioni complete (inclusa verifica modelli Ollama e test da terminale) sono in `backend/README.md`.

## 3. Collegamento tra frontend e backend

1. Assicurati che Ollama sia avviato e che il modello indicato in `JARVIS_OLLAMA_MODEL` sia presente (`ollama list`).
2. Avvia il backend su `http://127.0.0.1:8000`.
3. Avvia il frontend su `http://localhost:3000`.
4. In **Impostazioni**: disattiva **Modalità offline**, scegli **Adapter: HTTP (backend reale)**, verifica che l'indirizzo sia `http://127.0.0.1:8000` (o `http://localhost:8000`), premi **Verifica connessione** e poi **Salva impostazioni**.
5. In **Conversazione**: invia un messaggio per ottenere una risposta reale dal modello locale.

Nota: `VITE_JARVIS_API_URL` in `.env` è opzionale; se lasciato vuoto viene usato `http://localhost:8000`.

## Organizzazione del codice
- `src/components/jarvis/`: presentazione React.
- `src/lib/jarvis/`: contratti, adapter HTTP/demo e stato di sessione.
- `src/routes/`: una route per sezione.
- `backend/app/`: API FastAPI, configurazione, logging strutturato, `ChatService` e `ModelProvider` (`OllamaProvider`).
- `backend/tests/`: test automatici `pytest`.

Non introdurre chiamate dirette ai modelli AI nei componenti React e non salvare segreti nei file o nei log.
