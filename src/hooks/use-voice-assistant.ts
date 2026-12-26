import { useCallback, useEffect, useRef, useState } from "react";
import { HttpAdapter } from "@/lib/jarvis/api";
import type {
  ChatHistoryMessage,
  ChatStreamMeta,
  CoreState,
  Settings,
} from "@/lib/jarvis/contracts";
import {
  fetchVoiceHealth,
  sendVoiceInterrupt,
  synthesizeVoiceWav,
  transcribeVoicePcm,
  type VoiceHealthDto,
} from "@/lib/jarvis/voice-api";
import {
  ProgressiveAudioPlayer,
  SentenceStreamSplitter,
  VoiceRecorder,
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

export function useVoiceAssistant(settings: Settings, callbacks: VoiceTurnCallbacks) {
  const [voiceState, setVoiceState] = useState<VoiceUiState>("idle");
  const [micLevel, setMicLevel] = useState(0);
  const [voiceError, setVoiceError] = useState("");
  const [voiceHealth, setVoiceHealth] = useState<VoiceHealthDto | null>(null);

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
  const playerRef = useRef<ProgressiveAudioPlayer | null>(null);
  const ttsQueueRef = useRef<string[]>([]);
  const ttsDrainingRef = useRef(false);
  const llmDoneRef = useRef(true);

  if (!recorderRef.current && typeof window !== "undefined") {
    recorderRef.current = new VoiceRecorder();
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
      }
    });
  }

  useEffect(() => {
    playerRef.current?.setVolume(settings.ttsVolume);
  }, [settings.ttsVolume]);

  const refreshVoiceHealth = useCallback(async () => {
    const current = settingsRef.current;
    if (current.adapter !== "http" || current.offline) {
      setVoiceHealth(null);
      return null;
    }
    try {
      const health = await fetchVoiceHealth(current.endpoint);
      setVoiceHealth(health);
      return health;
    } catch {
      setVoiceHealth(null);
      return null;
    }
  }, []);

  useEffect(() => {
    void refreshVoiceHealth();
  }, [settings.adapter, settings.offline, settings.endpoint, refreshVoiceHealth]);

  /** Annulla immediatamente qualsiasi registrazione, STT, LLM, TTS e coda audio. */
  const cancelActiveOperations = useCallback(
    async (notifyBackend: boolean, markInterrupted: boolean) => {
      const previousTurnId = activeTurnIdRef.current;
      epochRef.current += 1;
      activeTurnIdRef.current = null;
      ttsQueueRef.current = [];
      ttsDrainingRef.current = false;
      llmDoneRef.current = true;

      sttAbortRef.current?.abort();
      sttAbortRef.current = null;
      llmAbortRef.current?.abort();
      llmAbortRef.current = null;
      ttsAbortRef.current?.abort();
      ttsAbortRef.current = null;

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
    [setStatus],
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

  const startFreshListening = useCallback(async () => {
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

    const myEpoch = epochRef.current + 1;
    epochRef.current = myEpoch;
    const turnId = crypto.randomUUID();
    activeTurnIdRef.current = turnId;
    setVoiceError("");
    setStatus("listening");
    callbacksRef.current.onCoreState("ascolto");

    try {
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
      );
    } catch (error) {
      if (epochRef.current !== myEpoch) return;
      const msg =
        error instanceof Error && error.message
          ? error.message
          : "Accesso al microfono negato o dispositivo non disponibile.";
      setVoiceError(msg);
      setStatus("error");
      callbacksRef.current.onCoreState("errore");
    }
  }, [finalizeListeningAndRespond, setStatus]);

  /**
   * Azione principale Push-to-Talk interrompibile:
   * - Se sta ascoltando → chiude cattura, trascrive, interroga Qwen e riproduce TTS progressivo.
   * - Se sta elaborando o parlando → interrompe SUBITO tutto e apre una nuova cattura.
   * - Se inattivo / interrotto / errore → apre una nuova cattura.
   */
  const togglePushToTalk = useCallback(async () => {
    const state = voiceStateRef.current;
    if (state === "listening") {
      const turnId = activeTurnIdRef.current ?? crypto.randomUUID();
      await finalizeListeningAndRespond(epochRef.current, turnId);
      return;
    }

    if (state === "processing" || state === "speaking") {
      await cancelActiveOperations(true, true);
      await startFreshListening();
      return;
    }

    await startFreshListening();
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
    isVoiceActive:
      voiceState === "listening" || voiceState === "processing" || voiceState === "speaking",
    togglePushToTalk,
    interrupt,
    refreshVoiceHealth,
    clearVoiceError: () => setVoiceError(""),
  };
}
