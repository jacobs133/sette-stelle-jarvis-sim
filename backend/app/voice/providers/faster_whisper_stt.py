"""Provider Speech-to-Text locale basato su faster-whisper (CPU int8 di default)."""

from __future__ import annotations

import asyncio
import importlib.util
import time
from pathlib import Path
from typing import Any

from app.errors import JarvisError
from app.voice.base import (
    SpeechToTextProvider,
    TranscriptionRequest,
    TranscriptionResult,
    VoiceComponentHealth,
)
from app.voice.providers.audio_utils import ensure_pcm_s16le


def _is_faster_whisper_installed() -> bool:
    return (
        importlib.util.find_spec("faster_whisper") is not None
        and importlib.util.find_spec("numpy") is not None
    )


def _resolve_local_model_path(model_name: str, models_dir: Path | None) -> Path | None:
    explicit = Path(model_name)
    if explicit.is_dir() and (explicit / "model.bin").is_file():
        return explicit
    if models_dir is None:
        return None
    direct = models_dir / model_name
    if direct.is_dir() and (direct / "model.bin").is_file():
        return direct
    # Compatibilità con struttura cache HuggingFace locale.
    hf_candidates = list(models_dir.glob(f"models--*faster-whisper-{model_name}*/snapshots/*"))
    for candidate in hf_candidates:
        if (candidate / "model.bin").is_file():
            return candidate
    return None


class FasterWhisperSttProvider(SpeechToTextProvider):
    """Trascrizione locale in memoria con esecuzione CPU int8 (zero VRAM sottratta a Qwen)."""

    def __init__(
        self,
        *,
        model_name: str = "small",
        device: str = "cpu",
        compute_type: str = "int8",
        cpu_threads: int = 0,
        language: str = "it",
        models_dir: Path | None = None,
        offline_only: bool = True,
    ) -> None:
        self._model_name = model_name.strip() or "small"
        self._device = "cpu" if device == "auto" else device
        self._compute_type = compute_type
        self._cpu_threads = max(0, cpu_threads)
        self._language = language.strip().lower() or "it"
        self._models_dir = models_dir
        self._offline_only = offline_only
        self._model: Any = None
        self._initialized = False
        self._load_lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return "faster_whisper"

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def model_name(self) -> str:
        return self._model_name

    def _find_model_source(self) -> str | None:
        local = _resolve_local_model_path(self._model_name, self._models_dir)
        if local is not None:
            return str(local)
        if self._offline_only:
            return None
        return self._model_name

    def _load_model_sync(self) -> Any:
        from faster_whisper import WhisperModel

        source = self._find_model_source()
        if source is None:
            raise JarvisError(
                f"Modello Whisper '{self._model_name}' non installato in locale. "
                "Scaricalo una volta dalla sezione Voce delle Impostazioni.",
                code="voice_stt_model_missing",
                status_code=503,
            )

        kwargs: dict[str, Any] = {
            "device": self._device,
            "compute_type": self._compute_type,
            "local_files_only": self._offline_only,
        }
        if self._cpu_threads > 0:
            kwargs["cpu_threads"] = self._cpu_threads
        if self._models_dir is not None:
            self._models_dir.mkdir(parents=True, exist_ok=True)
            kwargs["download_root"] = str(self._models_dir)
        return WhisperModel(source, **kwargs)

    async def initialize(self) -> None:
        if self._initialized and self._model is not None:
            return
        async with self._load_lock:
            if self._initialized and self._model is not None:
                return
            if not _is_faster_whisper_installed():
                raise JarvisError(
                    "Dipendenza 'faster-whisper' o 'numpy' non installata nell'ambiente backend.",
                    code="voice_stt_dependency_missing",
                    status_code=503,
                )
            self._model = await asyncio.to_thread(self._load_model_sync)
            self._initialized = True

    async def check_health(self) -> VoiceComponentHealth:
        if not _is_faster_whisper_installed():
            return VoiceComponentHealth(
                kind="stt",
                provider=self.name,
                status="unavailable",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message="faster-whisper non è installato in questo ambiente backend.",
                error_code="voice_stt_dependency_missing",
            )

        local = _resolve_local_model_path(self._model_name, self._models_dir)
        if local is None and self._offline_only:
            return VoiceComponentHealth(
                kind="stt",
                provider=self.name,
                status="unconfigured",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message=(
                    f"Modello faster-whisper '{self._model_name}' non presente in locale. "
                    "Scaricalo una volta dalle Impostazioni per usarlo offline."
                ),
                error_code="voice_stt_model_missing",
            )

        return VoiceComponentHealth(
            kind="stt",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=self._initialized,
            available=True,
            capabilities=("stt", "local", self._device),
            message=f"faster-whisper pronto ({self._model_name}, {self._device}/{self._compute_type}).",
            error_code=None,
        )

    def _transcribe_sync(self, audio_bytes: bytes, language: str) -> tuple[str, str]:
        import numpy as np

        samples = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return "", language
        # Normalizzazione delicata per microfoni Windows a basso guadagno (senza amplificare rumore di fondo).
        peak = float(np.max(np.abs(samples)))
        if 0.005 < peak < 0.5:
            gain = min(8.0, 0.7 / peak)
            samples = np.clip(samples * gain, -1.0, 1.0)
        segments, info = self._model.transcribe(
            samples,
            language=language,
            task="transcribe",
            beam_size=1,
            vad_filter=False,
            condition_on_previous_text=False,
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text and seg.text.strip())
        detected = getattr(info, "language", language) or language
        return text.strip(), detected

    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        await self.initialize()
        if request.audio.format.sample_rate != 16000:
            raise JarvisError(
                "faster-whisper richiede audio mono a 16000 Hz.",
                code="voice_invalid_sample_rate",
                status_code=400,
            )
        pcm = ensure_pcm_s16le(request.audio.data, request.audio.format)
        if not pcm:
            return TranscriptionResult(
                text="",
                provider=self.name,
                language=request.language or self._language,
                duration_ms=0,
            )

        language = (request.language or self._language).strip().lower() or "it"
        started = time.perf_counter()
        text, detected = await asyncio.to_thread(self._transcribe_sync, pcm, language)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return TranscriptionResult(
            text=text,
            provider=self.name,
            language=detected,
            duration_ms=elapsed_ms,
        )

    async def aclose(self) -> None:
        self._model = None
        self._initialized = False
