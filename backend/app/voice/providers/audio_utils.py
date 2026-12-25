"""Helper puri in memoria per conversione PCM/WAV (nessuna scrittura su disco)."""

from __future__ import annotations

import io
import struct
import wave

from app.voice.base import AudioBuffer, AudioFormat


def pcm_s16le_to_float32_list(data: bytes) -> list[float]:
    """Converte bytes PCM signed 16-bit LE in lista di campioni float [-1.0, 1.0]."""
    sample_count = len(data) // 2
    if sample_count <= 0:
        return []
    aligned = data[: sample_count * 2]
    ints = struct.unpack(f"<{sample_count}h", aligned)
    return [sample / 32768.0 for sample in ints]


def pcm_to_wav_bytes(audio: AudioBuffer) -> bytes:
    """Incapsula un AudioBuffer PCM signed 16-bit in un container WAV in memoria."""
    pcm = audio.data
    if audio.format.encoding == "pcm_f32le":
        sample_count = len(pcm) // 4
        floats = struct.unpack(f"<{sample_count}f", pcm[: sample_count * 4])
        clamped = [max(-32768, min(32767, int(sample * 32767.0))) for sample in floats]
        pcm = struct.pack(f"<{sample_count}h", *clamped)

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wav_file:
        wav_file.setnchannels(audio.format.channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(audio.format.sample_rate)
        wav_file.writeframes(pcm)
    return buf.getvalue()


def ensure_pcm_s16le(data: bytes, fmt: AudioFormat) -> bytes:
    """Restituisce bytes PCM signed 16-bit LE allineati ai campioni."""
    if fmt.encoding == "pcm_s16le":
        trimmed = len(data) - (len(data) % 2)
        return data[:trimmed]
    sample_count = len(data) // 4
    if sample_count <= 0:
        return b""
    floats = struct.unpack(f"<{sample_count}f", data[: sample_count * 4])
    clamped = [max(-32768, min(32767, int(sample * 32767.0))) for sample in floats]
    return struct.pack(f"<{sample_count}h", *clamped)


def rms_energy(data: bytes, encoding: str = "pcm_s16le") -> float:
    """Calcola l'energia RMS normalizzata [0.0, 1.0] di un buffer PCM."""
    if encoding == "pcm_s16le":
        samples = pcm_s16le_to_float32_list(data)
    else:
        count = len(data) // 4
        if count <= 0:
            return 0.0
        samples = list(struct.unpack(f"<{count}f", data[: count * 4]))
    if not samples:
        return 0.0
    total = sum(s * s for s in samples)
    return (total / len(samples)) ** 0.5
