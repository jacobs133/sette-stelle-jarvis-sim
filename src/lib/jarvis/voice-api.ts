import { validateEndpoint } from "./contracts";
import { buildBackendAuthHeaders } from "./session";

export interface VoiceComponentHealthDto {
  provider: string;
  status: "disabled" | "unconfigured" | "unavailable" | "initializing" | "ready" | "error";
  configured: boolean;
  initialized: boolean;
  available: boolean;
  capabilities: string[];
  message: string;
  error_code: string | null;
}

export type VoiceModeType = "push_to_talk" | "wake_word" | "continuous";

export interface WakeWordStatusDto {
  provider: string;
  keyword: string;
  display_keyword: string;
  device: string;
  sample_rate?: number | undefined;
  chunk_samples?: number | undefined;
  threshold: number;
  last_score?: number | undefined;
  peak_score?: number | undefined;
  frames_processed?: number | undefined;
  trigger_count?: number | undefined;
  last_detection_at?: string | null | undefined;
  package_installed: boolean;
  model_path: string | null;
  models_dir?: string | null | undefined;
  model_loaded?: boolean | undefined;
  model_labels?: string[] | undefined;
  model_target?: "jarvis_custom" | "hey_jarvis" | "unknown" | undefined;
  matches_standalone_jarvis?: boolean | undefined;
  confirmation_frames?: number | undefined;
  noise_floor_rms?: number | undefined;
  last_audio_rms?: number | undefined;
  last_snr_db?: number | undefined;
  calibration_samples?: number | undefined;
  secondary_verifier_active?: boolean | undefined;
  backbone_present?: boolean | undefined;
  custom_model_active?: boolean | undefined;
  custom_model_hint?: string | undefined;
  verified?: boolean | undefined;
  available: boolean;
  reason: string;
  session?: VoiceSessionStateDto | null | undefined;
}

export interface WakeWordCalibrateDto {
  ok: boolean;
  status: string;
  noise_floor_rms?: number | undefined;
  sample_rms?: number | undefined;
  calibration_samples?: number | undefined;
  message?: string | undefined;
  wake_word?: WakeWordStatusDto | undefined;
}

export interface WakeWordDetectDto {
  detected: boolean;
  keyword: string;
  score: number;
  threshold?: number | undefined;
  provider?: string | undefined;
  reason?: string | undefined;
  blocked_by?: string[] | undefined;
  detail?: string | undefined;
  frames_processed?: number | undefined;
  model_labels?: string[] | undefined;
  audio_rms?: number | undefined;
  snr_db?: number | undefined;
  consecutive_hits?: number | undefined;
  confirmation_frames?: number | undefined;
  verified_by?: string | undefined;
  session?: VoiceSessionStateDto | null | undefined;
}

export interface VoiceSessionStateDto {
  mode: VoiceModeType;
  state: "idle" | "wake_listening" | "active_listening" | "processing" | "speaking" | "muted";
  voice_enabled: boolean;
  mic_enabled: boolean;
  push_to_talk_enabled?: boolean | undefined;
  wake_word_enabled: boolean;
  ptt_always_available: boolean;
  requires_wake_word_now: boolean;
  follow_up_window_s: number;
  follow_up_remaining_s: number;
  turn_count: number;
  last_trigger: string | null;
  wake_word?: WakeWordStatusDto | null | undefined;
}

export interface VoiceHealthDto {
  enabled: boolean;
  status: "disabled" | "unconfigured" | "degraded" | "ready" | "error";
  mode: VoiceModeType;
  language: string;
  device: string;
  sample_rate: number;
  channels: number;
  max_session_seconds: number;
  max_audio_seconds: number;
  capabilities: string[];
  errors: string[];
  stt: VoiceComponentHealthDto;
  tts: VoiceComponentHealthDto;
  vad: VoiceComponentHealthDto;
  checked_at: string;
}

export interface VoiceTranscribeDto {
  text: string;
  provider: string;
  language: string | null;
  duration_ms: number;
  turn_id: string | null;
  speech_detected: boolean;
  vad_probability: number | null;
}

export interface VoiceConfigDto {
  enabled: boolean;
  stt_provider: string;
  tts_provider: string;
  vad_provider: string;
  stt_model: string;
  stt_compute_type: string;
  tts_voice: string;
  tts_speed?: number | undefined;
  tts_volume?: number | undefined;
  language: string;
  device: string;
  mode?: VoiceModeType | undefined;
  vad_threshold: number;
  max_audio_seconds?: number | undefined;
  microphone_device_id?: string | undefined;
  offline_only: boolean;
  installed_voices: string[];
  models_dir: string | null;
  persisted: boolean;
}

