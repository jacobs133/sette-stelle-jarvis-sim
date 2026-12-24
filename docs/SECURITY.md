# Sicurezza e privacy

## Principi applicati nel frontend
- Nessun Lovable Cloud, Supabase, Firebase, database ospitato, API AI esterna o sincronizzazione obbligatoria.
- Nessuna chiamata automatica a servizi esterni o al backend al caricamento della pagina. Nessun font remoto.
- Il rendering Markdown non abilita HTML raw.
- Modalità offline attiva per impostazione predefinita (blocca tutte le richieste HTTP, incluso il backend locale).
- Nessuna credenziale nel frontend o negli URL del backend. `.env.example` contiene solo `VITE_JARVIS_API_URL`.
- Le risposte di `/api/v1/health` sono validate a runtime con Zod prima di aggiornare lo stato in UI.
- Eliminazione memorie e annullamento attività demo richiedono conferma esplicita.

## Protezioni implementate nel backend (Fase 1)
- **Solo loopback:** `backend/app/config.py` rifiuta l'avvio se `JARVIS_HOST` non è `127.0.0.1`, `localhost` o `::1`.
- **Nessun URL Ollama dal client:** l'indirizzo di Ollama (`JARVIS_OLLAMA_URL`) è letto esclusivamente dalla configurazione server e validato (solo `http`/`https`, senza credenziali, query o frammenti). I redirect HTTP automatici sono disabilitati.
- **CORS ristretto:** ammesse solo origini esplicite configurate in `JARVIS_CORS_ORIGINS` (mai `*`, credenziali disabilitate, metodi limitati a `GET`, `POST`, `OPTIONS`).
- **Logging privo di contenuti personali:** i log JSON strutturati registrano solo metadati tecnici (`request_id`, stato, durata, provider, modello, ID conversazione/messaggio, codice errore) — **mai** testo dei prompt, risposte o cronologia.
- **Validazione rigorosa degli input:** schemi Pydantic con `extra="forbid"`, ruoli ammessi (`system`, `user`, `assistant`), regex su `conversation_id` e `model`, limiti su lunghezza messaggio, numero di messaggi e dimensione totale del contesto. Override modello per singola richiesta disabilitato di default.
- **Nessuna esecuzione di comandi o accesso a file:** il backend non utilizza shell, sottoprocessi, accesso al filesystem né tool calling in questa fase.
- **Header sicuri:** `X-Content-Type-Options: nosniff` e `Cache-Control: no-store` su tutte le risposte `/api/`.

## Protezioni dell'infrastruttura vocale (V2)
- **Disabilitata di default:** `JARVIS_VOICE_ENABLED=false`, nessun microfono aperto, nessun WebSocket, nessun eseguibile o libreria vocale installati/avviati.
- **Audio progettato solo in memoria:** `AudioBuffer` trasporta esclusivamente `bytes` in RAM; nessun percorso filesystem né scrittura automatica di audio su disco.
- **Logging privo di dati personali/audio:** nei log JSON strutturati è ammesso solo il metadato tecnico `voice_component` (`stt`, `tts`, `vad`, `session_manager`), mai campioni audio, trascrizioni o testo da sintetizzare.
- **Configurazione validata e CPU-first:** `JARVIS_VOICE_*` valida nomi provider, codice lingua, frequenza di campionamento, canali e limiti di durata (`max_audio_seconds <= max_session_seconds`). Predefinito `cpu` per non alterare la gestione GPU/VRAM di Ollama.
- **Nessuna esecuzione di comandi di sistema:** nessun subprocesso o accesso arbitrario al filesystem è introdotto in V2. Per il futuro TTS standalone (V3) sarà obbligatorio usare percorsi espliciti configurati server-side e passaggio testo via `stdin` (mai shell).

## Da aggiungere prima dell'accesso remoto (Android / iOS / rete locale)
- Autenticazione / pairing sicuro con token e revoca dispositivi.
- Trasporto cifrato (HTTPS / TLS).
- Persistenza SQLite con backup locali cifrati.
- Verifica server-side dei permessi e conferme obbligatorie prima di qualsiasi azione su file, processi o Internet.
