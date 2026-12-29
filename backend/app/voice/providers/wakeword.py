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
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# openWakeWord lavora con frame continui da 1280 campioni (80 ms a 16 kHz mono int16).
_OWW_SAMPLE_RATE = 16000
_OWW_CHUNK_SAMPLES = 1280
_MAX_PENDING_SAMPLES = _OWW_SAMPLE_RATE * 2  # massimo 2 secondi in coda in memoria
_SECONDARY_ROLLING_SAMPLES = int(_OWW_SAMPLE_RATE * 1.8)  # finestra per verifica secondaria
_DEFAULT_NOISE_FLOOR_RMS = 0.008
_HIGH_CONFIDENCE_MARGIN = 0.22


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _preprocess_pcm_s16le(
    pcm_bytes: bytes,
    noise_floor_rms: float = _DEFAULT_NOISE_FLOOR_RMS,
) -> tuple[array.array, float, float, float]:
    """Rimuove DC offset, calcola RMS/peak/SNR e normalizza solo il parlato utile.

    Non amplifica il silenzio o il rumore costante (ventole, fruscio microfono).
    """
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    samples = array.array("h")
    if usable <= 0:
        return samples, 0.0, 0.0, -60.0
    samples.frombytes(pcm_bytes[:usable])
    count = len(samples)
    if count == 0:
        return samples, 0.0, 0.0, -60.0

    mean = sum(samples) / count
    centered: list[float] = [s - mean for s in samples]
    sum_sq = 0.0
    peak_abs = 0.0
    for val in centered:
        sum_sq += val * val
        aval = -val if val < 0 else val
        if aval > peak_abs:
            peak_abs = aval

    rms = math.sqrt(sum_sq / count) / 32768.0
    peak = peak_abs / 32768.0
    floor = max(1e-5, float(noise_floor_rms))
    snr_db = 20.0 * math.log10(max(rms, 1e-6) / floor)

    # Normalizzazione delicata SOLO sopra la soglia di parlato reale.
    gain = 1.0
    speech_gate = max(floor * 1.8, 0.015)
    if speech_gate < rms < 0.14 and peak > 0.0:
        target_rms = 0.12
        gain = min(2.2, target_rms / rms, 0.92 / peak)

    out = array.array("h")
    if abs(mean) < 1.0 and gain <= 1.01:
        return samples, rms, peak, snr_db

    for val in centered:
        scaled = int(round(val * gain))
        if scaled > 32767:
            scaled = 32767
        elif scaled < -32768:
            scaled = -32768
        out.append(scaled)
    return out, rms, peak, snr_db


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
    audio_rms: float = 0.0
    snr_db: float = 0.0
    consecutive_hits: int = 0
    confirmation_frames: int = 2
    verified_by: str = ""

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
            "audio_rms": round(self.audio_rms, 5),
            "snr_db": round(self.snr_db, 1),
            "consecutive_hits": self.consecutive_hits,
            "confirmation_frames": self.confirmation_frames,
            "verified_by": self.verified_by,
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
        confirmation_frames: int = 2,
        noise_floor_rms: float = _DEFAULT_NOISE_FLOOR_RMS,
    ) -> None:
        self._models_dir = models_dir
        self._keyword = keyword.strip().lower() or "hey_jarvis"
        self._threshold = max(0.15, min(0.95, float(threshold)))
        self._cooldown_s = max(0.5, min(10.0, float(cooldown_seconds)))
        self._confirmation_frames = max(1, min(5, int(confirmation_frames)))
        self._noise_floor_rms = max(0.001, min(0.25, float(noise_floor_rms)))
        self._calibration_samples = 0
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
        self._rolling_buf = array.array("h")
        self._last_score = 0.0
        self._peak_score = 0.0
        self._last_audio_rms = 0.0
        self._last_snr_db = -60.0
        self._consecutive_hits = 0
        self._secondary_verifier: Callable[[bytes, int], bool | str] | None = None

    @property
    def threshold(self) -> float:
        with self._lock:
            return self._threshold

    @property
    def confirmation_frames(self) -> int:
        with self._lock:
            return self._confirmation_frames

    @property
    def noise_floor_rms(self) -> float:
        with self._lock:
            return self._noise_floor_rms

    def set_secondary_verifier(self, fn: Callable[[bytes, int], bool | str] | None) -> None:
        """Registra un verificatore locale opzionale (es. STT offline) per punteggi borderline."""
        with self._lock:
            self._secondary_verifier = fn

    def configure(
        self,
        *,
        threshold: float | None = None,
        keyword: str | None = None,
        confirmation_frames: int | None = None,
        noise_floor_rms: float | None = None,
    ) -> None:
        with self._lock:
            if threshold is not None:
                self._threshold = max(0.15, min(0.95, float(threshold)))
            if confirmation_frames is not None:
                self._confirmation_frames = max(1, min(5, int(confirmation_frames)))
            if noise_floor_rms is not None:
                self._noise_floor_rms = max(0.001, min(0.25, float(noise_floor_rms)))
            if keyword is not None and keyword.strip():
                next_kw = keyword.strip().lower()
                if next_kw != self._keyword:
                    self._keyword = next_kw
                    self._model = None
                    self._model_loaded_path = None
                    self._model_labels = ()
                    self._model_error = None
                    self._pcm_buf = array.array("h")
                    self._rolling_buf = array.array("h")
                    self._consecutive_hits = 0

    def calibrate_noise(self, pcm_bytes: bytes = b"", *, reset: bool = False) -> dict[str, Any]:
        """Misura e aggiorna il rumore ambientale di fondo per adattare SNR e anti-falsi-positivi."""
        with self._lock:
            if reset:
                self._noise_floor_rms = _DEFAULT_NOISE_FLOOR_RMS
                self._calibration_samples = 0
                return {
                    "ok": True,
                    "status": "reset",
                    "noise_floor_rms": round(self._noise_floor_rms, 5),
                    "sample_rms": 0.0,
                    "calibration_samples": 0,
                    "message": "Rumore ambiente ripristinato al valore predefinito.",
                }

            usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
            if usable < 320:
                return {
                    "ok": False,
                    "status": "insufficient_audio",
                    "noise_floor_rms": round(self._noise_floor_rms, 5),
                    "sample_rms": 0.0,
                    "calibration_samples": self._calibration_samples,
                    "message": "Campione audio troppo breve per calibrare il rumore ambiente.",
                }

            _, sample_rms, _, _ = _preprocess_pcm_s16le(pcm_bytes, self._noise_floor_rms)
            # Evita di bloccare la soglia su un campione completamente digitale a zero.
            clamped_sample = max(0.001, min(0.25, sample_rms))
            if self._calibration_samples == 0:
                self._noise_floor_rms = clamped_sample
            else:
                alpha = 0.35
                self._noise_floor_rms = max(
                    0.001,
                    min(0.25, self._noise_floor_rms * (1.0 - alpha) + clamped_sample * alpha),
                )
            self._calibration_samples += 1

            return {
                "ok": True,
                "status": "calibrated",
                "noise_floor_rms": round(self._noise_floor_rms, 5),
                "sample_rms": round(sample_rms, 5),
                "calibration_samples": self._calibration_samples,
                "message": (
                    f"Rumore ambiente calibrato (RMS fondo {self._noise_floor_rms:.4f})."
                ),
            }

    def reset_error(self) -> None:
        """Azzera eventuali errori in cache e forza il ricaricamento pulito del modello locale."""
        with self._lock:
            self._model = None
            self._model_loaded_path = None
            self._model_labels = ()
            self._model_error = None
            self._pcm_buf = array.array("h")
            self._rolling_buf = array.array("h")
            self._last_score = 0.0
            self._peak_score = 0.0
            self._consecutive_hits = 0

    def reset_stream(self) -> None:
        """Pulisce buffer audio e stato interno openWakeWord tra una sessione e la successiva."""
        with self._lock:
            self._pcm_buf = array.array("h")
            self._rolling_buf = array.array("h")
            self._consecutive_hits = 0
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

            if is_custom_jarvis:
                model_target = "jarvis_custom"
            elif model_path is not None and "hey_jarvis" in model_path.name.lower():
                model_target = "hey_jarvis"
            else:
                model_target = "unknown"

            return {
                "provider": "openwakeword_cpu",
                "keyword": self._keyword,
                "display_keyword": "Jarvis",
                "device": "cpu",
                "sample_rate": _OWW_SAMPLE_RATE,
                "chunk_samples": _OWW_CHUNK_SAMPLES,
                "threshold": round(self._threshold, 2),
                "confirmation_frames": self._confirmation_frames,
                "noise_floor_rms": round(self._noise_floor_rms, 5),
                "last_audio_rms": round(self._last_audio_rms, 5),
                "last_snr_db": round(self._last_snr_db, 1),
                "calibration_samples": self._calibration_samples,
                "secondary_verifier_active": self._secondary_verifier is not None,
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
                "model_target": model_target,
                "matches_standalone_jarvis": is_custom_jarvis,
                "backbone_present": backbone["ready"],
                "backbone_detail": backbone,
                "custom_model_active": is_custom_jarvis,
                "custom_model_hint": (
                    "Modello personalizzato jarvis.onnx attivo (riconoscimento diretto «Jarvis»)."
                    if is_custom_jarvis
                    else (
                        "Attenzione: il modello ONNX attivo è 'hey_jarvis' (addestrato su pronuncia inglese "
                        "di 'Hey Jarvis', non sul solo 'Jarvis' italiano). Per massima affidabilità pronuncia "
                        "'Hey Jarvis', calibra il rumore ambiente oppure inserisci un modello personalizzato "
                        "'jarvis.onnx' nella cartella wakeword e premi Verifica modello."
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

                processed, audio_rms, _peak, snr_db = _preprocess_pcm_s16le(
                    pcm_bytes,
                    self._noise_floor_rms,
                )
                self._last_audio_rms = audio_rms
                self._last_snr_db = snr_db
                self._pcm_buf.extend(processed)
                self._rolling_buf.extend(processed)

                if len(self._pcm_buf) > _MAX_PENDING_SAMPLES:
                    del self._pcm_buf[: len(self._pcm_buf) - _MAX_PENDING_SAMPLES]
                if len(self._rolling_buf) > _SECONDARY_ROLLING_SAMPLES:
                    del self._rolling_buf[: len(self._rolling_buf) - _SECONDARY_ROLLING_SAMPLES]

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
                        audio_rms=audio_rms,
                        snr_db=snr_db,
                        consecutive_hits=self._consecutive_hits,
                        confirmation_frames=self._confirmation_frames,
                    )

                best_score = 0.0
                hit = False
                verified_by = ""
                low_snr = (
                    self._calibration_samples > 0
                    and audio_rms < self._noise_floor_rms * 1.15
                )

                while len(self._pcm_buf) >= _OWW_CHUNK_SAMPLES:
                    chunk_arr = self._pcm_buf[:_OWW_CHUNK_SAMPLES]
                    del self._pcm_buf[:_OWW_CHUNK_SAMPLES]
                    frame = np.asarray(chunk_arr, dtype=np.int16)
                    scores = self._model.predict(frame)
                    self._frames_processed += 1
                    chunk_score = max((float(v) for v in scores.values()), default=0.0)
                    if chunk_score > best_score:
                        best_score = chunk_score

                    if chunk_score >= self._threshold + _HIGH_CONFIDENCE_MARGIN:
                        hit = True
                        verified_by = "onnx_spike"
                        break
                    if chunk_score >= self._threshold and not low_snr:
                        self._consecutive_hits += 1
                        if self._consecutive_hits >= self._confirmation_frames:
                            hit = True
                            verified_by = "onnx_multiframe"
                            break
                    elif (
                        self._secondary_verifier is not None
                        and not low_snr
                        and chunk_score >= self._threshold * 0.55
                        and len(self._rolling_buf) >= _OWW_CHUNK_SAMPLES * 4
                    ):
                        sec_result = False
                        try:
                            sec_result = self._secondary_verifier(
                                self._rolling_buf.tobytes(),
                                _OWW_SAMPLE_RATE,
                            )
                        except Exception:
                            sec_result = False
                        if bool(sec_result) and (
                            not isinstance(sec_result, str) or "jarvis" in sec_result.lower()
                        ):
                            hit = True
                            verified_by = "secondary_stt"
                            break
                        self._consecutive_hits = 0
                    elif chunk_score < self._threshold * 0.5:
                        self._consecutive_hits = 0

                self._last_score = best_score
                if best_score > self._peak_score:
                    self._peak_score = best_score

                if hit:
                    self._last_trigger_ts = now
                    self._last_detection_at = _utc_now_iso()
                    self._trigger_count += 1
                    self._consecutive_hits = 0
                    self._pcm_buf = array.array("h")
                    self._rolling_buf = array.array("h")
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
                    audio_rms=audio_rms,
                    snr_db=snr_db,
                    consecutive_hits=self._consecutive_hits,
                    confirmation_frames=self._confirmation_frames,
                    verified_by=verified_by,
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
            self._rolling_buf = array.array("h")
            self._consecutive_hits = 0
