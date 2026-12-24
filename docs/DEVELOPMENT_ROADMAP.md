# Roadmap evolutiva
1. Base frontend: completata, con simulazioni esplicite, test e documentazione.
2. Backend Python indipendente (Fase 1): completato (`127.0.0.1:8000`, CORS ristretto, `ChatService`, `ModelProvider`, `OllamaProvider`, porta `MemoryManager` no-op).
3. Persistenza (futura): SQLite per conversazioni, memoria, attività e configurazione; backup locali cifrati, conservazione e migrazioni versionate.
4. AI locale e streaming (V1): completato streaming reale NDJSON da Ollama su `POST /api/v1/chat/stream` con cancellazione reale e filtro `thinking` (resta aperta eventuale evoluzione a SSE).
5. Voce:
   - **V2 (completata):** infrastruttura astratta `backend/app/voice/` (`SpeechToTextProvider`, `TextToSpeechProvider`, `VoiceActivityDetector`, `VoiceSessionManager`), provider placeholder disabilitati, `VoiceRegistry`, `VoiceService`, configurazione `JARVIS_VOICE_*` e `GET /api/v1/voice/health`.
   - **V3 (futura):** Push-to-Talk, STT reale (`faster-whisper` su CPU), collegamento a `ChatService.stream_message()`, TTS reale (`Piper` standalone su CPU).
   - **V4 (futura):** conversazione continua, VAD reale (`Silero VAD ONNX` senza PyTorch), WebSocket, interruzione vocale (barge-in).
6. Agenti: orchestrazione, permessi minimi, log locali e verifiche; esecuzioni autonome solo dopo test di sicurezza.
7. Desktop: implementare PlatformPort con Tauri 2, sandbox dei file e gestione processi autorizzati.
8. Client remoti Android/iOS: pairing sicuro e connessioni cifrate alla workstation. Non implementati in questa fase.
