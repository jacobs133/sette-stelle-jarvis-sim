"""Rilevamento locale Wake Word «Jarvis» su CPU con openWakeWord (JARVIS v0.4.0 F6).

Principi:
- Esecuzione 100% locale su CPU (nessuna VRAM sottratta al modello AI/Ollama).
- Nessuna chiamata cloud automatica.
- Riporta onestamente lo stato reale se ``openwakeword`` o il file modello locale non sono presenti.
- Rispetta strettamente le impostazioni di privacy, microfono e Kill Switch.
"""

from __future__ import annotations

import array
import importlib.util
import inspect
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class WakeWordDetection:
    detected: bool
    keyword: str
    score: float
    threshold: float
    provider: str
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "keyword": self.keyword,
            "score": round(self.score, 4),
            "threshold": round(self.threshold, 4),
            "provider": self.provider,
            "reason": self.reason,
        }


class LocalWakeWordEngine:
    """Wrapper CPU thread-safe per openWakeWord («Jarvis»)."""

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        keyword: str = "hey_jarvis",
        threshold: float = 0.55,
        cooldown_seconds: float = 2.0,
    ) -> None:
        self._models_dir = models_dir
        self._keyword = keyword.strip().lower() or "hey_jarvis"
        self._threshold = max(0.15, min(0.95, float(threshold)))
        self._cooldown_s = max(0.5, min(10.0, float(cooldown_seconds)))
        self._lock = threading.RLock()
        self._model: Any = None
        self._model_error: str | None = None
        self._last_trigger_ts = 0.0

    @property
    def threshold(self) -> float:
        with self._lock:
            return self._threshold

    def configure(self, *, threshold: float | None = None, keyword: str | None = None) -> None:
        with self._lock:
            if threshold is not None:
                self._threshold = max(0.15, min(0.95, float(threshold)))
            if keyword is not None and keyword.strip():
                self._keyword = keyword.strip().lower()

    @staticmethod
    def package_installed() -> bool:
        return importlib.util.find_spec("openwakeword") is not None

    def find_local_model(self) -> Path | None:
        if self._models_dir is None or not self._models_dir.is_dir():
            return None
        for filename in (f"{self._keyword}.onnx", f"{self._keyword}_v0.1.onnx"):
            preferred = self._models_dir / filename
            if preferred.is_file():
                return preferred
        for candidate in sorted(self._models_dir.glob("*.onnx")):
            if "jarvis" in candidate.name.lower():
                return candidate
        return None

    def _find_backbone_paths(self) -> dict[str, str]:
        if self._models_dir is None or not self._models_dir.is_dir():
            return {}
        out: dict[str, str] = {}
        melspec = self._models_dir / "melspectrogram.onnx"
        embedding = self._models_dir / "embedding_model.onnx"
        if melspec.is_file():
            out["melspec_model_path"] = str(melspec)
        if embedding.is_file():
            out["embedding_model_path"] = str(embedding)
        return out

    def status(self) -> dict[str, Any]:
        pkg = self.package_installed()
        model_path = self.find_local_model()
        available = bool(pkg and model_path is not None)
        if not pkg:
            reason = (
                "Pacchetto opzionale 'openwakeword' non installato "
                "(installa con 'pip install openwakeword' o usa l'installer Windows aggiornato)."
            )
        elif model_path is None:
            reason = (
                "Modello locale 'hey_jarvis' non trovato in voice_models/wakeword. "
                "Usa il pulsante Scarica qui sotto (download esplicito una tantum)."
            )
        elif self._model_error:
            reason = self._model_error
        else:
            reason = ""
        return {
            "provider": "openwakeword_cpu",
            "keyword": self._keyword,
            "display_keyword": "Jarvis",
            "device": "cpu",
            "threshold": self._threshold,
            "package_installed": pkg,
            "model_path": str(model_path) if model_path else None,
            "models_dir": str(self._models_dir) if self._models_dir else None,
            "available": available and not self._model_error,
            "reason": reason,
        }

    def _ensure_loaded(self) -> tuple[bool, str]:
        with self._lock:
            if self._model is not None:
                return True, ""
            if not self.package_installed():
                return False, "openwakeword non installato."
            model_path = self.find_local_model()
            if model_path is None:
                return False, "Modello locale hey_jarvis.onnx assente."
            try:
                from openwakeword.model import Model  # type: ignore[import-not-found]

                kwargs: dict[str, Any] = {
                    "wakeword_models": [str(model_path)],
                    "inference_framework": "onnx",
                }
                sig_params = inspect.signature(Model.__init__).parameters
                for k, v in self._find_backbone_paths().items():
                    if k in sig_params:
                        kwargs[k] = v
                self._model = Model(**kwargs)
                self._model_error = None
                return True, ""
            except Exception as exc:
                self._model_error = f"Errore caricamento openWakeWord: {exc}"
                return False, self._model_error

    def detect_pcm(self, pcm_bytes: bytes, *, sample_rate: int = 16000) -> WakeWordDetection:
        """Valuta un chunk PCM signed 16-bit LE in memoria (mai salvato su disco)."""
        if sample_rate != 16000:
            return WakeWordDetection(False, "Jarvis", 0.0, self._threshold, "openwakeword_cpu", "openWakeWord richiede PCM 16 kHz mono.")
        if not pcm_bytes or len(pcm_bytes) < 640:
            return WakeWordDetection(False, "Jarvis", 0.0, self._threshold, "openwakeword_cpu", "Buffer audio insufficiente.")

        ok, err = self._ensure_loaded()
        if not ok:
            return WakeWordDetection(False, "Jarvis", 0.0, self._threshold, "openwakeword_cpu", err)

        with self._lock:
            now = time.monotonic()
            if now - self._last_trigger_ts < self._cooldown_s:
                return WakeWordDetection(False, "Jarvis", 0.0, self._threshold, "openwakeword_cpu", "cooldown")
            try:
                import numpy as np  # type: ignore[import-not-found]

                samples = array.array("h")
                usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
                samples.frombytes(pcm_bytes[:usable])
                frame = np.asarray(samples, dtype=np.int16)
                scores = self._model.predict(frame)
                best_score = max((float(v) for v in scores.values()), default=0.0)
                hit = best_score >= self._threshold
                if hit:
                    self._last_trigger_ts = now
                return WakeWordDetection(
                    detected=hit,
                    keyword="Jarvis",
                    score=best_score,
                    threshold=self._threshold,
                    provider="openwakeword_cpu",
                    reason="wake_word_detected" if hit else "",
                )
            except Exception as exc:
                return WakeWordDetection(False, "Jarvis", 0.0, self._threshold, "openwakeword_cpu", f"Errore inferenza: {exc}")

    def close(self) -> None:
        with self._lock:
            self._model = None