export interface VoiceConfigUpdateDto {
  enabled?: boolean | undefined;
  stt_model?: string | undefined;
  tts_voice?: string | undefined;
  tts_speed?: number | undefined;
  tts_volume?: number | undefined;
  language?: string | undefined;
  device?: "cpu" | "cuda" | "auto" | undefined;
  mode?: VoiceModeType | undefined;
  vad_threshold?: number | undefined;
  max_audio_seconds?: number | undefined;
  microphone_device_id?: string | undefined;
  stt_provider?: string | undefined;
  tts_provider?: string | undefined;
  vad_provider?: string | undefined;
}

export interface VoiceModelInfoDto {
  kind: "stt" | "tts" | "vad" | "wakeword";
  name: string;
  label: string;
  size_label: string;
  language: string;
  description: string;
  installed: boolean;
}

export interface VoiceCatalogDto {
  models_dir: string | null;
  models: VoiceModelInfoDto[];
}

export interface VoiceModelInstallDto {
  kind: string;
  name: string;
  installed: boolean;
  message: string;
}

async function readErrorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const payload = (await response.json()) as { error?: unknown };
    if (typeof payload.error === "string" && payload.error.trim()) {
      return payload.error.trim();
    }
  } catch {
    /* Non-JSON body. */
  }
  return fallback;
}

function baseUrl(endpoint: string): string {
  if (!validateEndpoint(endpoint)) {
    throw new Error("Indirizzo backend non valido.");
  }
  return `${endpoint.replace(/\/$/, "")}/api/v1/voice`;
}

export async function fetchVoiceHealth(
  endpoint: string,
  signal?: AbortSignal,
): Promise<VoiceHealthDto> {
  const url = `${baseUrl(endpoint)}/health`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildBackendAuthHeaders(url),
    signal: signal ?? AbortSignal.timeout(5000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Stato vocale non disponibile."));
  }
  return (await response.json()) as VoiceHealthDto;
}

export async function transcribeVoicePcm(
  endpoint: string,
  pcm: ArrayBuffer,
  options: {
    sampleRate: number;
    channels?: number;
    language?: string;
    turnId: string;
    signal: AbortSignal;
  },
): Promise<VoiceTranscribeDto> {
  const params = new URLSearchParams({
    sample_rate: String(options.sampleRate),
    channels: String(options.channels ?? 1),
    language: options.language ?? "it",
    turn_id: options.turnId,
  });
  const url = `${baseUrl(endpoint)}/transcribe?${params.toString()}`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Jarvis-Turn-Id": options.turnId,
      ...buildBackendAuthHeaders(url),
    },
    body: pcm,
    signal: options.signal,
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Trascrizione locale non riuscita."));
  }
  return (await response.json()) as VoiceTranscribeDto;
}

export async function synthesizeVoiceWav(
  endpoint: string,
  options: {
    text: string;
    voice?: string | undefined;
    language?: string | undefined;
    speed?: number | undefined;
    turnId: string;
    signal: AbortSignal;
  },
): Promise<ArrayBuffer> {
  const body: Record<string, string | number> = {
    text: options.text,
    turn_id: options.turnId,
  };
  if (options.voice) body["voice"] = options.voice;
  if (options.language) body["language"] = options.language;
  if (typeof options.speed === "number" && Number.isFinite(options.speed)) {
    body["speed"] = options.speed;
  }

  const url = `${baseUrl(endpoint)}/speak`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Jarvis-Turn-Id": options.turnId,
      ...buildBackendAuthHeaders(url),
    },
    body: JSON.stringify(body),
    signal: options.signal,
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Sintesi vocale locale non riuscita."));
  }
  return response.arrayBuffer();
}

export async function sendVoiceInterrupt(endpoint: string, turnId?: string): Promise<void> {
  try {
    const url = `${baseUrl(endpoint)}/interrupt`;
    await fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...buildBackendAuthHeaders(url),
      },
      body: JSON.stringify({ turn_id: turnId ?? null }),
      signal: AbortSignal.timeout(2000),
      credentials: "omit",
    });
  } catch {
    /* Non bloccare la nuova acquisizione se il backend è occupato. */
  }
}

export async function fetchVoiceConfig(endpoint: string): Promise<VoiceConfigDto> {
  const url = `${baseUrl(endpoint)}/config`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildBackendAuthHeaders(url),
    signal: AbortSignal.timeout(5000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Configurazione vocale non disponibile."));
  }
  return (await response.json()) as VoiceConfigDto;
}

export async function updateVoiceConfig(
  endpoint: string,
  payload: VoiceConfigUpdateDto,
): Promise<VoiceConfigDto> {
  const url = `${baseUrl(endpoint)}/config`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...buildBackendAuthHeaders(url),
    },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(10000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(
      await readErrorMessage(response, "Impossibile salvare la configurazione vocale."),
    );
  }
  return (await response.json()) as VoiceConfigDto;
}

export async function fetchVoiceModels(endpoint: string): Promise<VoiceCatalogDto> {
  const url = `${baseUrl(endpoint)}/models`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildBackendAuthHeaders(url),
    signal: AbortSignal.timeout(5000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Catalogo modelli vocali non disponibile."));
  }
  return (await response.json()) as VoiceCatalogDto;
}

