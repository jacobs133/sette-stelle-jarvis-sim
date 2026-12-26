"""Provider Text-to-Speech locale basato su Piper (CPU, interrompibile)."""

from __future__ import annotations

import asyncio
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import time
import wave
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.errors import JarvisError
from app.voice.base import (
    AudioBuffer,
    AudioFormat,
    SpeechSynthesisRequest,
    SpeechSynthesisResult,
    TextToSpeechProvider,
    VoiceComponentHealth,
)

_VOICE_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$")


def _validate_voice_name(voice: str) -> str:
    cleaned = voice.strip()
    if cleaned.endswith(".onnx"):
        cleaned = cleaned[:-5]
    if not cleaned or ".." in cleaned or not _VOICE_ID_PATTERN.fullmatch(cleaned):
        raise JarvisError(
            "Nome voce Piper non valido.",
            code="voice_tts_invalid_voice",
            status_code=400,
        )
    return cleaned


def _detect_python_piper_module() -> str | None:
    if importlib.util.find_spec("piper_tts") is not None:
        return "piper_tts"
    if importlib.util.find_spec("piper") is not None:
        return "piper"
    return None


def _find_standalone_piper_bin(explicit_bin: str | None, models_dir: Path | None) -> Path | None:
    if explicit_bin:
        candidate = Path(explicit_bin.strip())
        if candidate.is_file():
            return candidate
    if models_dir is not None:
        for rel in ("piper.exe", "bin/piper.exe", "piper", "bin/piper"):
            candidate = models_dir / rel
            if candidate.is_file():
                return candidate
    which_hit = shutil.which("piper.exe") or shutil.which("piper")
    if which_hit:
        return Path(which_hit)
    return None


def list_installed_piper_voices(models_dir: Path | None) -> list[str]:
    """Elenca le voci Piper installate localmente (richiede .onnx + .onnx.json)."""
    if models_dir is None or not models_dir.is_dir():
        return []
    voices: list[str] = []
    for onnx_file in sorted(models_dir.glob("*.onnx")):
        if onnx_file.with_suffix(".onnx.json").is_file():
            voices.append(onnx_file.stem)
    return voices


def _read_sample_rate(config_path: Path, default: int = 22050) -> int:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
        rate = payload.get("audio", {}).get("sample_rate")
        if isinstance(rate, int) and 8000 <= rate <= 48000:
            return rate
    except (OSError, ValueError):
        pass
    return default


