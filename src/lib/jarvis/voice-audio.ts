/**
 * Pipeline audio locale basata su Web Audio API (nessuna dipendenza npm esterna,
 * nessun file salvato su disco, cancellazione immediata basata su epoch).
 */

export const TARGET_SAMPLE_RATE = 16000;
export const MAX_RECORDING_SECONDS = 30;

/** Rimuove sintassi Markdown e blocchi di codice per una lettura TTS naturale in italiano. */
export function stripMarkdownForSpeech(raw: string): string {
  return raw
    .replace(/```[\s\S]*?```/g, " Ho inserito un blocco di codice nella risposta. ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^>\s+/gm, "")
    .replace(/^\s*[-*+]\s+/gm, "")
    .replace(/(\*\*|__|\*|_|~~)/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

/**
 * Segmenta progressivamente lo stream testuale dell'LLM in frasi naturali
 * per avviare la sintesi TTS appena termina la prima frase.
 */
export class SentenceStreamSplitter {
  private buffer = "";
  private inCodeFence = false;
  private codeAnnounced = false;
  private readonly minChars = 18;
  private readonly maxChars = 240;

  push(chunk: string): string[] {
    if (!chunk) return [];
    const out: string[] = [];
    this.buffer += chunk;

    while (this.buffer.length > 0) {
      const fenceIdx = this.buffer.indexOf("```");
      if (fenceIdx !== -1) {
        if (!this.inCodeFence) {
          const before = this.buffer.slice(0, fenceIdx);
          if (before.trim()) {
            const clean = stripMarkdownForSpeech(before);
            if (clean) out.push(clean);
          }
          this.inCodeFence = true;
          this.codeAnnounced = false;
          this.buffer = this.buffer.slice(fenceIdx + 3);
          continue;
        }
        if (!this.codeAnnounced) {
          out.push("Ho inserito un blocco di codice nella risposta.");
          this.codeAnnounced = true;
        }
        this.inCodeFence = false;
        this.buffer = this.buffer.slice(fenceIdx + 3);
        continue;
      }

      if (this.inCodeFence) {
        // Mantiene soltanto una coda minima per rilevare il tag di chiusura ```
        if (this.buffer.length > 4) {
          this.buffer = this.buffer.slice(-4);
        }
        break;
      }

      const boundary = this.findBoundary(this.buffer);
      if (boundary === -1) break;

      const rawSentence = this.buffer.slice(0, boundary);
      this.buffer = this.buffer.slice(boundary);
      const clean = stripMarkdownForSpeech(rawSentence);
      if (clean) out.push(clean);
    }

    return out;
  }

  flush(): string[] {
    const remaining = this.buffer;
    this.buffer = "";
    if (this.inCodeFence) {
      this.inCodeFence = false;
      return this.codeAnnounced ? [] : ["Ho inserito un blocco di codice nella risposta."];
    }
    const clean = stripMarkdownForSpeech(remaining);
    return clean ? [clean] : [];
  }

  reset(): void {
    this.buffer = "";
    this.inCodeFence = false;
    this.codeAnnounced = false;
  }

  private findBoundary(text: string): number {
    for (let i = 0; i < text.length; i += 1) {
      const ch = text[i];
      const next = text[i + 1] ?? "";
      if (i + 1 < this.minChars) continue;
      if (ch === "\n") return i + 1;
      if (
        (ch === "." || ch === "!" || ch === "?" || ch === ";") &&
        (next === " " || next === "\n")
      ) {
        return i + 1;
      }
      if (ch === ":" && i >= 40 && (next === " " || next === "\n")) {
        return i + 1;
      }
    }
    if (text.length >= this.maxChars) {
      const splitAt = text.lastIndexOf(" ", this.maxChars);
      return splitAt > 40 ? splitAt + 1 : this.maxChars;
    }
    return -1;
  }
}

/** Concatena chunk Float32, ricampiona a 16 kHz mono e converte in PCM signed 16-bit LE. */
export function downsampleTo16kPcmS16Le(
  chunks: Float32Array[],
  sourceSampleRate: number,
  targetSampleRate = TARGET_SAMPLE_RATE,
): ArrayBuffer {
  const totalLength = chunks.reduce((sum, arr) => sum + arr.length, 0);
  if (totalLength === 0) return new ArrayBuffer(0);

  const merged = new Float32Array(totalLength);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.length;
  }

  const ratio = sourceSampleRate / targetSampleRate;
  const outputLength = Math.max(1, Math.floor(merged.length / ratio));
  const buffer = new ArrayBuffer(outputLength * 2);
  const view = new DataView(buffer);

  for (let i = 0; i < outputLength; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.min(merged.length, Math.max(start + 1, Math.floor((i + 1) * ratio)));
    let acc = 0;
    for (let j = start; j < end; j += 1) {
      acc += merged[j] ?? 0;
    }
    const sample = Math.max(-1, Math.min(1, acc / (end - start)));
    const intSample = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
    view.setInt16(i * 2, Math.round(intSample), true);
  }

  return buffer;
}

export interface RecordedAudio {
  pcm: ArrayBuffer;
  sampleRate: number;
  durationSeconds: number;
  peakLevel: number;
}

export interface RecorderSilenceOptions {
  /** Chiamato quando l'utente ha parlato e poi rimane in silenzio oltre ``silenceMs``. */
  onSilenceEnd?: (() => void) | undefined;
  /** Chiamato se non viene rilevato alcun parlato entro ``maxWaitNoSpeechMs``. */
  onNoSpeechTimeout?: (() => void) | undefined;
  /** Durata del silenzio di fine turno (ms). */
  silenceMs?: number | undefined;
  /** Soglia RMS normalizzata (0..1) per considerare presente voce umana. */
  speechThreshold?: number | undefined;
  /** Attesa massima iniziale senza parlato (ms) per chiudere la finestra di follow-up. */
  maxWaitNoSpeechMs?: number | undefined;
}

/** Acquisizione microfono in memoria con livello audio live e pulizia garantita. */
export class VoiceRecorder {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private chunks: Float32Array[] = [];
  private sampleRate = TARGET_SAMPLE_RATE;
  private peakLevel = 0;
  private maxTimer: ReturnType<typeof setTimeout> | null = null;
  private active = false;

  get isRecording(): boolean {
    return this.active;
  }

  async start(
    onLevel?: (level: number) => void,
    onMaxDuration?: () => void,
    maxSeconds = MAX_RECORDING_SECONDS,
    deviceId?: string,
    silenceOptions?: RecorderSilenceOptions,
  ): Promise<void> {
    if (this.active) return;
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Microfono non disponibile o accesso bloccato dal sistema.");
    }

    const audioConstraints: MediaTrackConstraints = {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    };
    const cleanedDeviceId = deviceId?.trim();
    if (cleanedDeviceId) {
      audioConstraints.deviceId = { ideal: cleanedDeviceId };
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: audioConstraints,
      });
    } catch (err) {
      const name = err instanceof DOMException ? err.name : (err as { name?: string })?.name;
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        throw new Error(
          "Permesso microfono negato. Autorizza l'accesso nelle impostazioni di Windows/browser (la preferenza salvata resta intatta).",
        );
      }
      if (
        cleanedDeviceId &&
        (name === "NotFoundError" ||
          name === "OverconstrainedError" ||
          name === "DevicesNotFoundError")
      ) {
        // Fallback temporaneo al microfono di sistema senza cancellare il dispositivo salvato dall'utente.
        const fallbackConstraints: MediaTrackConstraints = {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        };
        stream = await navigator.mediaDevices.getUserMedia({ audio: fallbackConstraints });
      } else {
        throw err;
      }
    }

    const AudioCtx = window.AudioContext;
    const context = new AudioCtx();
    if (context.state === "suspended") {
      await context.resume();
    }

    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(4096, 1, 1);
    const silentGain = context.createGain();
    silentGain.gain.value = 0;

    this.chunks = [];
    this.peakLevel = 0;
    this.sampleRate = context.sampleRate;

    const speechThreshold = silenceOptions?.speechThreshold ?? 0.06;
    const silenceMs = silenceOptions?.silenceMs ?? 1200;
    const maxWaitNoSpeechMs = silenceOptions?.maxWaitNoSpeechMs ?? 0;
    const startedAt = Date.now();
    let speechSeen = false;
    let lastSpeechAt = startedAt;
    let autoStopped = false;

    processor.onaudioprocess = (event: AudioProcessingEvent) => {
      if (!this.active || autoStopped) return;
      const channel = event.inputBuffer.getChannelData(0);
      const copy = new Float32Array(channel.length);
      copy.set(channel);
      this.chunks.push(copy);

      let sum = 0;
      let peak = 0;
      for (let i = 0; i < copy.length; i += 1) {
        const s = copy[i] ?? 0;
        const abs = s < 0 ? -s : s;
        if (abs > peak) peak = abs;
        sum += s * s;
      }
      if (peak > this.peakLevel) this.peakLevel = peak;

      const rms = Math.sqrt(sum / Math.max(1, copy.length));
      const level = Math.min(1, rms * 4.5);
      if (onLevel) {
        onLevel(level);
      }

      if (silenceOptions?.onSilenceEnd || silenceOptions?.onNoSpeechTimeout) {
        const now = Date.now();
        if (level >= speechThreshold) {
          speechSeen = true;
          lastSpeechAt = now;
        } else if (speechSeen && silenceOptions.onSilenceEnd && now - lastSpeechAt >= silenceMs) {
          autoStopped = true;
          silenceOptions.onSilenceEnd();
        } else if (
          !speechSeen &&
          maxWaitNoSpeechMs > 0 &&
          silenceOptions.onNoSpeechTimeout &&
          now - startedAt >= maxWaitNoSpeechMs
        ) {
          autoStopped = true;
          silenceOptions.onNoSpeechTimeout();
        }
      }
    };

    source.connect(processor);
    processor.connect(silentGain);
    silentGain.connect(context.destination);

    this.stream = stream;
    this.context = context;
    this.source = source;
    this.processor = processor;
    this.silentGain = silentGain;
    this.active = true;

    this.maxTimer = setTimeout(() => {
      if (this.active) onMaxDuration?.();
    }, maxSeconds * 1000);
  }

  async stop(): Promise<RecordedAudio> {
    const captured = this.chunks;
    const rate = this.sampleRate;
    const peakLevel = this.peakLevel;
    await this.cleanup();
    const pcm = downsampleTo16kPcmS16Le(captured, rate, TARGET_SAMPLE_RATE);
    const durationSeconds = pcm.byteLength / (TARGET_SAMPLE_RATE * 2);
    return { pcm, sampleRate: TARGET_SAMPLE_RATE, durationSeconds, peakLevel };
  }

  async cancel(): Promise<void> {
    this.chunks = [];
    this.peakLevel = 0;
    await this.cleanup();
  }

  private async cleanup(): Promise<void> {
    this.active = false;
    if (this.maxTimer) {
      clearTimeout(this.maxTimer);
      this.maxTimer = null;
    }
    try {
      this.processor?.disconnect();
      this.source?.disconnect();
      this.silentGain?.disconnect();
    } catch {
      /* Already disconnected. */
    }
    if (this.processor) this.processor.onaudioprocess = null;
    this.processor = null;
    this.source = null;
    this.silentGain = null;

    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        track.stop();
      }
      this.stream = null;
    }
    if (this.context) {
      const ctx = this.context;
      this.context = null;
      try {
        await ctx.close();
      } catch {
        /* Ignore close errors on already-closed context. */
      }
    }
  }
}

