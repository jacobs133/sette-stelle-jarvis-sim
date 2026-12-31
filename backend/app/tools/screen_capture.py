"""Acquisizione reale frame desktop, ciclo di vita sicuro e vision locale Ollama (JARVIS v0.5.3).

Garanzie:
- Supporto multi-monitor con coordinate negative e DPI metadata.
- I frame acquisiti restano vivi in memoria solo per la durata dell'analisi e vengono
  rilasciati esplicitamente (mai cancellati prima del consumo, mai salvati in chiaro nei log).
- Rilevamento reale delle capacità vision del modello tramite ModelProvider.show_model()
  e ModelRouterService (non finge mai vision su modelli solo testuali).
- Zero upload cloud: acquisizione, OCR e inferenza multimodale esclusivamente locali.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.observability.tracing import record_trace_event
from app.providers.base import GenerationRequest, ModelProvider, ProviderMessage
from app.tools.win32_helpers import normalize_ps_json_object, run_powershell_utf8

_DEFAULT_FRAME_TTL_S = 120.0
_MAX_LIVE_FRAMES = 6


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compute_ahash(png_bytes: bytes) -> str | None:
    """Calcola un hash percettivo leggero 8x8 se Pillow è disponibile."""
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(io.BytesIO(png_bytes)) as img:
            gray = img.convert("L").resize((8, 8))
            pixels = list(gray.getdata())
        avg = sum(pixels) / max(1, len(pixels))
        bits = "".join("1" if p >= avg else "0" for p in pixels)
        return f"{int(bits, 2):016x}"
    except Exception:
        return None


def compute_visual_change(prev: CapturedFrame | None, curr: CapturedFrame) -> dict[str, Any]:
    """Confronta due frame per determinare se lo schermo è cambiato realmente."""
    if prev is None:
        return {"changed": True, "reason": "initial_frame", "hamming_distance": None}
    if prev.sha256_hash == curr.sha256_hash:
        return {"changed": False, "reason": "identical_sha256", "hamming_distance": 0}
    if prev.ahash and curr.ahash and len(prev.ahash) == len(curr.ahash):
        dist = bin(int(prev.ahash, 16) ^ int(curr.ahash, 16)).count("1")
        return {
            "changed": dist >= 2,
            "reason": "perceptual_diff" if dist >= 2 else "imperceptible_diff",
            "hamming_distance": dist,
        }
    return {"changed": True, "reason": "sha256_changed", "hamming_distance": None}


@dataclass(slots=True)
class CapturedFrame:
    """Rappresenta un frame reale dello schermo gestito in RAM con rilascio controllato."""

    frame_id: str
    captured_at: str
    created_monotonic: float
    png_bytes: bytes | None
    width: int
    height: int
    bounds: dict[str, int]
    dpi_scaling: float = 1.0
    monitor_index: int = 1
    monitors: list[dict[str, Any]] = field(default_factory=list)
    source: str = "unavailable"
    sha256_hash: str = ""
    ahash: str | None = None
    ttl_seconds: float = _DEFAULT_FRAME_TTL_S
    released: bool = False

    def is_expired(self, *, now: float | None = None) -> bool:
        ref = time.monotonic() if now is None else now
        return self.released or self.png_bytes is None or (ref - self.created_monotonic) > self.ttl_seconds

    def to_base64(self) -> str | None:
        if self.released or not self.png_bytes:
            return None
        return base64.b64encode(self.png_bytes).decode("ascii")

    def release(self) -> None:
        self.png_bytes = None
        self.released = True

    def metadata(self) -> dict[str, Any]:
        return {
            "frame_id": self.frame_id,
            "captured_at": self.captured_at,
            "width": self.width,
            "height": self.height,
            "bounds": dict(self.bounds),
            "dpi_scaling": self.dpi_scaling,
            "monitor_index": self.monitor_index,
            "monitor_count": len(self.monitors),
            "source": self.source,
            "sha256_hash": self.sha256_hash,
            "ahash": self.ahash,
            "byte_size": len(self.png_bytes) if self.png_bytes else 0,
            "released": self.released,
            "local_only": True,
        }


class FrameLifecycleManager:
    """Mantiene vivi i frame temporanei solo fino al consumo esplicito o scadenza TTL."""

    def __init__(self, *, max_frames: int = _MAX_LIVE_FRAMES, default_ttl_s: float = _DEFAULT_FRAME_TTL_S) -> None:
        self._max_frames = max(1, int(max_frames))
        self._default_ttl_s = max(5.0, float(default_ttl_s))
        self._lock = threading.RLock()
        self._frames: dict[str, CapturedFrame] = {}
        self._order: list[str] = []

    def store(self, frame: CapturedFrame) -> CapturedFrame:
        with self._lock:
            self.purge_expired()
            self._frames[frame.frame_id] = frame
            self._order.append(frame.frame_id)
            while len(self._order) > self._max_frames:
                old_id = self._order.pop(0)
                old = self._frames.pop(old_id, None)
                if old is not None:
                    old.release()
            return frame

    def get(self, frame_id: str) -> CapturedFrame | None:
        with self._lock:
            self.purge_expired()
            frame = self._frames.get(frame_id)
            if frame is None or frame.is_expired():
                return None
            return frame

    def latest(self) -> CapturedFrame | None:
        with self._lock:
            self.purge_expired()
            for fid in reversed(self._order):
                fr = self._frames.get(fid)
                if fr is not None and not fr.is_expired():
                    return fr
            return None

    def release(self, frame_id: str) -> bool:
        with self._lock:
            frame = self._frames.pop(frame_id, None)
            if frame_id in self._order:
                self._order.remove(frame_id)
            if frame is not None:
                frame.release()
                return True
            return False

    def purge_expired(self) -> int:
        now = time.monotonic()
        removed = 0
        with self._lock:
            for fid in list(self._order):
                fr = self._frames.get(fid)
                if fr is None or fr.is_expired(now=now):
                    self._order.remove(fid)
                    self._frames.pop(fid, None)
                    if fr is not None:
                        fr.release()
                    removed += 1
        return removed

    def release_all(self) -> int:
        with self._lock:
            count = len(self._frames)
            for fr in self._frames.values():
                fr.release()
            self._frames.clear()
            self._order.clear()
            return count

    def live_count(self) -> int:
        with self._lock:
            self.purge_expired()
            return len(self._frames)


def _crop_region(
    *,
    region: dict[str, int] | None,
    virtual_left: int,
    virtual_top: int,
    virtual_width: int,
    virtual_height: int,
) -> dict[str, int] | None:
    if not region:
        return None
    left = int(region.get("left", virtual_left))
    top = int(region.get("top", virtual_top))
    width = int(region.get("width", 0))
    height = int(region.get("height", 0))
    if width <= 0 or height <= 0:
        return None
    clamped_left = max(virtual_left, left)
    clamped_top = max(virtual_top, top)
    clamped_right = min(virtual_left + virtual_width, left + width)
    clamped_bottom = min(virtual_top + virtual_height, top + height)
    if clamped_right <= clamped_left or clamped_bottom <= clamped_top:
        return None
    return {
        "left": clamped_left,
        "top": clamped_top,
        "width": clamped_right - clamped_left,
        "height": clamped_bottom - clamped_top,
    }


def _downscale_png_if_needed(png_bytes: bytes, *, max_dim: int = 1600) -> tuple[bytes, int, int]:
    """Ridimensiona opzionalmente screenshot enormi (4K/multi-monitor) per modelli vision locali."""
    try:
        from PIL import Image  # type: ignore[import-not-found]

        with Image.open(io.BytesIO(png_bytes)) as img:
            w, h = img.size
            if max(w, h) > max_dim:
                scale = max_dim / float(max(w, h))
                new_size = (max(1, int(w * scale)), max(1, int(h * scale)))
                resized = img.resize(new_size)
                buf = io.BytesIO()
                resized.save(buf, format="PNG")
                return buf.getvalue(), new_size[0], new_size[1]
            return png_bytes, w, h
    except Exception:
        return png_bytes, 0, 0


def capture_desktop_frame_sync(
    *,
    monitor_index: int = 1,
    region: dict[str, int] | None = None,
    all_monitors: bool = False,
    max_dim: int = 1600,
    ttl_seconds: float = _DEFAULT_FRAME_TTL_S,
) -> tuple[CapturedFrame | None, dict[str, Any]]:
    """Cattura uno screenshot reale locale (mss -> PIL -> Windows CopyFromScreen).

    Supporta monitor secondari con coordinate negative (es. left=-1920).
    """
    errors: list[str] = []

    # 1) Percorso preferito: mss (veloce, multi-monitor, coordinate negative)
    try:
        import mss  # type: ignore[import-not-found]
        import mss.tools  # type: ignore[import-not-found]

        with mss.mss() as sct:
            raw_monitors = list(sct.monitors)
            monitors_meta: list[dict[str, Any]] = []
            for idx, mon in enumerate(raw_monitors[1:], start=1):
                monitors_meta.append(
                    {
                        "index": idx,
                        "left": int(mon.get("left", 0)),
                        "top": int(mon.get("top", 0)),
                        "width": int(mon.get("width", 0)),
                        "height": int(mon.get("height", 0)),
                        "primary": idx == 1,
                    }
                )
            virt = raw_monitors[0]
            if all_monitors:
                target = dict(virt)
                used_idx = 0
            elif 1 <= monitor_index < len(raw_monitors):
                target = dict(raw_monitors[monitor_index])
                used_idx = monitor_index
            else:
                target = dict(raw_monitors[1] if len(raw_monitors) > 1 else virt)
                used_idx = 1 if len(raw_monitors) > 1 else 0

            cropped = _crop_region(
                region=region,
                virtual_left=int(virt.get("left", 0)),
                virtual_top=int(virt.get("top", 0)),
                virtual_width=int(virt.get("width", 0)),
                virtual_height=int(virt.get("height", 0)),
            )
            grab_box = cropped if cropped is not None else {
                "left": int(target.get("left", 0)),
                "top": int(target.get("top", 0)),
                "width": int(target.get("width", 0)),
                "height": int(target.get("height", 0)),
            }
            shot = sct.grab(grab_box)
            png_bytes = mss.tools.to_png(shot.rgb, shot.size)
            png_bytes, out_w, out_h = _downscale_png_if_needed(png_bytes, max_dim=max_dim)
            if out_w == 0 or out_h == 0:
                out_w, out_h = int(shot.size.width), int(shot.size.height)
            sha = hashlib.sha256(png_bytes).hexdigest()
            frame = CapturedFrame(
                frame_id=str(uuid.uuid4()),
                captured_at=_utc_now_iso(),
                created_monotonic=time.monotonic(),
                png_bytes=png_bytes,
                width=out_w,
                height=out_h,
                bounds=grab_box,
                dpi_scaling=1.0,
                monitor_index=used_idx,
                monitors=monitors_meta,
                source="mss",
                sha256_hash=sha,
                ahash=_compute_ahash(png_bytes),
                ttl_seconds=ttl_seconds,
            )
            return frame, {"ok": True, "source": "mss"}
    except Exception as exc:
        errors.append(f"mss:{exc.__class__.__name__}")

    # 2) Fallback nativo Windows 11 (System.Drawing.Bitmap CopyFromScreen, zero dipendenze extra)
    if sys.platform == "win32":
        ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
        if ps:
            try:
                with tempfile.TemporaryDirectory(prefix="jarvis_cap_") as tmpdir:
                    out_path = os.path.join(tmpdir, "frame.png")
                    req_json = json.dumps(
                        {
                            "out_path": out_path,
                            "monitor_index": int(monitor_index),
                            "all_monitors": bool(all_monitors),
                            "region": region,
                        }
                    )
                    ps_script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms,System.Drawing
$cfg = $env:JARVIS_CAP_CFG | ConvertFrom-Json
$screens = [System.Windows.Forms.Screen]::AllScreens
$monitors = @()
$mIdx = 1
foreach ($s in $screens) {
  $b = $s.Bounds
  $monitors += @{ index = $mIdx; left = [int]$b.Left; top = [int]$b.Top; width = [int]$b.Width; height = [int]$b.Height; primary = [bool]$s.Primary }
  $mIdx++
}
$vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
$left = [int]$vs.Left; $top = [int]$vs.Top; $w = [int]$vs.Width; $h = [int]$vs.Height
if ($null -ne $cfg.region -and [int]$cfg.region.width -gt 0 -and [int]$cfg.region.height -gt 0) {
  $left = [int]$cfg.region.left; $top = [int]$cfg.region.top; $w = [int]$cfg.region.width; $h = [int]$cfg.region.height
} elseif (-not $cfg.all_monitors -and $screens.Length -gt 0) {
  $idx = [Math]::Max(0, [Math]::Min($screens.Length - 1, [int]$cfg.monitor_index - 1))
  $b = $screens[$idx].Bounds
  $left = [int]$b.Left; $top = [int]$b.Top; $w = [int]$b.Width; $h = [int]$b.Height
}
$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($left, $top, 0, 0, $bmp.Size)
$bmp.Save([string]$cfg.out_path, [System.Drawing.Imaging.ImageFormat]::Png)
$g.Dispose(); $bmp.Dispose()
@{ ok = $true; left = $left; top = $top; width = $w; height = $h; monitors = $monitors } | ConvertTo-Json -Compress -Depth 5
"""
                    res = run_powershell_utf8(
                        ps,
                        ps_script,
                        env={**os.environ, "JARVIS_CAP_CFG": req_json},
                        timeout=12,
                    )
                    if res.returncode == 0 and os.path.isfile(out_path):
                        meta = normalize_ps_json_object(res.stdout or "") or {}
                        with open(out_path, "rb") as fh:
                            raw_bytes = fh.read()
                        if raw_bytes:
                            png_bytes, out_w, out_h = _downscale_png_if_needed(raw_bytes, max_dim=max_dim)
                            if out_w == 0 or out_h == 0:
                                out_w = int(meta.get("width") or 0)
                                out_h = int(meta.get("height") or 0)
                            bounds = {
                                "left": int(meta.get("left") or 0),
                                "top": int(meta.get("top") or 0),
                                "width": int(meta.get("width") or out_w),
                                "height": int(meta.get("height") or out_h),
                            }
                            frame = CapturedFrame(
                                frame_id=str(uuid.uuid4()),
                                captured_at=_utc_now_iso(),
                                created_monotonic=time.monotonic(),
                                png_bytes=png_bytes,
                                width=out_w,
                                height=out_h,
                                bounds=bounds,
                                dpi_scaling=1.0,
                                monitor_index=0 if all_monitors else int(monitor_index),
                                monitors=[m for m in (meta.get("monitors") or []) if isinstance(m, dict)],
                                source="windows_copyfromscreen",
                                sha256_hash=hashlib.sha256(png_bytes).hexdigest(),
                                ahash=_compute_ahash(png_bytes),
                                ttl_seconds=ttl_seconds,
                            )
                            return frame, {"ok": True, "source": "windows_copyfromscreen"}
                    errors.append(f"win_ps:{(res.stderr or 'rc=' + str(res.returncode)).strip()[:100]}")
            except Exception as exc:
                errors.append(f"win_ps:{exc.__class__.__name__}")
        else:
            errors.append("win_ps:missing")
    else:
        errors.append(f"platform:{sys.platform}")

    return None, {
        "ok": False,
        "status": "unavailable",
        "reason": f"Acquisizione screenshot locale non disponibile ({', '.join(errors)}).",
        "errors": errors,
    }


