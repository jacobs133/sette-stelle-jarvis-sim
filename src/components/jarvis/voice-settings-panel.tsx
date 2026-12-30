import { useCallback, useEffect, useState } from "react";
import { Download, Loader2, RefreshCw, CheckCircle2, AlertCircle, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { useJarvis } from "@/lib/jarvis/store";
import {
  fetchVoiceConfig,
  fetchVoiceHealth,
  fetchVoiceModels,
  fetchVoiceSessionState,
  installVoiceModel,
  updateVoiceConfig,
  updateVoiceMode,
  type VoiceCatalogDto,
  type VoiceConfigDto,
  type VoiceHealthDto,
  type VoiceModeType,
  type VoiceSessionStateDto,
} from "@/lib/jarvis/voice-api";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from "@/components/ui/select";
import { Panel } from "./shared";

const VOICE_DISPLAY_LABELS: Record<string, string> = {
  "it_IT-paola-medium": "it_IT-paola-medium (femminile)",
  "it_IT-riccardo-x_low": "it_IT-riccardo-x_low (maschile)",
};

const VOICE_LANGUAGES = [
  { value: "it", label: "Italiano (it)" },
  { value: "en", label: "English (en)" },
  { value: "fr", label: "Français (fr)" },
  { value: "de", label: "Deutsch (de)" },
  { value: "es", label: "Español (es)" },
];

export function VoiceSettingsPanel() {
  const { settings, setSettings, updateSettings, voice } = useJarvis();
  const [config, setConfig] = useState<VoiceConfigDto | null>(null);
  const [health, setHealth] = useState<VoiceHealthDto | null>(null);
  const [catalog, setCatalog] = useState<VoiceCatalogDto | null>(null);
  const [sessionState, setSessionState] = useState<VoiceSessionStateDto | null>(null);
  const [microphones, setMicrophones] = useState<MediaDeviceInfo[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [verifyingWake, setVerifyingWake] = useState(false);
  const [calibratingWake, setCalibratingWake] = useState(false);
  const [thresholdDraft, setThresholdDraft] = useState<number | null>(null);
  const [installingKey, setInstallingKey] = useState<string | null>(null);
  const [loadError, setLoadError] = useState("");

  const backendReady = settings.adapter === "http" && !settings.offline;

  const loadMicrophones = useCallback(async () => {
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.enumerateDevices) {
      setMicrophones([]);
      return;
    }
    try {
      const devices = await navigator.mediaDevices.enumerateDevices();
      setMicrophones(devices.filter((d) => d.kind === "audioinput"));
    } catch {
      setMicrophones([]);
    }
  }, []);

  const loadAll = useCallback(async () => {
    void loadMicrophones();
    if (!backendReady) {
      setConfig(null);
      setHealth(null);
      setCatalog(null);
      setLoadError("");
      return;
    }
    setLoading(true);
    setLoadError("");
    try {
      const [cfg, hlth, cat, sess] = await Promise.all([
        fetchVoiceConfig(settings.endpoint),
        fetchVoiceHealth(settings.endpoint),
        fetchVoiceModels(settings.endpoint),
        fetchVoiceSessionState(settings.endpoint).catch(() => null),
      ]);
      setConfig(cfg);
      setHealth(hlth);
      setCatalog(cat);
      setSessionState(sess);
      setThresholdDraft(null);
      // Allinea tutte le preferenze vocali nel contesto senza riscrivere su disco o ricreare loadAll.
      setSettings((prev) => ({
        ...prev,
        voiceEnabled: cfg.enabled,
        ttsVoice: cfg.tts_voice,
        voice: cfg.tts_voice,
        ttsSpeed: cfg.tts_speed ?? prev.ttsSpeed,
        ttsVolume: cfg.tts_volume ?? prev.ttsVolume,
        voiceLanguage: cfg.language,
        voiceMode: cfg.mode ?? prev.voiceMode,
        vadThreshold: cfg.vad_threshold,
        voiceMaxAudioSeconds: cfg.max_audio_seconds ?? prev.voiceMaxAudioSeconds,
        microphoneDeviceId: cfg.microphone_device_id ?? prev.microphoneDeviceId,
        sttModel: cfg.stt_model ?? prev.sttModel,
        voiceDevice:
          cfg.device === "cpu" || cfg.device === "cuda" || cfg.device === "auto"
            ? cfg.device
            : prev.voiceDevice,
        ...(sess
          ? {
              micEnabled: sess.mic_enabled,
              pushToTalkEnabled: sess.push_to_talk_enabled ?? prev.pushToTalkEnabled,
              wakeWordEnabled: sess.wake_word_enabled,
              followUpWindowS: sess.follow_up_window_s ?? prev.followUpWindowS,
              ...(sess.wake_word
                ? {
                    wakeWordThreshold: sess.wake_word.threshold ?? prev.wakeWordThreshold,
                    wakeWordConfirmationFrames:
                      sess.wake_word.confirmation_frames ?? prev.wakeWordConfirmationFrames,
                    wakeWordNoiseFloor: sess.wake_word.noise_floor_rms ?? prev.wakeWordNoiseFloor,
                  }
                : {}),
            }
          : {}),
      }));
    } catch (error) {
      setLoadError(
        error instanceof Error
          ? error.message
          : "Impossibile leggere lo stato del sistema vocale locale.",
      );
    } finally {
      setLoading(false);
    }
  }, [backendReady, loadMicrophones, setSettings, settings.endpoint]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  async function applyUpdate(patch: Parameters<typeof updateVoiceConfig>[1]) {
    if (!backendReady) return;
    setSaving(true);
    try {
      const updated = await updateVoiceConfig(settings.endpoint, patch);
      setConfig(updated);
      const appPatch: Parameters<typeof updateSettings>[0] = {};
      if (patch.enabled !== undefined) appPatch.voiceEnabled = updated.enabled;
      if (patch.stt_model !== undefined) appPatch.sttModel = updated.stt_model;
      if (
        patch.device !== undefined &&
        (updated.device === "cpu" || updated.device === "cuda" || updated.device === "auto")
      ) {
        appPatch.voiceDevice = updated.device;
      }
      if (patch.tts_voice !== undefined) {
        appPatch.ttsVoice = updated.tts_voice;
        appPatch.voice = updated.tts_voice;
      }
      if (patch.tts_speed !== undefined && updated.tts_speed !== undefined) {
        appPatch.ttsSpeed = updated.tts_speed;
      }
      if (patch.tts_volume !== undefined && updated.tts_volume !== undefined) {
        appPatch.ttsVolume = updated.tts_volume;
      }
      if (patch.language !== undefined) appPatch.voiceLanguage = updated.language;
      if (patch.mode !== undefined && updated.mode !== undefined) appPatch.voiceMode = updated.mode;
      if (patch.vad_threshold !== undefined) appPatch.vadThreshold = updated.vad_threshold;
      if (patch.max_audio_seconds !== undefined && updated.max_audio_seconds !== undefined) {
        appPatch.voiceMaxAudioSeconds = updated.max_audio_seconds;
      }
      if (patch.microphone_device_id !== undefined) {
        appPatch.microphoneDeviceId = updated.microphone_device_id ?? "";
      }
      if (Object.keys(appPatch).length > 0) {
        void updateSettings(appPatch);
      }
      const [hlth, sess] = await Promise.all([
        fetchVoiceHealth(settings.endpoint),
        fetchVoiceSessionState(settings.endpoint).catch(() => null),
      ]);
      setHealth(hlth);
      if (sess) setSessionState(sess);
      await voice.refreshVoiceHealth();
      if (patch.enabled === true) {
        voice.clearVoiceError();
      }
      toast.success("Configurazione vocale locale salvata.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Errore durante il salvataggio vocale.");
    } finally {
      setSaving(false);
    }
  }

  async function handleInstall(kind: "stt" | "tts" | "vad" | "wakeword", name: string) {
    if (!backendReady) return;
    const key = `${kind}:${name}`;
    setInstallingKey(key);
    try {
      const res = await installVoiceModel(settings.endpoint, kind, name);
      toast.success(res.message);
      await loadAll();
      await voice.refreshVoiceHealth();
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Download del modello locale non riuscito.",
      );
    } finally {
      setInstallingKey(null);
    }
  }

  async function handleVerifyWakeWord() {
    if (!backendReady) return;
    setVerifyingWake(true);
    try {
      const res = await voice.verifyWakeWord();
      await loadAll();
      if (res?.verified) {
        toast.success("Modello ONNX Wake Word «Jarvis» caricato e verificato localmente.");
      } else {
        toast.error(res?.reason || "Modello Wake Word non verificabile.");
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Verifica modello Wake Word fallita.");
    } finally {
      setVerifyingWake(false);
    }
  }

  async function handleWakeThresholdChange(value: number) {
    if (!backendReady) return;
    const clamped = Math.max(0.15, Math.min(0.95, Number(value.toFixed(2))));
    setThresholdDraft(clamped);
    try {
      const updated = await updateVoiceMode(settings.endpoint, { wake_word_threshold: clamped });
      setSessionState(updated);
      setSettings((prev) => ({ ...prev, wakeWordThreshold: clamped }));
      await voice.refreshWakeWordStatus();
      toast.success(`Soglia Wake Word «Jarvis» impostata a ${clamped.toFixed(2)}`);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Errore aggiornamento soglia Wake Word.",
      );
    }
  }

  async function handleCalibrateNoise(reset = false) {
    if (!backendReady) return;
    setCalibratingWake(true);
    try {
      const res = await voice.calibrateWakeWord({ reset });
      await loadAll();
      if (res.ok) {
        toast.success(
          res.message ||
            (reset ? "Calibrazione rumore ambiente ripristinata." : "Rumore ambiente calibrato."),
        );
      } else {
        toast.error(res.message || "Calibrazione non riuscita.");
      }
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Errore calibrazione rumore ambiente.");
    } finally {
      setCalibratingWake(false);
    }
  }

  async function handleConfirmationFramesChange(frames: number) {
    if (!backendReady) return;
    const clamped = Math.max(1, Math.min(5, Math.round(frames)));
    try {
      const updated = await updateVoiceMode(settings.endpoint, {
        wake_word_confirmation_frames: clamped,
      });
      setSessionState(updated);
      setSettings((prev) => ({ ...prev, wakeWordConfirmationFrames: clamped }));
      await voice.refreshWakeWordStatus();
      toast.success(`Frame di conferma Wake Word: ${clamped}`);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : "Errore aggiornamento frame di conferma.",
      );
    }
  }

  const currentVoice = config?.tts_voice ?? settings.ttsVoice ?? "it_IT-paola-medium";
  const voiceChoices = Array.from(
    new Set([
      ...(config?.installed_voices ?? []),
      ...(catalog?.models.filter((m) => m.kind === "tts").map((m) => m.name) ?? []),
      currentVoice,
      "it_IT-paola-medium",
      "it_IT-riccardo-x_low",
    ]),
  );

  const sttChoices = ["tiny", "base", "small", "medium"];
  const currentSpeed = config?.tts_speed ?? settings.ttsSpeed;
  const currentVolume = config?.tts_volume ?? settings.ttsVolume;
  const currentVad = config?.vad_threshold ?? settings.vadThreshold;
  const currentMaxSec = config?.max_audio_seconds ?? settings.voiceMaxAudioSeconds;
  const currentMicId = config?.microphone_device_id ?? settings.microphoneDeviceId;
  const currentLang = config?.language ?? settings.voiceLanguage;
  const currentDevice =
    config?.device === "cpu" || config?.device === "cuda" || config?.device === "auto"
      ? config.device
      : settings.voiceDevice;
  const currentSttModel = config?.stt_model ?? settings.sttModel ?? "small";

  return (
    <Panel
      title="Voce locale (V3)"
      extra={
        backendReady ? (
          <button
            type="button"
            className="button outlined"
            onClick={() => void loadAll()}
            disabled={loading}
          >
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Aggiorna stato
          </button>
        ) : undefined
      }
    >
      <div className="settings-section">
        {!backendReady ? (
          <p className="muted">
            Collega il backend locale (adapter HTTP e modalità offline disattivata) per gestire STT,
            TTS, VAD e voci italiane offline.
          </p>
        ) : loadError ? (
          <p className="connection-result" role="alert">
            {loadError}
          </p>
        ) : (
          <>
            <div className="setting-row">
              <div>
                <strong>Attiva assistente vocale locale</strong>
                <p>
                  Abilita Push-to-Talk interrompibile con faster-whisper (CPU int8), Silero VAD e
                  Piper. Nessun audio viene salvato su disco né inviato al cloud.
                </p>
              </div>
              <Switch
                aria-label="Attiva assistente vocale locale"
                checked={config?.enabled ?? settings.voiceEnabled}
                disabled={saving || loading}
                onCheckedChange={(enabled) => void applyUpdate({ enabled })}
              />
            </div>

            <div className="setting-row">
              <div>
                <strong>Consenti microfono locale</strong>
                <p>
                  Autorizza l’acquisizione locale dal microfono per Push-to-Talk, Wake Word «Jarvis»
                  e modalità continua. Se disattivo, l’ascolto viene bloccato immediatamente.
                </p>
              </div>
              <Switch
                aria-label="Consenti microfono locale"
                checked={sessionState?.mic_enabled ?? settings.micEnabled}
                disabled={saving || loading}
                onCheckedChange={(micEnabled) => {
                  setSaving(true);
                  void updateVoiceMode(settings.endpoint, { mic_enabled: micEnabled })
                    .then(async (updated) => {
                      setSessionState(updated);
                      setSettings((prev) => ({ ...prev, micEnabled }));
                      if (micEnabled) voice.clearVoiceError();
                      await voice.refreshVoiceHealth();
                      toast.success(
                        micEnabled
                          ? "Microfono locale abilitato."
                          : "Microfono locale disabilitato.",
                      );
                    })
                    .catch((err) => {
                      toast.error(
                        err instanceof Error ? err.message : "Errore aggiornamento microfono.",
                      );
                    })
                    .finally(() => setSaving(false));
                }}
              />
            </div>

            <div className="setting-row">
              <div>
                <strong>Push-to-Talk</strong>
                <p>
                  Attivazione manuale con il pulsante microfono. Indipendente da Wake Word e
                  utilizzabile contemporaneamente.
                </p>
              </div>
              <Switch
                aria-label="Push-to-Talk"
                checked={sessionState?.push_to_talk_enabled ?? settings.pushToTalkEnabled}
                disabled={saving || loading}
                onCheckedChange={(pttEnabled) => {
                  setSaving(true);
                  void updateVoiceMode(settings.endpoint, { push_to_talk_enabled: pttEnabled })
                    .then(async (updated) => {
                      setSessionState(updated);
                      setSettings((prev) => ({ ...prev, pushToTalkEnabled: pttEnabled }));
                      await voice.refreshVoiceHealth();
                      toast.success(
                        pttEnabled ? "Push-to-Talk abilitato." : "Push-to-Talk disabilitato.",
                      );
                    })
                    .catch((err) => {
                      toast.error(
                        err instanceof Error ? err.message : "Errore aggiornamento Push-to-Talk.",
                      );
                    })
                    .finally(() => setSaving(false));
                }}
              />
            </div>

            <div className="setting-row">
              <div>
                <strong>Wake Word «Jarvis»</strong>
                <p>
                  Ascolto locale continuo della parola di attivazione. Resta indipendente da
                  Push-to-Talk e viene ricordato a ogni riavvio.
                </p>
              </div>
              <Switch
                aria-label="Wake Word Jarvis"
                checked={sessionState?.wake_word_enabled ?? settings.wakeWordEnabled}
                disabled={saving || loading}
                onCheckedChange={(wakeEnabled) => {
                  setSaving(true);
                  void updateVoiceMode(settings.endpoint, { wake_word_enabled: wakeEnabled })
                    .then(async (updated) => {
                      setSessionState(updated);
                      setSettings((prev) => ({ ...prev, wakeWordEnabled: wakeEnabled }));
                      if (wakeEnabled) voice.clearVoiceError();
                      await voice.refreshVoiceHealth();
                      toast.success(
                        wakeEnabled
                          ? "Wake Word «Jarvis» abilitata."
                          : "Wake Word «Jarvis» disabilitata.",
                      );
                    })
                    .catch((err) => {
                      toast.error(
                        err instanceof Error ? err.message : "Errore aggiornamento Wake Word.",
                      );
                    })
                    .finally(() => setSaving(false));
                }}
              />
            </div>

            {health && (
              <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
                <div className="flex items-center justify-between gap-2">
                  <span>
                    <strong>STT</strong> ({health.stt.provider})
                  </span>
                  <span className={health.stt.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.stt.available ? "Pronto" : health.stt.status}
                  </span>
                </div>
                <p className="muted">{health.stt.message}</p>

                <div className="flex items-center justify-between gap-2 pt-1">
                  <span>
                    <strong>TTS</strong> ({health.tts.provider})
                  </span>
                  <span className={health.tts.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.tts.available ? "Pronto" : health.tts.status}
                  </span>
                </div>
                <p className="muted">{health.tts.message}</p>

                <div className="flex items-center justify-between gap-2 pt-1">
                  <span>
                    <strong>VAD</strong> ({health.vad.provider})
                  </span>
                  <span className={health.vad.available ? "text-emerald-400" : "text-amber-400"}>
                    {health.vad.available ? "Pronto" : health.vad.status}
                  </span>
                </div>
                <p className="muted">{health.vad.message}</p>
              </div>
            )}

            <div className="space-y-2 rounded-md border border-border/60 bg-background/40 p-3 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <strong>Modalità vocale attiva (Push-to-Talk resta sempre disponibile)</strong>
                <span className="muted">Stato: {sessionState?.state ?? "idle"}</span>
              </div>
              <div className="filters">
                {(
                  [
                    { value: "push_to_talk", label: "Push-to-Talk" },
                    { value: "wake_word", label: "Wake Word «Jarvis»" },
                    { value: "continuous", label: "Conversazione continua" },
                  ] as const
                ).map((item) => (
                  <button
                    key={item.value}
                    type="button"
                    className={`filter ${(config?.mode ?? settings.voiceMode) === item.value ? "selected" : ""}`}
                    disabled={saving}
                    onClick={() => {
                      const nextMode: VoiceModeType = item.value;
                      setSaving(true);
                      void updateVoiceMode(settings.endpoint, {
                        mode: nextMode,
                        voice_enabled: config?.enabled ?? settings.voiceEnabled,
                      })
                        .then(async (updated) => {
                          setSessionState(updated);
                          setConfig((prev) => (prev ? { ...prev, mode: nextMode } : prev));
                          setSettings((prev) => ({
                            ...prev,
                            voiceMode: nextMode,
                            wakeWordEnabled: updated.wake_word_enabled,
                          }));
                          if (nextMode === "wake_word") voice.clearVoiceError();
                          await voice.refreshVoiceHealth();
                          toast.success(`Modalità vocale: ${item.label}`);
                        })
                        .catch((err) => {
                          toast.error(
                            err instanceof Error ? err.message : "Errore cambio modalità.",
                          );
                        })
                        .finally(() => setSaving(false));
                    }}
                  >
                    {item.label}
                  </button>
                ))}
              </div>
              <p className="muted">
                In modalità «Wake Word», dopo aver pronunciato <strong>Jarvis</strong> la finestra
                continua consente turni successivi senza ripetere la parola di attivazione.
              </p>
              {sessionState?.wake_word && (
                <div className="mt-2 space-y-2 rounded-md border border-border/60 bg-background/60 p-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold">Diagnostica reale Wake Word «Jarvis»</span>
                    <div className="flex flex-wrap items-center gap-2">
                      {!(
                        voice.wakeWordStatus?.backbone_present ??
                        sessionState.wake_word.backbone_present
                      ) && (
                        <button
                          type="button"
                          className="button outlined"
                          disabled={installingKey !== null || saving}
                          onClick={() => void handleInstall("wakeword", "hey_jarvis")}
                        >
                          {installingKey === "wakeword:hey_jarvis" ? (
                            <>
                              <Loader2 size={13} className="animate-spin" /> Riparazione…
                            </>
                          ) : (
                            <>
                              <Download size={13} /> Scarica / Ripara ONNX
                            </>
                          )}
                        </button>
                      )}
                      <button
                        type="button"
                        className="button outlined"
                        disabled={calibratingWake || verifyingWake || saving}
                        onClick={() => void handleCalibrateNoise(false)}
                      >
                        {calibratingWake ? (
                          <>
                            <Loader2 size={13} className="animate-spin" /> Calibrazione…
                          </>
                        ) : (
                          "Calibra rumore ambiente"
                        )}
                      </button>
                      {(sessionState.wake_word.calibration_samples ?? 0) > 0 && (
                        <button
                          type="button"
                          className="button outlined"
                          disabled={calibratingWake || saving}
                          onClick={() => void handleCalibrateNoise(true)}
                        >
                          Ripristina
                        </button>
                      )}
                      <button
                        type="button"
                        className="button outlined"
                        disabled={verifyingWake || saving}
                        onClick={() => void handleVerifyWakeWord()}
                      >
                        {verifyingWake ? (
                          <>
                            <Loader2 size={13} className="animate-spin" /> Verifica…
                          </>
                        ) : (
                          <>
                            <ShieldCheck size={13} /> Verifica modello ONNX
                          </>
                        )}
                      </button>
                    </div>
                  </div>
                  <div className="space-y-1">
                    <div className="flex items-center justify-between text-[11px]">
                      <span className="muted">Livello segnale microfono</span>
                      <strong>
                        {Math.round(voice.micLevel * 100)}%
                        {voice.wakeDiagnostics.lastAudioRms > 0
                          ? ` · RMS ${voice.wakeDiagnostics.lastAudioRms.toFixed(4)} · SNR ${voice.wakeDiagnostics.lastSnrDb.toFixed(1)} dB`
                          : ""}
                      </strong>
                    </div>
                    <div className="h-1.5 w-full overflow-hidden rounded bg-border/60">
                      <div
                        className="h-full bg-emerald-400 transition-all duration-75"
                        style={{ width: `${Math.min(100, Math.round(voice.micLevel * 100))}%` }}
                      />
                    </div>
                  </div>
                  <div className="grid grid-cols-1 gap-1.5 text-[11px] sm:grid-cols-2">
                    <div>
                      <span className="muted">Motore: </span>
                      <strong>
                        {sessionState.wake_word.provider} · {sessionState.wake_word.device}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Modello caricato (ONNX): </span>
                      <strong
                        className={
                          (voice.wakeWordStatus?.model_loaded ??
                          sessionState.wake_word.model_loaded)
                            ? "text-emerald-400"
                            : "text-amber-400"
                        }
                      >
                        {(voice.wakeWordStatus?.model_loaded ?? sessionState.wake_word.model_loaded)
                          ? "Sì (verificato)"
                          : "No / non verificato"}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Backbone ONNX: </span>
                      <strong>
                        {(voice.wakeWordStatus?.backbone_present ??
                        sessionState.wake_word.backbone_present)
                          ? "Presente"
                          : "Mancante / n.d."}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Acquisizione microfono: </span>
                      <strong
                        className={
                          voice.wakeListeningActive ? "text-emerald-400" : "text-muted-foreground"
                        }
                      >
                        {voice.wakeListeningActive ? "Attiva (globale)" : "In attesa / disattiva"}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Dispositivo input: </span>
                      <strong>{voice.wakeDiagnostics.deviceLabel || "Predefinito"}</strong>
                    </div>
                    <div>
                      <span className="muted">Sample rate: </span>
                      <strong>
                        {voice.wakeDiagnostics.sourceSampleRate
                          ? `${voice.wakeDiagnostics.sourceSampleRate} Hz → 16000 Hz`
                          : `${sessionState.wake_word.sample_rate ?? 16000} Hz target`}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Frame inviati: </span>
                      <strong>
                        {Math.max(
                          voice.wakeDiagnostics.chunksSent,
                          sessionState.wake_word.frames_processed ?? 0,
                        )}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Punteggio (ultimo / picco): </span>
                      <strong>
                        {voice.wakeDiagnostics.lastScore.toFixed(3)} /{" "}
                        {voice.wakeDiagnostics.peakScore.toFixed(3)}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Ultimo rilevamento: </span>
                      <strong>
                        {voice.wakeDiagnostics.lastDetectedAt ||
                          sessionState.wake_word.last_detection_at ||
                          "Mai"}
                      </strong>
                    </div>
                    <div>
                      <span className="muted">Stato sessione vocale: </span>
                      <strong>{voice.voiceLabel}</strong>
                    </div>
                    <div className="sm:col-span-2">
                      <span className="muted">Flag sessione backend: </span>
                      <strong>
                        voce {sessionState.voice_enabled ? "ON" : "OFF"} · mic{" "}
                        {sessionState.mic_enabled ? "ON" : "OFF"} · wake word{" "}
                        {sessionState.wake_word_enabled ? "ON" : "OFF"}
                      </strong>
                    </div>
                    <div className="sm:col-span-2">
                      <span className="muted">Target modello / rumore fondo: </span>
                      <strong>
                        {sessionState.wake_word.model_target === "jarvis_custom"
                          ? "jarvis.onnx personalizzato"
                          : sessionState.wake_word.model_target === "hey_jarvis"
                            ? "hey_jarvis (non solo «Jarvis»)"
                            : "n.d."}{" "}
                        · RMS fondo {(sessionState.wake_word.noise_floor_rms ?? 0.008).toFixed(4)}
                        {(sessionState.wake_word.calibration_samples ?? 0) > 0
                          ? ` (calibrato ×${sessionState.wake_word.calibration_samples})`
                          : " (predefinito)"}
                      </strong>
                    </div>
                  </div>
                  {(sessionState.wake_word.model_labels?.length ?? 0) > 0 && (
                    <p className="muted break-all text-[11px]">
                      Etichette modello: {sessionState.wake_word.model_labels?.join(", ")}
                    </p>
                  )}
                  {sessionState.wake_word.model_path && (
                    <p className="muted break-all text-[11px]">
                      Percorso modello: {sessionState.wake_word.model_path}
                    </p>
                  )}
                  {sessionState.wake_word.models_dir && (
                    <p className="muted break-all text-[11px]">
                      Cartella drop-in <code>jarvis.onnx</code>: {sessionState.wake_word.models_dir}
                    </p>
                  )}
                  <label className="setting-field pt-1">
                    Sensibilità Wake Word «Jarvis» (soglia){" "}
                    {(thresholdDraft ?? sessionState.wake_word.threshold ?? 0.35).toFixed(2)}
                    <input
                      type="range"
                      aria-label="Soglia rilevamento Wake Word Jarvis"
                      min="0.15"
                      max="0.90"
                      step="0.05"
                      value={thresholdDraft ?? sessionState.wake_word.threshold ?? 0.35}
                      onChange={(e) => setThresholdDraft(Number(e.target.value))}
                      onMouseUp={(e) =>
                        void handleWakeThresholdChange(Number((e.target as HTMLInputElement).value))
                      }
                      onTouchEnd={(e) =>
                        void handleWakeThresholdChange(Number((e.target as HTMLInputElement).value))
                      }
                      onKeyUp={(e) =>
                        void handleWakeThresholdChange(Number((e.target as HTMLInputElement).value))
                      }
                    />
                  </label>
                  <label className="setting-field pt-1">
                    Frame consecutivi di conferma anti-falsi-positivi ·{" "}
                    {sessionState.wake_word.confirmation_frames ?? 2}
                    <input
                      type="range"
                      aria-label="Frame consecutivi di conferma Wake Word"
                      min="1"
                      max="5"
                      step="1"
                      defaultValue={sessionState.wake_word.confirmation_frames ?? 2}
                      key={`ww-confirm-${sessionState.wake_word.confirmation_frames ?? 2}`}
                      onMouseUp={(e) =>
                        void handleConfirmationFramesChange(
                          Number((e.target as HTMLInputElement).value),
                        )
                      }
                      onTouchEnd={(e) =>
                        void handleConfirmationFramesChange(
                          Number((e.target as HTMLInputElement).value),
                        )
                      }
                      onKeyUp={(e) =>
                        void handleConfirmationFramesChange(
                          Number((e.target as HTMLInputElement).value),
                        )
                      }
                    />
                  </label>
                  {sessionState.wake_word.custom_model_hint && (
                    <p
                      className={
                        sessionState.wake_word.matches_standalone_jarvis
                          ? "muted text-[11px]"
                          : "text-amber-400 text-[11px]"
                      }
                    >
                      {sessionState.wake_word.custom_model_hint}
                    </p>
                  )}
                  <label className="setting-field pt-1">
                    Finestra conversazionale continua dopo «Jarvis» (secondi) ·{" "}
                    {Math.round(sessionState.follow_up_window_s ?? 18)}s
                    <input
                      className="input"
                      type="number"
                      aria-label="Finestra conversazionale dopo wake word"
                      min="5"
                      max="120"
                      defaultValue={Math.round(sessionState.follow_up_window_s ?? 18)}
                      key={`followup-${Math.round(sessionState.follow_up_window_s ?? 18)}`}
                      onBlur={(e) => {
                        const sec = Math.max(5, Math.min(120, Number(e.target.value) || 18));
                        void updateVoiceMode(settings.endpoint, { follow_up_window_s: sec })
                          .then((updated) => {
                            setSessionState(updated);
                            setSettings((prev) => ({ ...prev, followUpWindowS: sec }));
                            toast.success(`Finestra continua salvata: ${Math.round(sec)}s`);
                          })
                          .catch((err) => {
                            toast.error(
                              err instanceof Error ? err.message : "Errore salvataggio finestra.",
                            );
                          });
                      }}
                    />
                  </label>
                  {!(voice.wakeWordStatus?.available ?? sessionState.wake_word.available) &&
                    (voice.wakeWordStatus?.reason || sessionState.wake_word.reason) && (
                      <p className="text-amber-400 text-[11px]">
                        {voice.wakeWordStatus?.reason || sessionState.wake_word.reason}
                      </p>
                    )}
                  {(voice.wakeDiagnostics.lastError || voice.voiceError) && (
                    <p className="text-amber-400 text-[11px]" role="alert">
                      Errore audio/inferenza: {voice.wakeDiagnostics.lastError || voice.voiceError}
                    </p>
                  )}
                </div>
              )}
            </div>

            <label className="setting-field">
              Modello Whisper (STT locale)
              <Select
                value={currentSttModel}
                onValueChange={(value) => void applyUpdate({ stt_model: value })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Modello Whisper">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {sttChoices.map((model) => (
                    <SelectItem key={model} value={model}>
                      {model}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Voce italiana Piper (TTS locale · genere e modello)
              <Select
                value={currentVoice}
                onValueChange={(value) => void applyUpdate({ tts_voice: value })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Voce italiana Piper">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {voiceChoices.map((voice) => (
                    <SelectItem key={voice} value={voice}>
                      {VOICE_DISPLAY_LABELS[voice] ?? voice}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Lingua vocale (STT e TTS)
              <Select
                value={currentLang}
                onValueChange={(value) => void applyUpdate({ language: value })}
                disabled={saving}
              >
                <SelectTrigger aria-label="Lingua vocale">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {VOICE_LANGUAGES.map((lang) => (
                    <SelectItem key={lang.value} value={lang.value}>
                      {lang.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Velocità della voce · {currentSpeed.toFixed(2)}×
              <input
                type="range"
                aria-label="Velocità della voce"
                min="0.6"
                max="1.6"
                step="0.05"
                value={currentSpeed}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setConfig((prev) => (prev ? { ...prev, tts_speed: val } : prev));
                }}
                onMouseUp={(e) =>
                  void applyUpdate({ tts_speed: Number((e.target as HTMLInputElement).value) })
                }
                onTouchEnd={(e) =>
                  void applyUpdate({ tts_speed: Number((e.target as HTMLInputElement).value) })
                }
                onKeyUp={(e) =>
                  void applyUpdate({ tts_speed: Number((e.target as HTMLInputElement).value) })
                }
              />
            </label>

            <label className="setting-field">
              Volume riproduzione vocale · {Math.round(currentVolume * 100)}%
              <input
                type="range"
                aria-label="Volume riproduzione vocale"
                min="0"
                max="1"
                step="0.05"
                value={currentVolume}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setConfig((prev) => (prev ? { ...prev, tts_volume: val } : prev));
                }}
                onMouseUp={(e) =>
                  void applyUpdate({ tts_volume: Number((e.target as HTMLInputElement).value) })
                }
                onTouchEnd={(e) =>
                  void applyUpdate({ tts_volume: Number((e.target as HTMLInputElement).value) })
                }
                onKeyUp={(e) =>
                  void applyUpdate({ tts_volume: Number((e.target as HTMLInputElement).value) })
                }
              />
            </label>

            <label className="setting-field">
              Soglia rilevamento voce (VAD) · {currentVad.toFixed(2)}
              <input
                type="range"
                aria-label="Soglia VAD"
                min="0.05"
                max="0.95"
                step="0.05"
                value={currentVad}
                onChange={(e) => {
                  const val = Number(e.target.value);
                  setConfig((prev) => (prev ? { ...prev, vad_threshold: val } : prev));
                }}
                onMouseUp={(e) =>
                  void applyUpdate({ vad_threshold: Number((e.target as HTMLInputElement).value) })
                }
                onTouchEnd={(e) =>
                  void applyUpdate({ vad_threshold: Number((e.target as HTMLInputElement).value) })
                }
                onKeyUp={(e) =>
                  void applyUpdate({ vad_threshold: Number((e.target as HTMLInputElement).value) })
                }
              />
            </label>

            <label className="setting-field">
              Durata massima registrazione (secondi) · {currentMaxSec}s
              <input
                className="input"
                type="number"
                aria-label="Durata massima registrazione"
                min="5"
                max="180"
                value={currentMaxSec}
                onChange={(e) => {
                  const val = Math.max(5, Math.min(180, Number(e.target.value) || 30));
                  setConfig((prev) => (prev ? { ...prev, max_audio_seconds: val } : prev));
                }}
                onBlur={(e) =>
                  void applyUpdate({
                    max_audio_seconds: Math.max(5, Math.min(180, Number(e.target.value) || 30)),
                  })
                }
              />
            </label>

            <label className="setting-field">
              Dispositivo microfono di input
              <Select
                value={currentMicId || "__default__"}
                onValueChange={(value) =>
                  void applyUpdate({ microphone_device_id: value === "__default__" ? "" : value })
                }
                disabled={saving}
              >
                <SelectTrigger aria-label="Dispositivo microfono">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__default__">Predefinito di sistema</SelectItem>
                  {currentMicId && !microphones.some((m) => m.deviceId === currentMicId) && (
                    <SelectItem value={currentMicId}>
                      Microfono salvato (temporaneamente non collegato)
                    </SelectItem>
                  )}
                  {microphones.map((mic, idx) => (
                    <SelectItem
                      key={mic.deviceId || `mic-${idx}`}
                      value={mic.deviceId || `mic-${idx}`}
                    >
                      {mic.label || `Microfono ${idx + 1}`}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </label>

            <label className="setting-field">
              Dispositivo di calcolo (consigliato: cpu per lasciare la VRAM a Qwen)
              <Select
                value={currentDevice}
                onValueChange={(value) =>
                  void applyUpdate({ device: value as "cpu" | "cuda" | "auto" })
                }
                disabled={saving}
              >
                <SelectTrigger aria-label="Dispositivo vocale">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="cpu">cpu (consigliato)</SelectItem>
                  <SelectItem value="cuda">cuda</SelectItem>
                  <SelectItem value="auto">auto</SelectItem>
                </SelectContent>
              </Select>
            </label>

            {catalog && (
              <div className="space-y-2 pt-2">
                <strong className="text-xs uppercase tracking-wide text-muted-foreground">
                  Modelli locali (download una tantum, poi offline)
                </strong>
                {catalog.models_dir && (
                  <p className="muted break-all text-xs">Cartella: {catalog.models_dir}</p>
                )}
                <div className="space-y-2">
                  {catalog.models.map((item) => {
                    const key = `${item.kind}:${item.name}`;
                    const busy = installingKey === key;
                    return (
                      <div
                        key={key}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border/60 px-3 py-2 text-xs"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5 font-medium">
                            {item.installed ? (
                              <CheckCircle2 size={13} className="shrink-0 text-emerald-400" />
                            ) : (
                              <AlertCircle size={13} className="shrink-0 text-amber-400" />
                            )}
                            <span>{item.label}</span>
                            <span className="text-muted-foreground">· {item.size_label}</span>
                          </div>
                          <p className="muted mt-0.5">{item.description}</p>
                        </div>
                        <button
                          type="button"
                          className="button outlined"
                          disabled={item.installed || installingKey !== null}
                          onClick={() => void handleInstall(item.kind, item.name)}
                        >
                          {busy ? (
                            <>
                              <Loader2 size={13} className="animate-spin" /> Scaricamento…
                            </>
                          ) : item.installed ? (
                            "Installato"
                          ) : item.kind === "wakeword" &&
                            Boolean(sessionState?.wake_word?.model_path) ? (
                            <>
                              <Download size={13} /> Ripara
                            </>
                          ) : (
                            <>
                              <Download size={13} /> Scarica
                            </>
                          )}
                        </button>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </Panel>
  );
}