/**
 * Player Web Audio progressivo con coda gapless e interruzione istantanea
 * garantita tramite epoch: nessun chunk obsoleto può ripartire dopo stopAll().
 */
export class ProgressiveAudioPlayer {
  private context: AudioContext | null = null;
  private gainNode: GainNode | null = null;
  private volume = 1.0;
  private sources = new Set<AudioBufferSourceNode>();
  private nextStartTime = 0;
  private epoch = 0;
  private onActiveChange: ((playing: boolean) => void) | undefined;

  constructor(onActiveChange?: (playing: boolean) => void) {
    this.onActiveChange = onActiveChange;
  }

  get currentEpoch(): number {
    return this.epoch;
  }

  get isPlaying(): boolean {
    return this.sources.size > 0;
  }

  setVolume(value: number): void {
    const clamped = Math.max(0, Math.min(1, Number.isFinite(value) ? value : 1));
    this.volume = clamped;
    if (this.gainNode) {
      this.gainNode.gain.value = clamped;
    }
  }

  private ensureContext(): AudioContext {
    if (!this.context || this.context.state === "closed") {
      this.context = new window.AudioContext();
      this.gainNode = this.context.createGain();
      this.gainNode.gain.value = this.volume;
      this.gainNode.connect(this.context.destination);
    } else if (!this.gainNode) {
      this.gainNode = this.context.createGain();
      this.gainNode.gain.value = this.volume;
      this.gainNode.connect(this.context.destination);
    }
    if (this.context.state === "suspended") {
      void this.context.resume();
    }
    return this.context;
  }

