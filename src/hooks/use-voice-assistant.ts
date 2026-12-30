import { useCallback, useEffect, useRef, useState } from "react";
import { HttpAdapter } from "@/lib/jarvis/api";
import type {
  ChatHistoryMessage,
  ChatStreamMeta,
  CoreState,
  Settings,
} from "@/lib/jarvis/contracts";
import {
  advanceVoiceSessionTurn,
  calibrateWakeWordNoise,
  detectWakeWordChunk,
  fetchVoiceHealth,
  fetchWakeWordStatus,
  sendVoiceInterrupt,
  synthesizeVoiceWav,
  transcribeVoicePcm,
  verifyWakeWordModel,
  type VoiceHealthDto,
  type WakeWordStatusDto,
} from "@/lib/jarvis/voice-api";
import {
  ProgressiveAudioPlayer,
  SentenceStreamSplitter,
  VoiceRecorder,
  WakeWordListener,
} from "@/lib/jarvis/voice-audio";

export type VoiceUiState =
  "idle" | "listening" | "processing" | "speaking" | "interrupted" | "error";

export interface VoiceTurnCallbacks {
  getConversationContext: () => {
    conversationId: string;
    history: ChatHistoryMessage[];
  } | null;
  onUserTranscript: (conversationId: string, text: string) => void;
  onAssistantStart: (conversationId: string, messageId: string) => void;
  onAssistantUpdate: (conversationId: string, messageId: string, content: string) => void;
  onAssistantMeta?: (conversationId: string, messageId: string, meta: ChatStreamMeta) => void;
  onCoreState: (core: CoreState) => void;
}

export const VOICE_STATE_LABELS: Record<VoiceUiState, string> = {
  idle: "Inattivo",
  listening: "In ascolto",
  processing: "Elaborazione della richiesta",
  speaking: "JARVIS sta parlando",
  interrupted: "Interrotto",
  error: "Errore microfono o audio",
};

