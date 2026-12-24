# Specifica API proposta — v1
Questi contratti sono proposte frontend, non un backend disponibile. Base: `VITE_JARVIS_API_URL`, predefinito `http://localhost:8000`; prefisso `/api/v1`. JSON UTF-8. Nessuna credenziale nell'URL. Non aprire l'API della workstation a Internet.

| Metodo | Percorso | Risposta/uso |
| --- | --- | --- |
| GET | /health | `{connected:boolean,message:string}` |
| GET | /system | `SystemStatus`: backend, model, cpu, gpu, ram, vram, storage; valori sconosciuti null |
| GET | /tasks | Array Task: id, title, agent, status, priority, detail |
| GET | /agents | Array Agent: name, description, permissions; estendere con stati operativi nel backend |
| GET | /memories | Array Memory: id, title, content, category, source, created, modified |
| GET | /settings | Partial Settings |
| PUT | /settings | Settings JSON; risposta JSON di conferma |
| POST | /chat/stream | `{message:string}`; body testo UTF-8 incrementale, Content-Type text/plain |

## Streaming
HttpAdapter decodifica chunk UTF-8 senza perdere caratteri multibyte. Il protocollo corrente è testo puro incrementale, non SSE. AbortSignal interrompe il client e libera il reader; il backend futuro deve interrompere anche l'inferenza. WebSocket è previsto per telemetria/eventi futuri, non implementato.

## Errori e sicurezza
HTTP non 2xx produce errore visibile. Richieste JSON hanno timeout 5 secondi. Streaming cancellabile dall'utente e su uscita dalla pagina. Il test connessione è solo GET /health. Modalità offline impedisce le richieste dell'interfaccia. Nessuna richiesta avviene al caricamento; test e invio HTTP richiedono una scelta esplicita. L'autorizzazione Internet è distinta dalla connessione locale e non abilita ricerche.

## Limiti effettivi
CRUD memoria, annullamenti attività e salvataggi delle impostazioni sono esclusivamente di sessione: i metodi remoti non sono cablati a questi controlli. Dashboard, agenti e liste restano demo anche selezionando HTTP, chiaramente etichettati. Solo test health e conversazione HTTP usano un backend reale se presente. Integrare CRUD/versionamento, ID conversazioni, storici e validazione delle risposte prima di abilitare modalità completa reale. TypeScript definisce contratti ma non valida runtime i dati ricevuti.

## Contratti futuri da sviluppare insieme al backend
POST/PATCH/DELETE /memories; POST /tasks/:id/cancel; CRUD /conversations; GET /agents/:id/runs; WebSocket /events. Autenticazione/pairing, grant dei permessi e conferme devono essere verificati dal backend, non affidati solo all'interfaccia.