  async enqueueWav(wavBytes: ArrayBuffer, expectedEpoch: number): Promise<boolean> {
    if (expectedEpoch !== this.epoch || wavBytes.byteLength === 0) return false;
    const ctx = this.ensureContext();
    // Copia difensiva perché decodeAudioData trasferisce la ownership del buffer.
    const bufferCopy = wavBytes.slice(0);
    const decoded = await ctx.decodeAudioData(bufferCopy);
    if (expectedEpoch !== this.epoch) return false;

    const source = ctx.createBufferSource();
    source.buffer = decoded;
    source.connect(this.gainNode ?? ctx.destination);

    const startAt = Math.max(ctx.currentTime + 0.02, this.nextStartTime);
    this.nextStartTime = startAt + decoded.duration;
    this.sources.add(source);
    if (this.sources.size === 1) {
      this.onActiveChange?.(true);
    }

    source.onended = () => {
      source.disconnect();
      this.sources.delete(source);
      if (this.sources.size === 0 && expectedEpoch === this.epoch) {
        this.nextStartTime = 0;
        this.onActiveChange?.(false);
      }
    };

    source.start(startAt);
    return true;
  }

  /** Svuota coda e ferma immediatamente ogni nodo audio pianificato. */
  stopAll(): number {
    this.epoch += 1;
    for (const source of this.sources) {
      source.onended = null;
      try {
        source.stop(0);
      } catch {
        /* Source already finished. */
      }
      try {
        source.disconnect();
      } catch {
        /* Already disconnected. */
      }
    }
    this.sources.clear();
    this.nextStartTime = 0;
    this.onActiveChange?.(false);
    return this.epoch;
  }

