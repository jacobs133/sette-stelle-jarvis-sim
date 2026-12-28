"""Rilevamento locale Wake Word «Jarvis» su CPU con openWakeWord (JARVIS v0.4.x F6).

Principi:
- Esecuzione 100% locale su CPU (nessuna VRAM sottratta al modello AI/Ollama).
- Nessuna chiamata cloud automatica.
- Framing esatto a 1280 campioni (80 ms @ 16 kHz mono int16) richiesto da openWakeWord.
- Verifica REALE del caricamento ONNX in memoria (mai falsi positivi solo perché il file esiste).
- Supporto modelli personalizzati ``*jarvis*.onnx`` nella cartella locale ``voice_models/wakeword``.
- Rispetta strettamente le impostazioni di privacy, microfono e Kill Switch.
"""

from __future__ import annotations

import array
import importlib.util
import inspect
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# openWakeWord lavora con frame continui da 1280 campioni (80 ms a 16 kHz mono int16).
_OWW_SAMPLE_RATE = 16000
_OWW_CHUNK_SAMPLES = 1280
_MAX_PENDING_SAMPLES = _OWW_SAMPLE_RATE * 2  # massimo 2 secondi in coda in memoria


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True, slots=True)
class WakeWordDetection:
    detected: bool
    keyword: str
    score: float
    threshold: float
    provider: str
    reason: str = ""
    frames_processed: int = 0
    model_labels: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "detected": self.detected,
            "keyword": self.keyword,
            "score": round(self.score, 4),
            "threshold": round(self.threshold, 4),
            "provider": self.provider,
            "reason": self.reason,
            "frames_processed": self.frames_processed,
            "model_labels": list(self.model_labels),
        }


