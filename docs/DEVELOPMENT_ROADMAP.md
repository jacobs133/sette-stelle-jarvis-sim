# Roadmap evolutiva
1. Base frontend: completata, con simulazioni esplicite, test e documentazione.
2. Backend Python indipendente: implementare i contratti API, CORS circoscritto, autenticazione workstation e autorizzazioni; verificare ogni endpoint con test d'integrazione.
3. Persistenza: SQLite per conversazioni, memoria, attività e configurazione; backup locali cifrati, conservazione e migrazioni versionate.
4. AI locale: integrare Ollama/llama.cpp, streaming e annullamento effettivo lato server. Nessun servizio AI esterno necessario.
5. Voce: Whisper.cpp, sintesi locale, consenso microfono e stato ascolto reale.
6. Agenti: orchestrazione, permessi minimi, log locali e verifiche; esecuzioni autonome solo dopo test di sicurezza.
7. Desktop: implementare PlatformPort con Tauri 2, sandbox dei file e gestione processi autorizzati.
8. Client remoti Android/iOS: pairing sicuro e connessioni cifrate alla workstation. Non implementati in questa fase.