  async dispose(): Promise<void> {
    this.stopAll();
    if (this.context) {
      const ctx = this.context;
      this.context = null;
      this.gainNode = null;
      try {
        await ctx.close();
      } catch {
        /* Already closed. */
      }
    }
  }
}

export interface WakeWordChunkMeta {
  level: number;
  audioRms: number;
  sourceSampleRate: number;
  deviceLabel: string;
}

/**
 * Ascoltatore leggero in memoria per la Wake Word locale «Jarvis»:
 * campiona il microfono, ricampiona in modo continuo (fase preservata) a 16 kHz mono PCM s16le
 * con filtro passa-basso anti-aliasing e interpolazione lineare, ed emette chunk regolari.
 * Nessun audio viene salvato su disco e le tracce vengono rilasciate su stop().
 */
export class WakeWordListener {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private processor: ScriptProcessorNode | null = null;
  private silentGain: GainNode | null = null;
  private pending: Float32Array[] = [];
  private pendingSamples = 0;
  private resampleCarry: Float32Array = new Float32Array(0);
  private resamplePos = 0;
  private prevLowpassSample = 0;
  private active = false;
  private _sampleRate = TARGET_SAMPLE_RATE;
  private _deviceLabel = "";

  get isListening(): boolean {
    return this.active;
  }

  get activeSampleRate(): number {
    return this._sampleRate;
  }

  get activeDeviceLabel(): string {
    return this._deviceLabel;
  }

  private resampleContinuous(input: Float32Array, sourceRate: number): ArrayBuffer {
    const ratio = sourceRate / TARGET_SAMPLE_RATE;
    const total = this.resampleCarry.length + input.length;
    const merged = new Float32Array(total);
    merged.set(this.resampleCarry, 0);

    // Filtro anti-aliasing passa-basso a 2 tap (solo durante downsampling) prima dell'interpolazione lineare.
    if (ratio > 1.05) {
      let prev = this.prevLowpassSample;
      for (let i = 0; i < input.length; i += 1) {
        const cur = input[i] ?? 0;
        const filtered = 0.5 * (prev + cur);
        merged[this.resampleCarry.length + i] = filtered;
        prev = cur;
      }
      this.prevLowpassSample = prev;
    } else {
      merged.set(input, this.resampleCarry.length);
      if (input.length > 0) {
        this.prevLowpassSample = input[input.length - 1] ?? 0;
      }
    }

    const outSamples: number[] = [];
    let pos = this.resamplePos;
    while (pos + 1 < merged.length) {
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = merged[idx] ?? 0;
      const s1 = merged[idx + 1] ?? s0;
      const interp = s0 + (s1 - s0) * frac;
      outSamples.push(Math.max(-1, Math.min(1, interp)));
      pos += ratio;
    }

    const consume = Math.max(0, Math.floor(pos));
    this.resampleCarry = merged.slice(consume);
    this.resamplePos = pos - consume;

    const buffer = new ArrayBuffer(outSamples.length * 2);
    const view = new DataView(buffer);
    for (let i = 0; i < outSamples.length; i += 1) {
      const sample = outSamples[i] ?? 0;
      const intSample = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
      view.setInt16(i * 2, Math.round(intSample), true);
    }
    return buffer;
  }