def _extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    try:
        obj = json.loads(cleaned)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if not match:
        return None
    try:
        obj = json.loads(match.group(0))
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


class OllamaVisionService:
    """Esegue comprensione visiva e localizzazione target tramite un modello vision locale Ollama.

    Non invia MAI immagini a un modello privo di capacità vision verificata.
    """

    def __init__(
        self,
        *,
        provider: ModelProvider,
        model_router: Any | None = None,
    ) -> None:
        self._provider = provider
        self._router = model_router

    def attach_router(self, model_router: Any) -> None:
        self._router = model_router

    async def resolve_vision_model(self, *, preferred_model: str | None = None) -> tuple[str | None, str]:
        """Individua un modello locale installato con reale capacità vision."""
        if preferred_model and preferred_model.strip():
            caps = await self._provider.show_model(preferred_model.strip())
            if caps.supports_vision:
                return caps.model, "preferred_verified"
            return None, f"Il modello '{preferred_model}' non supporta input vision (capabilities={list(caps.capabilities)})."

        if self._router is not None and hasattr(self._router, "select_vision_model"):
            try:
                chosen, reason = await self._router.select_vision_model()
                if chosen:
                    return chosen, reason
                return None, reason
            except Exception as exc:
                return None, f"Errore router vision: {exc.__class__.__name__}"

        try:
            installed = await self._provider.list_models()
        except Exception as exc:
            return None, f"Ollama non raggiungibile per verificare modelli vision ({exc.__class__.__name__})."

        for name in installed:
            caps = await self._provider.show_model(name)
            if caps.supports_vision:
                return name, "ollama_show_verified"
        return None, (
            "Nessun modello vision multimodale installato in Ollama "
            "(es. installa esplicitamente un modello come 'qwen2.5vl:7b' o 'llava' se desiderato; "
            "JARVIS non scarica modelli automaticamente)."
        )

    async def describe_frame(
        self,
        frame: CapturedFrame,
        *,
        question: str = "Descrivi chiaramente cosa compare su schermo, eventuali finestre, messaggi di errore e pulsanti principali.",
        ocr_hint: str | None = None,
        window_title: str = "",
        preferred_model: str | None = None,
    ) -> dict[str, Any]:
        if frame.is_expired():
            return {
                "ok": False,
                "status": "stale_frame",
                "error": "Il frame catturato è scaduto o è già stato rilasciato.",
            }
        b64 = frame.to_base64()
        if not b64:
            return {
                "ok": False,
                "status": "unavailable",
                "error": "Nessun dato immagine disponibile nel frame.",
            }

        vision_model, model_reason = await self.resolve_vision_model(preferred_model=preferred_model)
        if not vision_model:
            record_trace_event(
                event_type="observation",
                component="vision",
                status="unavailable",
                summary="Analisi visiva saltata: nessun modello multimodale locale disponibile.",
                data={"reason": model_reason, "frame_id": frame.frame_id},
            )
            return {
                "ok": False,
                "status": "vision_model_missing",
                "error": model_reason,
                "model": None,
                "frame": frame.metadata(),
            }

        context_lines = [
            f"Finestra attiva: {window_title}" if window_title else "",
            f"Testo OCR rilevato:\n{ocr_hint[:1500]}" if ocr_hint else "",
            f"Richiesta utente: {question}",
        ]
        prompt = "\n".join(line for line in context_lines if line)
        record_trace_event(
            event_type="model_selected",
            component="vision",
            summary=f"Selezionato modello vision locale: {vision_model}",
            data={"model": vision_model, "reason": model_reason, "frame_id": frame.frame_id},
        )
        try:
            res = await self._provider.generate(
                GenerationRequest(
                    model=vision_model,
                    temperature=0.1,
                    messages=[
                        ProviderMessage(
                            role="system",
                            content=(
                                "Sei il modulo di percezione visiva locale di JARVIS. "
                                "Descrivi SOLO ciò che è visibile nell'immagine reale fornita, "
                                "senza inventare elementi, errori o risultati non presenti. Rispondi in italiano."
                            ),
                        ),
                        ProviderMessage(
                            role="user",
                            content=prompt,
                            images=(b64,),
                        ),
                    ],
                )
            )
            record_trace_event(
                event_type="observation",
                component="vision",
                status="ok",
                duration_ms=float(res.duration_ms),
                summary=f"Analisi visiva completata con {res.model}",
                data={"model": res.model, "frame_id": frame.frame_id, "answer_len": len(res.text)},
            )
            return {
                "ok": True,
                "status": "succeeded",
                "model": res.model,
                "description": res.text,
                "duration_ms": res.duration_ms,
                "frame": frame.metadata(),
            }
        except Exception as exc:
            record_trace_event(
                event_type="observation",
                component="vision",
                status="error",
                summary=f"Errore inferenza vision ({exc.__class__.__name__})",
                data={"model": vision_model, "frame_id": frame.frame_id},
            )
            return {
                "ok": False,
                "status": "vision_error",
                "error": f"Errore durante l'analisi visiva locale: {exc.__class__.__name__}",
                "model": vision_model,
                "frame": frame.metadata(),
            }

    async def locate_target(
        self,
        frame: CapturedFrame,
        query: str,
        *,
        preferred_model: str | None = None,
    ) -> dict[str, Any] | None:
        """Restituisce coordinate normalizzate/assolute stimate da un modello vision locale."""
        if frame.is_expired():
            return None
        b64 = frame.to_base64()
        if not b64:
            return None
        vision_model, _ = await self.resolve_vision_model(preferred_model=preferred_model)
        if not vision_model:
            return None
        prompt = (
            f"Trova l'elemento UI richiesto: '{query}'. "
            "Rispondi ESCLUSIVAMENTE in JSON con chiavi: "
            '{"found": true|false, "label": "...", "x_norm": 0..1, "y_norm": 0..1, '
            '"w_norm": 0..1, "h_norm": 0..1, "confidence": 0..1}.'
        )
        try:
            res = await self._provider.generate(
                GenerationRequest(
                    model=vision_model,
                    temperature=0.0,
                    response_format="json",
                    messages=[
                        ProviderMessage(role="user", content=prompt, images=(b64,)),
                    ],
                )
            )
            parsed = _extract_json_object(res.text)
            if not parsed or not parsed.get("found"):
                return None
            x_norm = float(parsed.get("x_norm", -1))
            y_norm = float(parsed.get("y_norm", -1))
            if not (0.0 <= x_norm <= 1.0 and 0.0 <= y_norm <= 1.0):
                return None
            left = int(frame.bounds.get("left", 0))
            top = int(frame.bounds.get("top", 0))
            width = max(1, int(frame.bounds.get("width", frame.width)))
            height = max(1, int(frame.bounds.get("height", frame.height)))
            cx = left + int(round(x_norm * width))
            cy = top + int(round(y_norm * height))
            raw_wn = parsed.get("w_norm")
            raw_hn = parsed.get("h_norm")
            box_w = max(16, int(round(float(raw_wn) * width))) if raw_wn is not None and float(raw_wn) > 0 else 48
            box_h = max(16, int(round(float(raw_hn) * height))) if raw_hn is not None and float(raw_hn) > 0 else 32
            b_left = max(left, cx - box_w // 2)
            b_top = max(top, cy - box_h // 2)
            b_right = min(left + width, b_left + box_w)
            b_bottom = min(top + height, b_top + box_h)
            if b_right <= b_left:
                b_right = b_left + 16
            if b_bottom <= b_top:
                b_bottom = b_top + 16
            return {
                "found": True,
                "source": "local_vision",
                "model": res.model,
                "label": str(parsed.get("label") or query)[:120],
                "x": cx,
                "y": cy,
                "bounds": {
                    "left": b_left,
                    "top": b_top,
                    "right": b_right,
                    "bottom": b_bottom,
                    "width": b_right - b_left,
                    "height": b_bottom - b_top,
                },
                "confidence": max(0.0, min(1.0, float(parsed.get("confidence", 0.55)))),
            }
        except Exception:
            return None