class PiperTtsProvider(TextToSpeechProvider):
    """Sintesi vocale locale Piper: supporta binario standalone (.exe) o modulo piper-tts."""

    def __init__(
        self,
        *,
        default_voice: str = "it_IT-paola-medium",
        models_dir: Path | None = None,
        piper_bin: str | None = None,
    ) -> None:
        self._default_voice = _validate_voice_name(default_voice)
        self._models_dir = models_dir
        self._explicit_bin = piper_bin
        self._loaded_voice_name: str | None = None
        self._loaded_voice_obj: Any = None
        self._active_proc: subprocess.Popen[bytes] | None = None
        self._proc_lock = asyncio.Lock()
        self._load_lock = asyncio.Lock()
        self._initialized = False

    @property
    def name(self) -> str:
        return "piper"

    @property
    def initialized(self) -> bool:
        return self._initialized

    @property
    def default_voice(self) -> str:
        return self._default_voice

    def list_voices(self) -> list[str]:
        return list_installed_piper_voices(self._models_dir)

    def _resolve_backend(self) -> tuple[str, Path | None]:
        standalone = _find_standalone_piper_bin(self._explicit_bin, self._models_dir)
        if standalone is not None:
            return "standalone", standalone
        py_mod = _detect_python_piper_module()
        if py_mod is not None:
            return py_mod, None
        return "none", None

    def _resolve_voice_files(self, voice_name: str) -> tuple[Path, Path]:
        safe_name = _validate_voice_name(voice_name)
        if self._models_dir is None:
            raise JarvisError(
                "Cartella modelli Piper non configurata.",
                code="voice_tts_models_dir_missing",
                status_code=503,
            )
        onnx_path = self._models_dir / f"{safe_name}.onnx"
        json_path = self._models_dir / f"{safe_name}.onnx.json"
        if not onnx_path.is_file() or not json_path.is_file():
            raise JarvisError(
                f"Voce Piper '{safe_name}' non installata in locale. "
                "Scaricala una volta dalla sezione Voce delle Impostazioni.",
                code="voice_tts_voice_missing",
                status_code=503,
            )
        return onnx_path, json_path

    async def initialize(self) -> None:
        backend, _ = self._resolve_backend()
        if backend == "none":
            raise JarvisError(
                "Motore TTS Piper non installato (né piper-tts né piper.exe).",
                code="voice_tts_dependency_missing",
                status_code=503,
            )
        voices = self.list_voices()
        if not voices:
            raise JarvisError(
                f"Nessuna voce Piper installata (voce configurata: '{self._default_voice}'). "
                "Scarica una voce italiana dalla sezione Voce delle Impostazioni.",
                code="voice_tts_voice_missing",
                status_code=503,
            )
        self._initialized = True

    async def check_health(self) -> VoiceComponentHealth:
        backend, _ = self._resolve_backend()
        if backend == "none":
            return VoiceComponentHealth(
                kind="tts",
                provider=self.name,
                status="unavailable",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message="Motore Piper non installato in questo ambiente backend.",
                error_code="voice_tts_dependency_missing",
            )
        voices = self.list_voices()
        if not voices:
            return VoiceComponentHealth(
                kind="tts",
                provider=self.name,
                status="unconfigured",
                configured=True,
                initialized=False,
                available=False,
                capabilities=(),
                message=(
                    "Nessuna voce Piper italiana presente in locale. "
                    "Scarica una voce dalle Impostazioni per usarla offline."
                ),
                error_code="voice_tts_voice_missing",
            )
        active = self._default_voice if self._default_voice in voices else voices[0]
        return VoiceComponentHealth(
            kind="tts",
            provider=self.name,
            status="ready",
            configured=True,
            initialized=self._initialized,
            available=True,
            capabilities=("tts", "local", "cpu", f"engine:{backend}"),
            message=f"Piper pronto ({active}, motore {backend}, {len(voices)} voci locali).",
            error_code=None,
        )

    def _run_standalone_sync(self, exe: Path, onnx_path: Path, text: str, *, speed: float = 1.0) -> bytes:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x0800_0000  # CREATE_NO_WINDOW

        safe_speed = max(0.6, min(1.6, float(speed)))
        length_scale = round(1.0 / safe_speed, 3)
        cmd = [str(exe), "--model", str(onnx_path), "--length-scale", str(length_scale), "--output-raw"]
        proc = subprocess.Popen(cmd, **kwargs)
        self._active_proc = proc
        try:
            stdout, stderr = proc.communicate(input=text.encode("utf-8"), timeout=30)
            if proc.returncode != 0:
                raise JarvisError(
                    "Piper ha restituito un errore durante la sintesi vocale.",
                    code="voice_tts_synthesis_error",
                    status_code=500,
                )
            _ = stderr  # Non loggare testo o output potenzialmente sensibili.
            return stdout
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.wait(timeout=5)
            raise JarvisError(
                "Sintesi vocale Piper interrotta per timeout.",
                code="voice_tts_timeout",
                status_code=504,
            ) from exc
        finally:
            if self._active_proc is proc:
                self._active_proc = None

    def _load_python_voice_sync(self, module_name: str, onnx_path: Path, json_path: Path) -> Any:
        if module_name == "piper_tts":
            from piper_tts import PiperVoice
        else:
            from piper import PiperVoice
        return PiperVoice.load(str(onnx_path), config_path=str(json_path), use_cuda=False)

    def _run_python_voice_sync(self, voice_obj: Any, text: str, *, speed: float = 1.0) -> tuple[bytes, int]:
        safe_speed = max(0.6, min(1.6, float(speed)))
        length_scale = round(1.0 / safe_speed, 3)
        syn_config = None
        if abs(length_scale - 1.0) >= 0.02:
            try:
                from piper.config import SynthesisConfig  # type: ignore[import-not-found]

                syn_config = SynthesisConfig(length_scale=length_scale)
            except Exception:
                syn_config = None

        # Compatibile con piper_tts >= 1.x (synthesize_wav) e piper legacy (synthesize_raw/synthesize).
        if hasattr(voice_obj, "synthesize_wav"):
            wav_buf = io.BytesIO()
            with wave.open(wav_buf, "wb") as wav_file:
                if syn_config is not None:
                    try:
                        voice_obj.synthesize_wav(text, wav_file, syn_config=syn_config)
                    except TypeError:
                        voice_obj.synthesize_wav(text, wav_file)
                else:
                    voice_obj.synthesize_wav(text, wav_file)
            wav_buf.seek(0)
            with wave.open(wav_buf, "rb") as reader:
                return reader.readframes(reader.getnframes()), reader.getframerate()

        if hasattr(voice_obj, "synthesize_stream_raw"):
            try:
                chunks = list(
                    voice_obj.synthesize_stream_raw(text, length_scale=length_scale)
                    if abs(length_scale - 1.0) >= 0.02
                    else voice_obj.synthesize_stream_raw(text)
                )
            except TypeError:
                chunks = list(voice_obj.synthesize_stream_raw(text))
            sample_rate = int(getattr(getattr(voice_obj, "config", None), "sample_rate", 22050))
            return b"".join(chunks), sample_rate

        wav_buf = io.BytesIO()
        with wave.open(wav_buf, "wb") as wav_file:
            voice_obj.synthesize(text, wav_file)
        wav_buf.seek(0)
        with wave.open(wav_buf, "rb") as reader:
            return reader.readframes(reader.getnframes()), reader.getframerate()

    async def cancel_active(self) -> None:
        """Termina immediatamente un eventuale subprocess Piper attivo."""
        async with self._proc_lock:
            proc = self._active_proc
            if proc is not None and proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                finally:
                    self._active_proc = None

    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        text = request.text.strip()
        if not text:
            raise JarvisError("Testo vuoto per la sintesi vocale.", code="voice_tts_empty_text", status_code=400)

        backend, exe = self._resolve_backend()
        if backend == "none":
            raise JarvisError(
                "Motore Piper non installato in locale.",
                code="voice_tts_dependency_missing",
                status_code=503,
            )

        requested_voice = request.voice or self._default_voice
        installed = self.list_voices()
        if requested_voice not in installed and not request.voice and installed:
            requested_voice = installed[0]
        onnx_path, json_path = self._resolve_voice_files(requested_voice)
        sample_rate = _read_sample_rate(json_path)

        started = time.perf_counter()
        if backend == "standalone" and exe is not None:
            async with self._proc_lock:
                raw_pcm = await asyncio.to_thread(
                    self._run_standalone_sync, exe, onnx_path, text, speed=request.speed
                )
        else:
            async with self._load_lock:
                if self._loaded_voice_name != requested_voice or self._loaded_voice_obj is None:
                    self._loaded_voice_obj = await asyncio.to_thread(
                        self._load_python_voice_sync, backend, onnx_path, json_path
                    )
                    self._loaded_voice_name = requested_voice
            raw_pcm, sample_rate = await asyncio.to_thread(
                self._run_python_voice_sync, self._loaded_voice_obj, text, speed=request.speed
            )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        self._initialized = True
        return SpeechSynthesisResult(
            audio=AudioBuffer(
                data=raw_pcm,
                format=AudioFormat(
                    sample_rate=sample_rate,
                    channels=1,
                    sample_width_bytes=2,
                    encoding="pcm_s16le",
                ),
            ),
            provider=self.name,
            voice=requested_voice,
            duration_ms=elapsed_ms,
        )

    async def synthesize_stream(self, request: SpeechSynthesisRequest) -> AsyncIterator[AudioBuffer]:
        result = await self.synthesize(request)
        if result.audio.data:
            yield result.audio

    async def aclose(self) -> None:
        await self.cancel_active()
        self._loaded_voice_obj = None
        self._loaded_voice_name = None
        self._initialized = False