export async function installVoiceModel(
  endpoint: string,
  kind: "stt" | "tts" | "vad" | "wakeword",
  name: string,
): Promise<VoiceModelInstallDto> {
  const url = `${baseUrl(endpoint)}/models/install`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...buildBackendAuthHeaders(url),
    },
    body: JSON.stringify({ kind, name }),
    signal: AbortSignal.timeout(300000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Download del modello locale fallito."));
  }
  return (await response.json()) as VoiceModelInstallDto;
}

export async function fetchVoiceSessionState(endpoint: string): Promise<VoiceSessionStateDto> {
  const url = `${baseUrl(endpoint)}/session/state`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildBackendAuthHeaders(url),
    signal: AbortSignal.timeout(5000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Stato sessione vocale non disponibile."));
  }
  return (await response.json()) as VoiceSessionStateDto;
}

export async function updateVoiceMode(
  endpoint: string,
  payload: {
    mode?: VoiceModeType | undefined;
    voice_enabled?: boolean | undefined;
    mic_enabled?: boolean | undefined;
    push_to_talk_enabled?: boolean | undefined;
    wake_word_enabled?: boolean | undefined;
    follow_up_window_s?: number | undefined;
    wake_word_threshold?: number | undefined;
    wake_word_confirmation_frames?: number | undefined;
    wake_word_noise_floor?: number | undefined;
  },
): Promise<VoiceSessionStateDto> {
  const url = `${baseUrl(endpoint)}/mode`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...buildBackendAuthHeaders(url),
    },
    body: JSON.stringify(payload),
    signal: AbortSignal.timeout(8000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Impossibile cambiare modalità vocale."));
  }
  return (await response.json()) as VoiceSessionStateDto;
}

export async function fetchWakeWordStatus(
  endpoint: string,
  signal?: AbortSignal,
): Promise<WakeWordStatusDto> {
  const url = `${baseUrl(endpoint)}/wakeword/status`;
  const response = await fetch(url, {
    method: "GET",
    headers: buildBackendAuthHeaders(url),
    signal: signal ?? AbortSignal.timeout(5000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Stato wake word non disponibile."));
  }
  return (await response.json()) as WakeWordStatusDto;
}

export async function verifyWakeWordModel(
  endpoint: string,
  signal?: AbortSignal,
): Promise<WakeWordStatusDto> {
  const url = `${baseUrl(endpoint)}/wakeword/verify`;
  const response = await fetch(url, {
    method: "POST",
    headers: buildBackendAuthHeaders(url),
    signal: signal ?? AbortSignal.timeout(15000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Verifica modello wake word non riuscita."));
  }
  return (await response.json()) as WakeWordStatusDto;
}

export async function calibrateWakeWordNoise(
  endpoint: string,
  pcm?: ArrayBuffer,
  options?: { reset?: boolean | undefined; signal?: AbortSignal | undefined },
): Promise<WakeWordCalibrateDto> {
  const qs = options?.reset ? "?reset=true" : "";
  const url = `${baseUrl(endpoint)}/wakeword/calibrate${qs}`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      ...(options?.reset ? {} : { "Content-Type": "application/octet-stream" }),
      ...buildBackendAuthHeaders(url),
    },
    ...(options?.reset ? {} : { body: pcm ?? new ArrayBuffer(0) }),
    signal: options?.signal ?? AbortSignal.timeout(10000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Calibrazione rumore ambiente non riuscita."));
  }
  return (await response.json()) as WakeWordCalibrateDto;
}

export async function detectWakeWordChunk(
  endpoint: string,
  pcm: ArrayBuffer,
  sampleRate = 16000,
  signal?: AbortSignal,
): Promise<WakeWordDetectDto> {
  const url = `${baseUrl(endpoint)}/wakeword/detect?sample_rate=${encodeURIComponent(String(sampleRate))}`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      ...buildBackendAuthHeaders(url),
    },
    body: pcm,
    signal: signal ?? AbortSignal.timeout(3000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Errore rilevamento wake word."));
  }
  return (await response.json()) as WakeWordDetectDto;
}

export async function advanceVoiceSessionTurn(
  endpoint: string,
  event:
    | "ptt_start"
    | "ptt_end"
    | "speech_end"
    | "start_speaking"
    | "barge_in"
    | "finish_speaking"
    | "idle_tick"
    | "reset",
): Promise<VoiceSessionStateDto> {
  const url = `${baseUrl(endpoint)}/session/turn`;
  const response = await fetch(url, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...buildBackendAuthHeaders(url),
    },
    body: JSON.stringify({ event }),
    signal: AbortSignal.timeout(3000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Errore aggiornamento turno vocale."));
  }
  return (await response.json()) as VoiceSessionStateDto;
}