export function useVoiceAssistant(
  settings: Settings,
  callbacks: VoiceTurnCallbacks,
  runtimeReady = true,
) {
  const [voiceState, setVoiceState] = useState<VoiceUiState>("idle");
  const [micLevel, setMicLevel] = useState(0);
  const [voiceError, setVoiceError] = useState("");
  const [voiceHealth, setVoiceHealth] = useState<VoiceHealthDto | null>(null);
  const [wakeWordStatus, setWakeWordStatus] = useState<WakeWordStatusDto | null>(null);
  const [wakeListeningActive, setWakeListeningActive] = useState(false);
  const [followUpActive, setFollowUpActive] = useState(false);
  const [killSwitchPaused, setKillSwitchPaused] = useState(false);
  const [wakeDiagnostics, setWakeDiagnostics] = useState<{
    deviceLabel: string;
    sourceSampleRate: number | null;
    chunksSent: number;
    lastScore: number;
    peakScore: number;
    lastAudioRms: number;
    lastSnrDb: number;
    lastError: string;
    lastDetectedAt: string | null;
  }>({
    deviceLabel: "",
    sourceSampleRate: null,
    chunksSent: 0,
    lastScore: 0,
    peakScore: 0,
    lastAudioRms: 0,
    lastSnrDb: -60,
    lastError: "",
    lastDetectedAt: null,
  });

  const callbacksRef = useRef(callbacks);
  callbacksRef.current = callbacks;

  const settingsRef = useRef(settings);
  settingsRef.current = settings;

  const voiceStateRef = useRef<VoiceUiState>("idle");
  const setStatus = useCallback((next: VoiceUiState) => {
    voiceStateRef.current = next;
    setVoiceState(next);
  }, []);

  const epochRef = useRef(0);
  const activeTurnIdRef = useRef<string | null>(null);
  const sttAbortRef = useRef<AbortController | null>(null);
  const llmAbortRef = useRef<AbortController | null>(null);
  const ttsAbortRef = useRef<AbortController | null>(null);
  const recorderRef = useRef<VoiceRecorder | null>(null);
  const wakeListenerRef = useRef<WakeWordListener | null>(null);
  const wakeDetectInFlightRef = useRef(false);
  const wakeAbortRef = useRef<AbortController | null>(null);
  const wakePreRollRef = useRef<ArrayBuffer | null>(null);
  const playerRef = useRef<ProgressiveAudioPlayer | null>(null);
  const ttsQueueRef = useRef<string[]>([]);
  const ttsDrainingRef = useRef(false);
  const llmDoneRef = useRef(true);
  const autoReopenAfterTurnRef = useRef(false);
  const onTurnCompletedRef = useRef<() => void>(() => {});

  const stopWakeWordListener = useCallback(async () => {
    wakeAbortRef.current?.abort();
    wakeAbortRef.current = null;
    wakeDetectInFlightRef.current = false;
    wakePreRollRef.current = null;
    if (wakeListenerRef.current?.isListening) {
      await wakeListenerRef.current.stop();
    }
    setWakeListeningActive(false);
    if (voiceStateRef.current === "idle") {
      setMicLevel(0);
    }
  }, []);

  if (!recorderRef.current && typeof window !== "undefined") {
    recorderRef.current = new VoiceRecorder();
  }
  if (!wakeListenerRef.current && typeof window !== "undefined") {
    wakeListenerRef.current = new WakeWordListener();
  }
  if (!playerRef.current && typeof window !== "undefined") {
    playerRef.current = new ProgressiveAudioPlayer((playing) => {
      if (playing) {
        if (voiceStateRef.current === "processing" || voiceStateRef.current === "speaking") {
          setStatus("speaking");
          callbacksRef.current.onCoreState("conversazione");
        }
      } else if (
        llmDoneRef.current &&
        ttsQueueRef.current.length === 0 &&
        !ttsDrainingRef.current &&
        voiceStateRef.current === "speaking"
      ) {
        setStatus("idle");
        callbacksRef.current.onCoreState("inattivo");
        onTurnCompletedRef.current();
      }
    });
  }

  useEffect(() => {
    playerRef.current?.setVolume(settings.ttsVolume);
  }, [settings.ttsVolume]);

  const refreshWakeWordStatus = useCallback(async () => {
    const current = settingsRef.current;
    if (current.adapter !== "http" || current.offline) {
      setWakeWordStatus(null);
      return null;
    }
    try {
      const status = await fetchWakeWordStatus(current.endpoint);
      setWakeWordStatus(status);
      setWakeDiagnostics((prev) => ({
        ...prev,
        lastScore: status.last_score ?? prev.lastScore,
        peakScore: Math.max(prev.peakScore, status.peak_score ?? 0),
        lastDetectedAt: status.last_detection_at ?? prev.lastDetectedAt,
      }));
      return status;
    } catch {
      setWakeWordStatus(null);
      return null;
    }
  }, []);

  const verifyWakeWord = useCallback(async () => {
    const current = settingsRef.current;
    if (current.adapter !== "http" || current.offline) {
      setWakeWordStatus(null);
      return null;
    }
    try {
      const status = await verifyWakeWordModel(current.endpoint);
      setWakeWordStatus(status);
      setWakeDiagnostics((prev) => ({
        ...prev,
        lastError: status.verified ? "" : status.reason || "Modello non caricabile.",
      }));
      return status;
    } catch (error) {
      const msg = error instanceof Error ? error.message : "Verifica modello fallita.";
      setWakeDiagnostics((prev) => ({ ...prev, lastError: msg }));
      throw error;
    }
  }, []);

  const calibrateWakeWord = useCallback(
    async (options?: { reset?: boolean }) => {
      const current = settingsRef.current;
      if (current.adapter !== "http" || current.offline) {
        throw new Error("Collega il backend locale per calibrare la Wake Word.");
      }
      if (options?.reset) {
        const res = await calibrateWakeWordNoise(current.endpoint, undefined, { reset: true });
        if (res.wake_word) setWakeWordStatus(res.wake_word);
        else await refreshWakeWordStatus();
        return res;
      }
      // Ferma temporaneamente il listener continuo per non contendere il microfono.
      const wasListening = Boolean(wakeListenerRef.current?.isListening);
      await stopWakeWordListener();
      const recorder = new VoiceRecorder();
      try {
        await recorder.start(
          (lvl) => setMicLevel(lvl),
          undefined,
          2,
          current.microphoneDeviceId || undefined,
        );
        await new Promise((resolve) => setTimeout(resolve, 1200));
        const sample = await recorder.stop();
        const res = await calibrateWakeWordNoise(current.endpoint, sample.pcm);
        if (res.wake_word) setWakeWordStatus(res.wake_word);
        else await refreshWakeWordStatus();
        return res;
      } finally {
        await recorder.cancel().catch(() => {});
        setMicLevel(0);
        if (wasListening) {
          // L'effetto react riavvia il listener quando lo stato torna idle e available=true.
          void refreshWakeWordStatus();
        }
      }
    },
    [refreshWakeWordStatus, stopWakeWordListener],
  );

  const refreshVoiceHealth = useCallback(async () => {
    const current = settingsRef.current;
    if (current.adapter !== "http" || current.offline) {
      setVoiceHealth(null);
      setWakeWordStatus(null);
      return null;
    }
    try {
      const [health] = await Promise.all([
        fetchVoiceHealth(current.endpoint),
        refreshWakeWordStatus(),
      ]);
      setVoiceHealth(health);
      return health;
    } catch {
      setVoiceHealth(null);
      return null;
    }
  }, [refreshWakeWordStatus]);

  useEffect(() => {
    if (!runtimeReady) return;
    void refreshVoiceHealth();
  }, [
    runtimeReady,
    settings.adapter,
    settings.offline,
    settings.endpoint,
    settings.voiceMode,
    settings.voiceEnabled,
    settings.wakeWordEnabled,
    refreshVoiceHealth,
  ]);

  /** Annulla immediatamente qualsiasi registrazione, STT, LLM, TTS e coda audio. */
  const cancelActiveOperations = useCallback(
    async (notifyBackend: boolean, markInterrupted: boolean) => {
      const previousTurnId = activeTurnIdRef.current;
      epochRef.current += 1;
      activeTurnIdRef.current = null;
      autoReopenAfterTurnRef.current = false;
      ttsQueueRef.current = [];
      ttsDrainingRef.current = false;
      llmDoneRef.current = true;
      setFollowUpActive(false);

      sttAbortRef.current?.abort();
      sttAbortRef.current = null;
      llmAbortRef.current?.abort();
      llmAbortRef.current = null;
      ttsAbortRef.current?.abort();
      ttsAbortRef.current = null;

      await stopWakeWordListener();
      playerRef.current?.stopAll();
      if (recorderRef.current?.isRecording) {
        await recorderRef.current.cancel();
      }
      setMicLevel(0);

      if (notifyBackend) {
        const current = settingsRef.current;
        if (current.adapter === "http" && !current.offline) {
          void sendVoiceInterrupt(current.endpoint, previousTurnId ?? undefined);
        }
      }

      if (markInterrupted) {
        setStatus("interrupted");
        callbacksRef.current.onCoreState("inattivo");
      }
    },
    [setStatus, stopWakeWordListener],
  );

  const drainTtsQueue = useCallback(
    async (turnId: string, myEpoch: number, playerEpoch: number) => {
      if (ttsDrainingRef.current) return;
      ttsDrainingRef.current = true;

      try {
        while (myEpoch === epochRef.current && ttsQueueRef.current.length > 0) {
          const sentence = ttsQueueRef.current.shift();
          if (!sentence) continue;

          const current = settingsRef.current;
          const ttsAbort = new AbortController();
          ttsAbortRef.current = ttsAbort;

          try {
            playerRef.current?.setVolume(current.ttsVolume);
            const wav = await synthesizeVoiceWav(current.endpoint, {
              text: sentence,
              turnId,
              voice: current.ttsVoice || undefined,
              language: current.voiceLanguage || "it",
              speed: current.ttsSpeed,
              signal: ttsAbort.signal,
            });
            if (myEpoch !== epochRef.current || ttsAbort.signal.aborted) break;

            const player = playerRef.current;
            if (!player) break;
            player.setVolume(current.ttsVolume);
            setStatus("speaking");
            callbacksRef.current.onCoreState("conversazione");
            await player.enqueueWav(wav, playerEpoch);
          } catch (error) {
            if (myEpoch !== epochRef.current || ttsAbort.signal.aborted) break;
            const message =
              error instanceof Error ? error.message : "Sintesi vocale locale non disponibile.";
            setVoiceError(message);
            break;
          } finally {
            if (ttsAbortRef.current === ttsAbort) {
              ttsAbortRef.current = null;
            }
          }
        }
      } finally {
        ttsDrainingRef.current = false;
        if (
          myEpoch === epochRef.current &&
          llmDoneRef.current &&
          ttsQueueRef.current.length === 0 &&
          !playerRef.current?.isPlaying &&
          voiceStateRef.current !== "error" &&
          voiceStateRef.current !== "interrupted" &&
          voiceStateRef.current !== "listening"
        ) {
          setStatus("idle");
          callbacksRef.current.onCoreState("inattivo");
          onTurnCompletedRef.current();
        }
      }
    },
    [setStatus],
  );

  const finalizeListeningAndRespond = useCallback(
    async (myEpoch: number, turnId: string) => {
      const recorder = recorderRef.current;
      const player = playerRef.current;
      if (!recorder || !player) return;

      setStatus("processing");
      setMicLevel(0);
      callbacksRef.current.onCoreState("elaborazione");

      let recorded;
      try {
        recorded = await recorder.stop();
      } catch (error) {
        if (myEpoch !== epochRef.current) return;
        const msg =
          error instanceof Error ? error.message : "Errore durante la chiusura del microfono.";
        setVoiceError(msg);
        setStatus("error");
        callbacksRef.current.onCoreState("errore");
        return;
      }

      if (myEpoch !== epochRef.current) return;
      if (recorded.pcm.byteLength < 3200) {
        setVoiceError(
          "Registrazione troppo breve. Riprova tenendo premuto o parlando più a lungo.",
        );
        setStatus("error");
        callbacksRef.current.onCoreState("inattivo");
        return;
      }
      if (recorded.peakLevel < 0.002) {
        setVoiceError(
          "Il microfono sta inviando solo silenzio. Controlla il dispositivo di input, il tasto mute e i permessi microfono su Windows.",
        );
        setStatus("error");
        callbacksRef.current.onCoreState("inattivo");
        return;
      }

      const current = settingsRef.current;
      const sttAbort = new AbortController();
      sttAbortRef.current = sttAbort;

      let transcript = "";
      try {
        const result = await transcribeVoicePcm(current.endpoint, recorded.pcm, {
          sampleRate: recorded.sampleRate,
          channels: 1,
          language: current.voiceLanguage || "it",
          turnId,
          signal: sttAbort.signal,
        });
        if (myEpoch !== epochRef.current || sttAbort.signal.aborted) return;

        if (!result.speech_detected || !result.text.trim()) {
          setVoiceError("Nessun parlato rilevato nella registrazione.");
          setStatus("idle");
          callbacksRef.current.onCoreState("inattivo");
          return;
        }
        transcript = result.text.trim();
      } catch (error) {
        if (myEpoch !== epochRef.current || sttAbort.signal.aborted) return;
        const msg =
          error instanceof Error ? error.message : "Errore durante la trascrizione locale.";
        setVoiceError(msg);
        setStatus("error");
        callbacksRef.current.onCoreState("errore");
        return;
      } finally {
        if (sttAbortRef.current === sttAbort) {
          sttAbortRef.current = null;
        }
      }

      const ctx = callbacksRef.current.getConversationContext();
      if (!ctx || myEpoch !== epochRef.current) return;

      callbacksRef.current.onUserTranscript(ctx.conversationId, transcript);
      const replyId = crypto.randomUUID();
      callbacksRef.current.onAssistantStart(ctx.conversationId, replyId);

      const llmAbort = new AbortController();
      llmAbortRef.current = llmAbort;
      llmDoneRef.current = false;
      const splitter = new SentenceStreamSplitter();
      const playerEpoch = player.currentEpoch;
      let fullReply = "";

      try {
        const adapter = new HttpAdapter(current.endpoint);
        for await (const chunk of adapter.stream(transcript, llmAbort.signal, {
          conversationId: ctx.conversationId,
          history: ctx.history,
          inputMode: "voice",
          temperature: current.temperature,
          numCtx: current.context,
          onMeta: (meta) => {
            if (myEpoch === epochRef.current) {
              callbacksRef.current.onAssistantMeta?.(ctx.conversationId, replyId, meta);
            }
          },
        })) {
          if (myEpoch !== epochRef.current || llmAbort.signal.aborted) return;
          fullReply += chunk;
          callbacksRef.current.onAssistantUpdate(ctx.conversationId, replyId, fullReply);

          const sentences = splitter.push(chunk);
          if (sentences.length > 0) {
            ttsQueueRef.current.push(...sentences);
            void drainTtsQueue(turnId, myEpoch, playerEpoch);
          }
        }

        if (myEpoch !== epochRef.current || llmAbort.signal.aborted) return;
        const tail = splitter.flush();
        if (tail.length > 0) {
          ttsQueueRef.current.push(...tail);
          void drainTtsQueue(turnId, myEpoch, playerEpoch);
        }
        llmDoneRef.current = true;

        if (
          ttsQueueRef.current.length === 0 &&
          !ttsDrainingRef.current &&
          !player.isPlaying &&
          voiceStateRef.current !== "error"
        ) {
          setStatus("idle");
          callbacksRef.current.onCoreState("inattivo");
          onTurnCompletedRef.current();
        }
      } catch (error) {
        if (myEpoch !== epochRef.current || llmAbort.signal.aborted) return;
        const msg =
          error instanceof Error ? error.message : "Errore durante la generazione della risposta.";
        setVoiceError(msg);
        callbacksRef.current.onAssistantUpdate(
          ctx.conversationId,
          replyId,
          fullReply || "Nessuna risposta ricevuta dal modello locale.",
        );
        setStatus("error");
        callbacksRef.current.onCoreState("errore");
      } finally {
        llmDoneRef.current = true;
        if (llmAbortRef.current === llmAbort) {
          llmAbortRef.current = null;
        }
      }
    },
    [drainTtsQueue, setStatus],
  );

  const startFreshListening = useCallback(
    async (options?: {
      autoStopOnSilence?: boolean;
      maxWaitNoSpeechMs?: number;
      fromFollowUp?: boolean;
    }) => {
      const current = settingsRef.current;
      if (current.adapter !== "http" || current.offline) {
        setVoiceError(
          "Collega il backend locale (modalità HTTP, offline disattivato) per usare la voce.",
        );
        setStatus("error");
        return;
      }

      const recorder = recorderRef.current;
      if (!recorder) {
        setVoiceError("Audio del browser non disponibile.");
        setStatus("error");
        return;
      }

      await stopWakeWordListener();

      const myEpoch = epochRef.current + 1;
      epochRef.current = myEpoch;
      const turnId = crypto.randomUUID();
      activeTurnIdRef.current = turnId;
      autoReopenAfterTurnRef.current =
        Boolean(options?.autoStopOnSilence) &&
        (current.voiceMode === "wake_word" || current.voiceMode === "continuous");
      setFollowUpActive(Boolean(options?.fromFollowUp));
      setKillSwitchPaused(false);
      setVoiceError("");
      setStatus("listening");
      callbacksRef.current.onCoreState("ascolto");

      try {
        const speechThreshold = Math.max(0.03, Math.min(0.25, current.vadThreshold * 0.14));
        await recorder.start(
          (level) => {
            if (epochRef.current === myEpoch) setMicLevel(level);
          },
          () => {
            if (epochRef.current === myEpoch && voiceStateRef.current === "listening") {
              void finalizeListeningAndRespond(myEpoch, turnId);
            }
          },
          current.voiceMaxAudioSeconds || 30,
          current.microphoneDeviceId || undefined,
          options?.autoStopOnSilence
            ? {
                silenceMs: 1150,
                speechThreshold,
                maxWaitNoSpeechMs: options.maxWaitNoSpeechMs ?? 0,
                onSilenceEnd: () => {
                  if (epochRef.current === myEpoch && voiceStateRef.current === "listening") {
                    void finalizeListeningAndRespond(myEpoch, turnId);
                  }
                },
                onNoSpeechTimeout: () => {
                  if (epochRef.current === myEpoch && voiceStateRef.current === "listening") {
                    autoReopenAfterTurnRef.current = false;
                    setFollowUpActive(false);
                    setMicLevel(0);
                    void recorder.cancel().finally(() => {
                      if (epochRef.current === myEpoch) {
                        setStatus("idle");
                        callbacksRef.current.onCoreState("inattivo");
                        void advanceVoiceSessionTurn(current.endpoint, "idle_tick").catch(() => {});
                      }
                    });
                  }
                },
              }
            : undefined,
        );
      } catch (error) {
        if (epochRef.current !== myEpoch) return;
        const msg =
          error instanceof Error && error.message
            ? error.message
            : "Accesso al microfono negato o dispositivo non disponibile.";
        setFollowUpActive(false);
        setVoiceError(msg);
        setStatus("error");
        callbacksRef.current.onCoreState("errore");
      }
    },
    [finalizeListeningAndRespond, setStatus, stopWakeWordListener],
  );

  onTurnCompletedRef.current = () => {
    const current = settingsRef.current;
    if (!autoReopenAfterTurnRef.current) return;
    if (current.adapter !== "http" || current.offline) return;
    if (current.voiceMode === "push_to_talk") return;

    void advanceVoiceSessionTurn(current.endpoint, "finish_speaking")
      .then((session) => {
        if (voiceStateRef.current !== "idle") return;
        if (!session.voice_enabled || !session.mic_enabled) {
          setFollowUpActive(false);
          return;
        }
        if (current.voiceMode === "continuous") {
          void startFreshListening({ autoStopOnSilence: true, maxWaitNoSpeechMs: 0 });
        } else if (current.voiceMode === "wake_word" && session.follow_up_remaining_s > 0) {
          void startFreshListening({
            autoStopOnSilence: true,
            fromFollowUp: true,
            maxWaitNoSpeechMs: Math.max(5000, Math.round(session.follow_up_remaining_s * 1000)),
          });
        } else {
          setFollowUpActive(false);
        }
      })
      .catch(() => {
        setFollowUpActive(false);
      });
  };

  // Loop continuo leggero in memoria per la Wake Word locale «Jarvis» (CPU backend).
  useEffect(() => {
    const wakeWordActive = wakeWordStatus?.session?.wake_word_enabled ?? settings.wakeWordEnabled;
    const voiceEnabled = voiceHealth?.enabled ?? settings.voiceEnabled;
    const micEnabled = wakeWordStatus?.session?.mic_enabled ?? settings.micEnabled;
    const shouldListen =
      runtimeReady &&
      settings.adapter === "http" &&
      !settings.offline &&
      wakeWordActive &&
      voiceEnabled &&
      micEnabled &&
      wakeWordStatus?.available === true &&
      voiceState === "idle" &&
      !followUpActive &&
      !killSwitchPaused;

    if (!shouldListen) {
      void stopWakeWordListener();
      return;
    }

    let cancelled = false;
    const listener = wakeListenerRef.current;
    if (!listener) return;

    void listener
      .start(
        (pcm, level, meta) => {
          if (cancelled || voiceStateRef.current !== "idle") {
            return;
          }
          setMicLevel(level);
          if (wakeDetectInFlightRef.current) {
            wakePreRollRef.current = pcm;
            return;
          }
          // Non tagliare consonanti silenziose (es. 'j'/'s' in Jarvis): conserva 1 chunk di pre-roll.
          if (level < 0.0003) {
            wakePreRollRef.current = pcm;
            return;
          }

          let payloadPcm = pcm;
          const preRoll = wakePreRollRef.current;
          wakePreRollRef.current = null;
          if (preRoll && preRoll.byteLength > 0 && preRoll.byteLength <= 16000) {
            const merged = new Uint8Array(preRoll.byteLength + pcm.byteLength);
            merged.set(new Uint8Array(preRoll), 0);
            merged.set(new Uint8Array(pcm), preRoll.byteLength);
            payloadPcm = merged.buffer;
          }

          wakeDetectInFlightRef.current = true;
          const abort = new AbortController();
          wakeAbortRef.current = abort;
          const endpoint = settingsRef.current.endpoint;

          void detectWakeWordChunk(endpoint, payloadPcm, 16000, abort.signal)
            .then((res) => {
              if (cancelled || abort.signal.aborted) return;
              setWakeDiagnostics((prev) => ({
                deviceLabel: meta?.deviceLabel || prev.deviceLabel,
                sourceSampleRate: meta?.sourceSampleRate ?? prev.sourceSampleRate,
                chunksSent: prev.chunksSent + 1,
                lastScore: res.score ?? prev.lastScore,
                peakScore: Math.max(prev.peakScore, res.score ?? 0),
                lastAudioRms: res.audio_rms ?? meta?.audioRms ?? prev.lastAudioRms,
                lastSnrDb: res.snr_db ?? prev.lastSnrDb,
                lastError:
                  res.reason && res.reason !== "cooldown" && res.reason !== "wake_word_detected"
                    ? res.reason
                    : "",
                lastDetectedAt: res.detected ? new Date().toISOString() : prev.lastDetectedAt,
              }));
              if (res.reason === "kill_switch_active") {
                setKillSwitchPaused(true);
                setVoiceError("Ascolto Wake Word in pausa: Kill Switch globale attivo.");
                void stopWakeWordListener();
                return;
              }
              if (res.reason === "privacy_or_mic_disabled") {
                const detail =
                  res.detail ||
                  "Wake Word bloccata dalle impostazioni di privacy/microfono. Verifica che 'Attiva assistente vocale locale', 'Consenti microfono locale' e la modalità 'Wake Word' siano abilitati.";
                setVoiceError(detail);
                setWakeDiagnostics((prev) => ({ ...prev, lastError: detail }));
                void stopWakeWordListener();
                return;
              }
              if (res.detected) {
                const followWindowMs = Math.max(
                  6000,
                  Math.round((res.session?.follow_up_window_s ?? 18) * 1000),
                );
                void startFreshListening({
                  autoStopOnSilence: true,
                  fromFollowUp: true,
                  maxWaitNoSpeechMs: followWindowMs,
                });
              }
            })
            .catch((err) => {
              if (!cancelled && !abort.signal.aborted) {
                const msg =
                  err instanceof Error ? err.message : "Errore invio frame Wake Word al backend.";
                setWakeDiagnostics((prev) => ({ ...prev, lastError: msg }));
              }
            })
            .finally(() => {
              if (wakeAbortRef.current === abort) wakeAbortRef.current = null;
              wakeDetectInFlightRef.current = false;
            });
        },
        { deviceId: settings.microphoneDeviceId || undefined, chunkMs: 240 },
      )
      .then(() => {
        if (!cancelled) {
          setWakeListeningActive(true);
          setWakeDiagnostics((prev) => ({
            ...prev,
            deviceLabel: listener.activeDeviceLabel || prev.deviceLabel,
            sourceSampleRate: listener.activeSampleRate || prev.sourceSampleRate,
            lastError: "",
          }));
        } else {
          void listener.stop();
        }
      })
      .catch((error) => {
        if (!cancelled) {
          setWakeListeningActive(false);
          const msg =
            error instanceof Error && error.message
              ? error.message
              : "Impossibile avviare il microfono per la wake word locale.";
          setVoiceError(msg);
          setWakeDiagnostics((prev) => ({ ...prev, lastError: msg }));
        }
      });

    return () => {
      cancelled = true;
      void stopWakeWordListener();
    };
  }, [
    followUpActive,
    killSwitchPaused,
    runtimeReady,
    settings.adapter,
    settings.micEnabled,
    settings.microphoneDeviceId,
    settings.offline,
    settings.voiceEnabled,
    settings.voiceMode,
    settings.wakeWordEnabled,
    startFreshListening,
    stopWakeWordListener,
    voiceHealth?.enabled,
    voiceState,
    wakeWordStatus?.available,
    wakeWordStatus?.session?.mic_enabled,
    wakeWordStatus?.session?.wake_word_enabled,
  ]);

  /**
   * Azione principale Push-to-Talk interrompibile:
   * SEMPRE disponibile in tutte e 3 le modalità (PTT, Wake Word, Continua).
   */
  const togglePushToTalk = useCallback(async () => {
    if (!settingsRef.current.pushToTalkEnabled) {
      setVoiceError("Push-to-Talk disattivato nelle impostazioni Voce.");
      return;
    }
    const state = voiceStateRef.current;
    if (state === "listening") {
      const turnId = activeTurnIdRef.current ?? crypto.randomUUID();
      await finalizeListeningAndRespond(epochRef.current, turnId);
      return;
    }

    if (state === "processing" || state === "speaking") {
      await cancelActiveOperations(true, true);
      await startFreshListening({
        autoStopOnSilence: settingsRef.current.voiceMode === "continuous",
      });
      return;
    }

    setKillSwitchPaused(false);
    await startFreshListening({
      autoStopOnSilence: settingsRef.current.voiceMode === "continuous",
    });
  }, [cancelActiveOperations, finalizeListeningAndRespond, startFreshListening]);

  const interrupt = useCallback(async () => {
    await cancelActiveOperations(true, true);
  }, [cancelActiveOperations]);

  useEffect(() => {
    return () => {
      void cancelActiveOperations(true, false);
      void playerRef.current?.dispose();
    };
  }, [cancelActiveOperations]);

  return {
    voiceState,
    voiceLabel: VOICE_STATE_LABELS[voiceState],
    micLevel,
    voiceError,
    voiceHealth,
    wakeWordStatus,
    wakeDiagnostics,
    wakeListeningActive,
    followUpActive,
    isVoiceActive:
      voiceState === "listening" || voiceState === "processing" || voiceState === "speaking",
    togglePushToTalk,
    interrupt,
    refreshVoiceHealth,
    refreshWakeWordStatus,
    verifyWakeWord,
    calibrateWakeWord,
    clearVoiceError: () => {
      setVoiceError("");
      setWakeDiagnostics((prev) => (prev.lastError ? { ...prev, lastError: "" } : prev));
    },
  };
}
