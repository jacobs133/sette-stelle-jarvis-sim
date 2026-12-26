import { validateEndpoint } from "./contracts";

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

export interface VoiceHealthDto {
  enabled: boolean;
  status: "disabled" | "unconfigured" | "degraded" | "ready" | "error";
  mode: "push_to_talk" | "continuous";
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
  mode?: "push_to_talk" | "continuous" | undefined;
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
  mode?: "push_to_talk" | "continuous" | undefined;
  vad_threshold?: number | undefined;
  max_audio_seconds?: number | undefined;
  microphone_device_id?: string | undefined;
  stt_provider?: string | undefined;
  tts_provider?: string | undefined;
  vad_provider?: string | undefined;
}

export interface VoiceModelInfoDto {
  kind: "stt" | "tts" | "vad";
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
  const response = await fetch(`${baseUrl(endpoint)}/health`, {
    method: "GET",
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
  const response = await fetch(`${baseUrl(endpoint)}/transcribe?${params.toString()}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/octet-stream",
      "X-Jarvis-Turn-Id": options.turnId,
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

  const response = await fetch(`${baseUrl(endpoint)}/speak`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Jarvis-Turn-Id": options.turnId,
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
    await fetch(`${baseUrl(endpoint)}/interrupt`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ turn_id: turnId ?? null }),
      signal: AbortSignal.timeout(2000),
      credentials: "omit",
    });
  } catch {
    /* Non bloccare la nuova acquisizione se il backend è occupato. */
  }
}

export async function fetchVoiceConfig(endpoint: string): Promise<VoiceConfigDto> {
  const response = await fetch(`${baseUrl(endpoint)}/config`, {
    method: "GET",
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
  const response = await fetch(`${baseUrl(endpoint)}/config`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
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
  const response = await fetch(`${baseUrl(endpoint)}/models`, {
    method: "GET",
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
  kind: "stt" | "tts" | "vad",
  name: string,
): Promise<VoiceModelInstallDto> {
  const response = await fetch(`${baseUrl(endpoint)}/models/install`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, name }),
    signal: AbortSignal.timeout(300000),
    credentials: "omit",
  });
  if (!response.ok) {
    throw new Error(await readErrorMessage(response, "Download del modello locale fallito."));
  }
  return (await response.json()) as VoiceModelInstallDto;
}