  async start(
    onChunk: (pcm: ArrayBuffer, level: number, meta?: WakeWordChunkMeta) => void,
    options?: { deviceId?: string | undefined; chunkMs?: number | undefined },
  ): Promise<void> {
    if (this.active) return;
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Microfono non disponibile o accesso bloccato dal sistema.");
    }

    const cleanedDeviceId = options?.deviceId?.trim();
    const preferredConstraints: MediaTrackConstraints = {
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: false,
    };
    if (cleanedDeviceId) {
      preferredConstraints.deviceId = { ideal: cleanedDeviceId };
    }

    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: preferredConstraints });
    } catch (err) {
      const name = err instanceof DOMException ? err.name : (err as { name?: string })?.name;
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        throw new Error(
          "Permesso microfono negato. Autorizza l'accesso nelle impostazioni di Windows/browser (la preferenza salvata resta intatta).",
        );
      }
      // Se il dispositivo salvato è temporaneamente scollegato, usa temporaneamente il default di sistema
      // senza cancellare la preferenza persistita dall'utente.
      stream = await navigator.mediaDevices.getUserMedia({
        audio: true,
      });
    }

    const track = stream.getAudioTracks()[0];
    this._deviceLabel = track?.label?.trim() || "Microfono predefinito di sistema";

    const AudioCtx = window.AudioContext;
    const context = new AudioCtx();
    if (context.state === "suspended") {
      await context.resume();
    }

    const sampleRate = context.sampleRate;
    this._sampleRate = sampleRate;
    const chunkMs = Math.max(160, Math.min(800, options?.chunkMs ?? 240));
    const targetInputSamples = Math.max(1024, Math.floor((sampleRate * chunkMs) / 1000));

    const source = context.createMediaStreamSource(stream);
    const processor = context.createScriptProcessor(2048, 1, 1);
    const silentGain = context.createGain();
    silentGain.gain.value = 0;

    this.pending = [];
    this.pendingSamples = 0;
    this.resampleCarry = new Float32Array(0);
    this.resamplePos = 0;
    this.prevLowpassSample = 0;

    processor.onaudioprocess = (event: AudioProcessingEvent) => {
      if (!this.active) return;
      const channel = event.inputBuffer.getChannelData(0);
      const copy = new Float32Array(channel.length);
      copy.set(channel);
      this.pending.push(copy);
      this.pendingSamples += copy.length;

      if (this.pendingSamples < targetInputSamples) return;

      const batch = this.pending;
      this.pending = [];
      this.pendingSamples = 0;

      let totalLen = 0;
      let sum = 0;
      for (const arr of batch) {
        totalLen += arr.length;
        for (let i = 0; i < arr.length; i += 1) {
          const s = arr[i] ?? 0;
          sum += s * s;
        }
      }
      const merged = new Float32Array(totalLen);
      let off = 0;
      for (const arr of batch) {
        merged.set(arr, off);
        off += arr.length;
      }

      const audioRms = Math.sqrt(sum / Math.max(1, totalLen));
      const level = Math.min(1, audioRms * 4.5);
      const pcm = this.resampleContinuous(merged, sampleRate);
      if (pcm.byteLength >= 640) {
        onChunk(pcm, level, {
          level,
          audioRms,
          sourceSampleRate: sampleRate,
          deviceLabel: this._deviceLabel,
        });
      }
    };

    source.connect(processor);
    processor.connect(silentGain);
    silentGain.connect(context.destination);

    this.stream = stream;
    this.context = context;
    this.source = source;
    this.processor = processor;
    this.silentGain = silentGain;
    this.active = true;
  }

  async stop(): Promise<void> {
    this.active = false;
    this.pending = [];
    this.pendingSamples = 0;
    this.resampleCarry = new Float32Array(0);
    this.resamplePos = 0;
    this.prevLowpassSample = 0;
    try {
      this.processor?.disconnect();
      this.source?.disconnect();
      this.silentGain?.disconnect();
    } catch {
      /* Already disconnected. */
    }
    if (this.processor) this.processor.onaudioprocess = null;
    this.processor = null;
    this.source = null;
    this.silentGain = null;

    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        track.stop();
      }
      this.stream = null;
    }
    if (this.context) {
      const ctx = this.context;
      this.context = null;
      try {
        await ctx.close();
      } catch {
        /* Already closed. */
      }
    }
  }
}