class LocalWakeWordEngine:
    """Wrapper CPU thread-safe per openWakeWord («Jarvis») con diagnostica reale."""

    def __init__(
        self,
        *,
        models_dir: Path | None = None,
        keyword: str = "hey_jarvis",
        threshold: float = 0.35,
        cooldown_seconds: float = 2.0,
    ) -> None:
        self._models_dir = models_dir
        self._keyword = keyword.strip().lower() or "hey_jarvis"
        self._threshold = max(0.15, min(0.95, float(threshold)))
        self._cooldown_s = max(0.5, min(10.0, float(cooldown_seconds)))
        self._lock = threading.RLock()
        self._model: Any = None
        self._model_loaded_path: str | None = None
        self._model_labels: tuple[str, ...] = ()
        self._model_error: str | None = None
        self._last_trigger_ts = 0.0
        self._last_detection_at: str | None = None
        self._trigger_count = 0
        self._frames_processed = 0
        self._pcm_buf = array.array("h")
        self._last_score = 0.0
        self._peak_score = 0.0

    @property
    def threshold(self) -> float:
        with self._lock:
            return self._threshold

    def configure(self, *, threshold: float | None = None, keyword: str | None = None) -> None:
        with self._lock:
            if threshold is not None:
                self._threshold = max(0.15, min(0.95, float(threshold)))
            if keyword is not None and keyword.strip():
                next_kw = keyword.strip().lower()
                if next_kw != self._keyword:
                    self._keyword = next_kw
                    self._model = None
                    self._model_loaded_path = None
                    self._model_labels = ()
                    self._model_error = None
                    self._pcm_buf = array.array("h")

    def reset_error(self) -> None:
        """Azzera eventuali errori in cache e forza il ricaricamento pulito del modello locale."""
        with self._lock:
            self._model = None
            self._model_loaded_path = None
            self._model_labels = ()
            self._model_error = None
            self._pcm_buf = array.array("h")
            self._last_score = 0.0
            self._peak_score = 0.0

    def reset_stream(self) -> None:
        """Pulisce buffer audio e stato interno openWakeWord tra una sessione e la successiva."""
        with self._lock:
            self._pcm_buf = array.array("h")
            if self._model is not None:
                reset_fn = getattr(self._model, "reset", None)
                if callable(reset_fn):
                    try:
                        reset_fn()
                    except Exception:
                        pass

    @staticmethod
    def package_installed() -> bool:
        return importlib.util.find_spec("openwakeword") is not None

    @staticmethod
    def _is_valid_onnx(path: Path) -> bool:
        try:
            return path.is_file() and path.stat().st_size > 0
        except OSError:
            return False

    def find_local_model(self) -> Path | None:
        if self._models_dir is None or not self._models_dir.is_dir():
            return None
        # Priorità a un modello personalizzato esattamente chiamato jarvis.onnx se presente.
        for filename in ("jarvis.onnx", f"{self._keyword}.onnx", f"{self._keyword}_v0.1.onnx"):
            preferred = self._models_dir / filename
            if self._is_valid_onnx(preferred):
                return preferred
        for candidate in sorted(self._models_dir.glob("*.onnx")):
            name_low = candidate.name.lower()
            if "jarvis" in name_low and self._is_valid_onnx(candidate):
                return candidate
        return None

    def _find_backbone_paths(self) -> dict[str, str]:
        candidates: list[Path] = []
        if self._models_dir is not None and self._models_dir.is_dir():
            candidates.append(self._models_dir)
        spec = importlib.util.find_spec("openwakeword")
        if spec and spec.origin:
            res_dir = Path(spec.origin).resolve().parent / "resources" / "models"
            if res_dir.is_dir():
                candidates.append(res_dir)
        elif spec is not None:
            try:
                import openwakeword  # type: ignore[import-not-found]

                pkg_file = getattr(openwakeword, "__file__", None)
                if pkg_file:
                    res_dir = Path(pkg_file).resolve().parent / "resources" / "models"
                    if res_dir.is_dir() and res_dir not in candidates:
                        candidates.append(res_dir)
            except Exception:
                pass

        out: dict[str, str] = {}
        for base in candidates:
            if "melspec_model_path" not in out:
                melspec = base / "melspectrogram.onnx"
                if self._is_valid_onnx(melspec):
                    out["melspec_model_path"] = str(melspec)
            if "embedding_model_path" not in out:
                embedding = base / "embedding_model.onnx"
                if self._is_valid_onnx(embedding):
                    out["embedding_model_path"] = str(embedding)
        return out

    def _missing_backbone_files(self, paths: dict[str, str] | None = None) -> list[str]:
        resolved = paths if paths is not None else self._find_backbone_paths()
        missing: list[str] = []
        if "melspec_model_path" not in resolved:
            missing.append("melspectrogram.onnx")
        if "embedding_model_path" not in resolved:
            missing.append("embedding_model.onnx")
        return missing

    def _backbone_status(self) -> dict[str, Any]:
        paths = self._find_backbone_paths()
        melspec_ok = "melspec_model_path" in paths
        embedding_ok = "embedding_model_path" in paths
        return {
            "melspec_present": melspec_ok,
            "embedding_present": embedding_ok,
            "melspec_path": paths.get("melspec_model_path"),
            "embedding_path": paths.get("embedding_model_path"),
            "ready": melspec_ok and embedding_ok,
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            pkg = self.package_installed()
            model_path = self.find_local_model()
            backbone = self._backbone_status()
            is_custom_jarvis = bool(
                model_path is not None
                and model_path.name.lower().startswith("jarvis")
                and "hey_jarvis" not in model_path.name.lower()
            )
            model_loaded = self._model is not None and self._model_loaded_path == (
                str(model_path) if model_path else None
            )
            available = bool(pkg and model_path is not None and not self._model_error)
            if not pkg:
                reason = (
                    "Pacchetto opzionale 'openwakeword' non installato "
                    "(installa con 'pip install openwakeword' o usa l'installer Windows aggiornato)."
                )
            elif model_path is None:
                reason = (
                    "Modello locale 'Jarvis' (hey_jarvis.onnx o jarvis.onnx personalizzato) non trovato in "
                    "voice_models/wakeword. Usa Scarica oppure copia un file jarvis.onnx locale."
                )
            elif not backbone["ready"] and not model_loaded:
                missing = []
                if not backbone["melspec_present"]:
                    missing.append("melspectrogram.onnx")
                if not backbone["embedding_present"]:
                    missing.append("embedding_model.onnx")
                reason = (
                    f"File backbone ONNX mancanti ({', '.join(missing)}). "
                    "Ripeti il download della Wake Word per completarli."
                )
                available = False
            elif self._model_error:
                reason = self._model_error
            else:
                reason = ""

            return {
                "provider": "openwakeword_cpu",
                "keyword": self._keyword,
                "display_keyword": "Jarvis",
                "device": "cpu",
                "sample_rate": _OWW_SAMPLE_RATE,
                "chunk_samples": _OWW_CHUNK_SAMPLES,
                "threshold": round(self._threshold, 2),
                "last_score": round(self._last_score, 4),
                "peak_score": round(self._peak_score, 4),
                "frames_processed": self._frames_processed,
                "trigger_count": self._trigger_count,
                "last_detection_at": self._last_detection_at,
                "package_installed": pkg,
                "model_path": str(model_path) if model_path else None,
                "models_dir": str(self._models_dir) if self._models_dir else None,
                "model_loaded": model_loaded,
                "model_labels": list(self._model_labels),
                "backbone_present": backbone["ready"],
                "backbone_detail": backbone,
                "custom_model_active": is_custom_jarvis,
                "custom_model_hint": (
                    "Modello personalizzato jarvis.onnx attivo."
                    if is_custom_jarvis
                    else (
                        "Nota: il modello predefinito openWakeWord 'hey_jarvis' è addestrato principalmente su "
                        "pronuncia inglese di 'Hey Jarvis'. Se in italiano il punteggio resta basso, abbassa la "
                        "soglia (es. 0.22–0.30) oppure copia un modello ONNX personalizzato 'jarvis.onnx' nella "
                        "cartella wakeword e premi Verifica modello."
                    )
                ),
                "available": available,
                "reason": reason,
            }

    def _extract_model_labels(self, model_obj: Any, fallback_name: str) -> tuple[str, ...]:
        labels: list[str] = []
        raw_models = getattr(model_obj, "models", None)
        if isinstance(raw_models, dict):
            labels = [str(k) for k in raw_models.keys()]
        if not labels:
            raw_buf = getattr(model_obj, "prediction_buffer", None)
            if isinstance(raw_buf, dict):
                labels = [str(k) for k in raw_buf.keys()]
        if not labels and fallback_name:
            labels = [fallback_name]
        return tuple(labels)

    def _ensure_loaded(self) -> tuple[bool, str]:
        with self._lock:
            model_path = self.find_local_model()
            path_str = str(model_path) if model_path is not None else None
            if self._model is not None and self._model_loaded_path == path_str:
                return True, ""
            if not self.package_installed():
                return False, "Pacchetto 'openwakeword' non installato."
            if model_path is None:
                return False, "Modello locale Jarvis (jarvis.onnx / hey_jarvis.onnx) assente."
            backbone_paths = self._find_backbone_paths()
            missing_backbone = self._missing_backbone_files(backbone_paths)
            if missing_backbone:
                target_hint = str(self._models_dir) if self._models_dir else "voice_models/wakeword"
                self._model = None
                self._model_loaded_path = None
                self._model_labels = ()
                self._model_error = (
                    f"File backbone ONNX mancanti ({', '.join(missing_backbone)}) in {target_hint}. "
                    "Premi «Scarica / Ripara ONNX» per completarli."
                )
                return False, self._model_error
            try:
                from openwakeword.model import Model  # type: ignore[import-not-found]

                sig_params = inspect.signature(Model.__init__).parameters
                has_var_keyword = any(
                    param.kind == inspect.Parameter.VAR_KEYWORD
                    for param in sig_params.values()
                )
                kwargs: dict[str, Any] = {
                    "inference_framework": "onnx",
                }
                if "wakeword_models" in sig_params or has_var_keyword:
                    kwargs["wakeword_models"] = [str(model_path)]
                elif "wakeword_model_paths" in sig_params:
                    kwargs["wakeword_model_paths"] = [str(model_path)]
                for k, v in backbone_paths.items():
                    # openWakeWord Model.__init__ accetta **kwargs e inoltra melspec_model_path /
                    # embedding_model_path a AudioFeatures: senza has_var_keyword li scartava
                    # forzando la ricerca in _internal\openwakeword\resources\models\.
                    if k in sig_params or has_var_keyword:
                        kwargs[k] = v
                loaded = Model(**kwargs)
                self._model = loaded
                self._model_loaded_path = str(model_path)
                self._model_labels = self._extract_model_labels(loaded, model_path.stem)
                self._model_error = None
                self._pcm_buf = array.array("h")
                return True, ""
            except Exception as exc:
                self._model = None
                self._model_loaded_path = None
                self._model_labels = ()
                self._model_error = f"Errore caricamento openWakeWord: {exc}"
                return False, self._model_error

    def verify_load(self) -> dict[str, Any]:
        """Forza il caricamento reale in memoria del modello ONNX e restituisce diagnostica onesta."""
        self.reset_error()
        ok, err = self._ensure_loaded()
        snap = self.status()
        snap["verified"] = ok
        if not ok and err:
            snap["reason"] = err
            snap["available"] = False
        return snap

    def detect_pcm(self, pcm_bytes: bytes, *, sample_rate: int = _OWW_SAMPLE_RATE) -> WakeWordDetection:
        """Valuta PCM signed 16-bit LE in memoria usando frame esatti da 1280 campioni (80 ms)."""
        if sample_rate != _OWW_SAMPLE_RATE:
            return WakeWordDetection(
                False,
                "Jarvis",
                0.0,
                self._threshold,
                "openwakeword_cpu",
                f"openWakeWord richiede PCM 16 kHz mono (ricevuto {sample_rate} Hz).",
                self._frames_processed,
                self._model_labels,
            )
        if not pcm_bytes or len(pcm_bytes) < 640:
            return WakeWordDetection(
                False,
                "Jarvis",
                0.0,
                self._threshold,
                "openwakeword_cpu",
                "Buffer audio insufficiente.",
                self._frames_processed,
                self._model_labels,
            )

        ok, err = self._ensure_loaded()
        if not ok:
            return WakeWordDetection(
                False,
                "Jarvis",
                0.0,
                self._threshold,
                "openwakeword_cpu",
                err,
                self._frames_processed,
                self._model_labels,
            )

        with self._lock:
            now = time.monotonic()
            if now - self._last_trigger_ts < self._cooldown_s:
                return WakeWordDetection(
                    False,
                    "Jarvis",
                    self._last_score,
                    self._threshold,
                    "openwakeword_cpu",
                    "cooldown",
                    self._frames_processed,
                    self._model_labels,
                )
            try:
                import numpy as np  # type: ignore[import-not-found]

                usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
                incoming = array.array("h")
                incoming.frombytes(pcm_bytes[:usable])
                self._pcm_buf.extend(incoming)

                if len(self._pcm_buf) > _MAX_PENDING_SAMPLES:
                    del self._pcm_buf[: len(self._pcm_buf) - _MAX_PENDING_SAMPLES]

                if len(self._pcm_buf) < _OWW_CHUNK_SAMPLES:
                    return WakeWordDetection(
                        False,
                        "Jarvis",
                        self._last_score,
                        self._threshold,
                        "openwakeword_cpu",
                        "",
                        self._frames_processed,
                        self._model_labels,
                    )

                best_score = 0.0
                hit = False
                while len(self._pcm_buf) >= _OWW_CHUNK_SAMPLES:
                    chunk_arr = self._pcm_buf[:_OWW_CHUNK_SAMPLES]
                    del self._pcm_buf[:_OWW_CHUNK_SAMPLES]
                    frame = np.asarray(chunk_arr, dtype=np.int16)
                    scores = self._model.predict(frame)
                    self._frames_processed += 1
                    chunk_score = max((float(v) for v in scores.values()), default=0.0)
                    if chunk_score > best_score:
                        best_score = chunk_score
                    if chunk_score >= self._threshold:
                        hit = True
                        break

                self._last_score = best_score
                if best_score > self._peak_score:
                    self._peak_score = best_score

                if hit:
                    self._last_trigger_ts = now
                    self._last_detection_at = _utc_now_iso()
                    self._trigger_count += 1
                    self._pcm_buf = array.array("h")
                    reset_fn = getattr(self._model, "reset", None)
                    if callable(reset_fn):
                        try:
                            reset_fn()
                        except Exception:
                            pass

                return WakeWordDetection(
                    detected=hit,
                    keyword="Jarvis",
                    score=best_score,
                    threshold=self._threshold,
                    provider="openwakeword_cpu",
                    reason="wake_word_detected" if hit else "",
                    frames_processed=self._frames_processed,
                    model_labels=self._model_labels,
                )
            except Exception as exc:
                self._model_error = f"Errore inferenza openWakeWord: {exc}"
                return WakeWordDetection(
                    False,
                    "Jarvis",
                    0.0,
                    self._threshold,
                    "openwakeword_cpu",
                    self._model_error,
                    self._frames_processed,
                    self._model_labels,
                )

    def close(self) -> None:
        with self._lock:
            self._model = None
            self._model_loaded_path = None
            self._model_labels = ()
            self._pcm_buf = array.array("h")
