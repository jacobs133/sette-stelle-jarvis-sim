"""Provider Voice Activity Detection locale basato su Silero VAD ONNX (CPU, zero PyTorch)."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from typing import Any

from app.errors import JarvisError
from app.voice.base import AudioBuffer, VadFrameResult, VoiceActivityDetector, VoiceComponentHealth
from app.voice.providers.audio_utils import pcm_s16le_to_float32_list

SILERO_FRAME_SAMPLES_16K = 512
SILERO_CONTEXT_SAMPLES_16K = 64
SILERO_FRAME_SAMPLES_8K = 256
SILERO_CONTEXT_SAMPLES_8K = 32


def _is_ort_installed() -> bool:
    return (
        importlib.util.find_spec("onnxruntime") is not None
        and importlib.util.find_spec("numpy") is not None
    )


class SileroVadProvider(VoiceActivityDetector):
    """Esegue Silero VAD ONNX su CPU (1 thread) senza dipendenze PyTorch né VRAM."""

    def __init__(
        self,
        *,
        model_path: Path | None = None,
        threshold: float = 0.5,
    ) -> None:
        self._model_path = model_path
        self._threshold = max(0.05, min(0.95, threshold))
        self._session: Any = None
        self._input_names: set[str] = set()
        self._audio_input_name: str = "input"
        self._state: Any = None
        self._h: Any = None
        self._c: Any = None
        self._context: Any = None
        self._initialized = False
        self._lock = asyncio.Lock()

    @property
    def name(self) -> str:
        return "silero_vad"

    @property
    def initialized(self) -> bool:
        return self._initialized

    def _model_exists(self) -> bool:
        return self._model_path is not None and self._model_path.is_file()

    def _load_sync(self) -> tuple[Any, set[str], str]:
        import onnxruntime as ort

        assert self._model_path is not None
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(self._model_path),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )
        ordered_names = [inp.name for inp in session.get_inputs()]
        names = set(ordered_names)
        audio_input = "input"
        if "input" not in names:
            if "x" in names:
                audio_input = "x"
            else:
                for cand in ordered_names:
                    if cand not in {"sr", "state", "h", "c"}:
                        audio_input = cand
                        break
        return session, names, audio_input

    def _reset_states_sync(self) -> None:
        import numpy as np

        if "state" in self._input_names:
            self._state = np.zeros((2, 1, 128), dtype=np.float32)
        if "h" in self._input_names:
            self._h = np.zeros((2, 1, 64), dtype=np.float32)
        if "c" in self._input_names:
            self._c = np.zeros((2, 1, 64), dtype=np.float32)
        self._context = None

    async def initialize(self) -> None:
        if self._initialized and self._session is not None:
            return
        async with self._lock:
            if self._initialized and self._session is not None:
                return
            if not _is_ort_installed():
                raise JarvisError(
                    "Dipendenza 'onnxruntime' o 'numpy' non installata per Silero VAD.",
                    code="voice_vad_dependency_missing",
                    status_code=503,
                )
            if not self._model_exists():
                raise JarvisError(
                    "Modello Silero VAD (silero_vad.onnx) non presente in locale. "
                    "Scaricalo una volta dalla sezione Voce delle Impostazioni.",
                    code="voice_vad_model_missing",
                    status_code=503,
                )
            self._session, self._input_names, self._audio_input_name = await asyncio.to_thread(
                self._load_sync
            )
            await asyncio.to_thread(self._reset_states_sync)
            self._initialized = True

    async def check_health(self) -> VoiceComponentHealth:
        if not _is_ort_installed():
            return VoiceComponentHealth(
                kind="vad",
                provider=self.name,
                status="unavailable",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message="onnxruntime non è installato per Silero VAD.",
                error_code="voice_vad_dependency_missing",
            )
        if not self._model_exists():
            return VoiceComponentHealth(
                kind="vad",
                provider=self.name,
                status="unconfigured",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message=(
                    "Modello silero_vad.onnx non presente in locale. "
                    "Scaricalo una volta dalle Impostazioni (~2 MB)."
                ),
                error_code="voice_vad_model_missing",
            )
        return VoiceComponentHealth(
            kind="vad",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=self._initialized,
            available=True,
            capabilities=("vad", "local", "cpu"),
            message="Silero VAD ONNX pronto (CPU).",
            error_code=None,
        )

    def _detect_sync(self, samples: list[float], sample_rate: int) -> float:
        import numpy as np

        is_8k = sample_rate == 8000
        frame_size = SILERO_FRAME_SAMPLES_8K if is_8k else SILERO_FRAME_SAMPLES_16K
        # Silero VAD v5/v6 (identificato dall'input 'state') richiede la coda di contesto
        # (64 campioni @ 16 kHz, 32 @ 8 kHz) prepended ad ogni chunk da 512/256 campioni.
        use_context = "state" in self._input_names
        context_size = SILERO_CONTEXT_SAMPLES_8K if is_8k else SILERO_CONTEXT_SAMPLES_16K
        if use_context and (self._context is None or self._context.shape != (1, context_size)):
            self._context = np.zeros((1, context_size), dtype=np.float32)

        if len(samples) < frame_size:
            samples = samples + [0.0] * (frame_size - len(samples))

        sr_tensor = np.array(sample_rate, dtype=np.int64)
        max_prob = 0.0

        for start in range(0, len(samples) - frame_size + 1, frame_size):
            raw_chunk = np.asarray([samples[start : start + frame_size]], dtype=np.float32)
            if use_context:
                chunk = np.concatenate([self._context, raw_chunk], axis=1)
                self._context = chunk[:, -context_size:]
            else:
                chunk = raw_chunk

            feeds: dict[str, Any] = {self._audio_input_name: chunk}
            if "sr" in self._input_names:
                feeds["sr"] = sr_tensor
            if "state" in self._input_names:
                feeds["state"] = self._state
            if "h" in self._input_names:
                feeds["h"] = self._h
            if "c" in self._input_names:
                feeds["c"] = self._c

            outputs = self._session.run(None, feeds)
            prob = float(np.asarray(outputs[0]).reshape(-1)[0])
            if prob > max_prob:
                max_prob = prob

            if "state" in self._input_names and len(outputs) >= 2:
                self._state = outputs[1]
            elif "h" in self._input_names and len(outputs) >= 3:
                self._h = outputs[1]
                self._c = outputs[2]

        return max_prob

    async def detect(self, audio: AudioBuffer) -> VadFrameResult:
        await self.initialize()
        if audio.format.encoding == "pcm_s16le":
            samples = pcm_s16le_to_float32_list(audio.data)
        else:
            import struct

            count = len(audio.data) // 4
            samples = list(struct.unpack(f"<{count}f", audio.data[: count * 4])) if count else []

        if not samples:
            return VadFrameResult(is_speech=False, probability=0.0, provider=self.name)

        prob = await asyncio.to_thread(self._detect_sync, samples, audio.format.sample_rate)
        return VadFrameResult(
            is_speech=prob >= self._threshold,
            probability=prob,
            provider=self.name,
        )

    async def reset(self) -> None:
        if self._initialized and self._session is not None:
            await asyncio.to_thread(self._reset_states_sync)

    async def aclose(self) -> None:
        self._session = None
        self._state = None
        self._h = None
        self._c = None
        self._initialized = False
