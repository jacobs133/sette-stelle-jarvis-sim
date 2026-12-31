"""Motore locale di Computer Perception, Screen Memory e Stale-Context Guard (JARVIS v0.5.1).

Implementazione indipendente (clean-room) integrata nell'architettura JARVIS:
- Combina finestra attiva, albero Windows UI Automation (non-admin), OCR locale,
  metadati multi-monitor/DPI e hook opzionale per modelli vision locali (zero cloud).
- Protegge automaticamente campi password e sensibili evitando di esporne i valori.
- Risolve target naturali con priorità semantica (uia_ref → automation_id →
  uia_tree → ocr_bbox → vision_localization → screenshot_coords), supporto
  ordinali/posizionali e rilevamento ambiguità con richiesta di chiarimento.
- Gestisce conversione coordinate multi-monitor (anche coordinate negative) e DPI.
- Mantiene una ScreenMemory a breve termine controllata (mai in memoria personale
  permanente) e un PerceptionScheduler anti-ridondanza.
- Su piattaforme non-Windows riporta onestamente ``unavailable`` senza simulare dati.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from app.tools.win32_helpers import enable_dpi_awareness, normalize_ps_json_object, run_powershell_utf8
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.security.auth import redact_secrets

_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)

_SENSITIVE_FIELD_RE = re.compile(
    r"\b(?:password|passwd|passphrase|pwd|pin|cvv|cvc|iban|secret|token|api[_\s-]?key|codice\s+sicurezza|otp)\b",
    re.IGNORECASE,
)

_ORDINAL_PATTERNS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"\b(?:il\s+)?(?:primo|prima|1[°ºo]?|first)\b", re.IGNORECASE), 0),
    (re.compile(r"\b(?:il\s+)?(?:secondo|seconda|2[°ºo]?|second)\b", re.IGNORECASE), 1),
    (re.compile(r"\b(?:il\s+)?(?:terzo|terza|3[°ºo]?|third)\b", re.IGNORECASE), 2),
    (re.compile(r"\b(?:il\s+)?(?:quarto|quarta|4[°ºo]?|fourth)\b", re.IGNORECASE), 3),
    (re.compile(r"\b(?:il\s+)?(?:quinto|quinta|5[°ºo]?|fifth)\b", re.IGNORECASE), 4),
    (re.compile(r"\b(?:l['’]|il\s+)?(?:ultimo|ultima|last)\b", re.IGNORECASE), -1),
)

_POSITIONAL_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:a\s+destra|sulla\s+destra|on\s+the\s+right|rightmost)\b", re.IGNORECASE), "right"),
    (re.compile(r"\b(?:a\s+sinistra|sulla\s+sinistra|on\s+the\s+left|leftmost)\b", re.IGNORECASE), "left"),
    (re.compile(r"\b(?:in\s+alto|sopra|at\s+the\s+top|topmost)\b", re.IGNORECASE), "top"),
    (re.compile(r"\b(?:in\s+basso|sotto|at\s+the\s+bottom|bottommost)\b", re.IGNORECASE), "bottom"),
)

_FORCE_CAPTURE_TRIGGERS = frozenset({"task_start", "window_change", "navigation", "mismatch", "user_screen_ref"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.sub(" ", (text or "").lower()).split() if len(t) >= 2}


def _is_sensitive_element(*, name: str, automation_id: str, control_type: str, is_password: bool) -> bool:
    if is_password:
        return True
    if "password" in (control_type or "").lower():
        return True
    blob = f"{name} {automation_id}".strip()
    return bool(blob and _SENSITIVE_FIELD_RE.search(blob))


def _parse_ordinal_and_position(query: str) -> tuple[str, int | None, str | None]:
    """Estrae eventuali riferimenti ordinali o posizionali da una richiesta naturale."""
    cleaned = (query or "").strip()
    ordinal: int | None = None
    position: str | None = None
    for pat, idx in _ORDINAL_PATTERNS:
        if pat.search(cleaned):
            ordinal = idx
            cleaned = pat.sub(" ", cleaned)
            break
    for pat, pos in _POSITIONAL_HINTS:
        if pat.search(cleaned):
            position = pos
            cleaned = pat.sub(" ", cleaned)
            break
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.;:")
    return cleaned or (query or "").strip(), ordinal, position


def normalize_bounds_payload(payload: dict[str, Any] | None, *, default_w: int = 48, default_h: int = 32) -> dict[str, int] | None:
    """Converte in modo coerente sia ``bounds`` sia coordinate ``{x, y}`` in un bounding box canonico."""
    if not isinstance(payload, dict):
        return None
    raw_bounds = payload.get("bounds")
    if isinstance(raw_bounds, dict):
        try:
            left = int(raw_bounds.get("left", 0))
            top = int(raw_bounds.get("top", 0))
            if "right" in raw_bounds and "bottom" in raw_bounds:
                right = int(raw_bounds["right"])
                bottom = int(raw_bounds["bottom"])
            else:
                right = left + max(1, int(raw_bounds.get("width", default_w)))
                bottom = top + max(1, int(raw_bounds.get("height", default_h)))
            if right > left and bottom > top:
                return {
                    "left": left,
                    "top": top,
                    "right": right,
                    "bottom": bottom,
                    "width": right - left,
                    "height": bottom - top,
                }
        except (TypeError, ValueError):
            pass
    if "x" in payload and "y" in payload:
        try:
            cx = int(round(float(payload["x"])))
            cy = int(round(float(payload["y"])))
            half_w = max(8, default_w // 2)
            half_h = max(8, default_h // 2)
            left = cx - half_w
            top = cy - half_h
            right = left + half_w * 2
            bottom = top + half_h * 2
            return {
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "width": right - left,
                "height": bottom - top,
            }
        except (TypeError, ValueError):
            return None
    return None


@dataclass(slots=True)
class UIElement:
    """Elemento semantico UI normalizzato proveniente da UI Automation, OCR o vision locale."""

    element_id: str
    name: str
    control_type: str = "unknown"
    automation_id: str = ""
    bounds: dict[str, int] | None = None
    enabled: bool = True
    focused: bool = False
    visible: bool = True
    is_password: bool = False
    sensitive: bool = False
    patterns: list[str] = field(default_factory=list)
    value_preview: str = ""
    source: str = "uia"  # "uia" | "ocr" | "fused" | "vision" | "dom"
    confidence: float = 1.0

    def __post_init__(self) -> None:
        if _is_sensitive_element(
            name=self.name,
            automation_id=self.automation_id,
            control_type=self.control_type,
            is_password=self.is_password,
        ):
            self.sensitive = True
            self.value_preview = ""
        elif self.sensitive:
            self.value_preview = ""
        else:
            self.value_preview = redact_secrets(self.value_preview or "")[:160]
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def center(self) -> tuple[int, int] | None:
        if not self.bounds:
            return None
        left = int(self.bounds.get("left", 0))
        top = int(self.bounds.get("top", 0))
        right = int(self.bounds.get("right", left))
        bottom = int(self.bounds.get("bottom", top))
        if right <= left or bottom <= top:
            return None
        return ((left + right) // 2, (top + bottom) // 2)

    def to_dict(self) -> dict[str, Any]:
        c = self.center()
        return {
            "element_id": self.element_id,
            "name": self.name,
            "control_type": self.control_type,
            "automation_id": self.automation_id,
            "bounds": dict(self.bounds) if self.bounds else None,
            "center": [c[0], c[1]] if c else None,
            "enabled": self.enabled,
            "focused": self.focused,
            "visible": self.visible,
            "is_password": self.is_password,
            "sensitive": self.sensitive,
            "patterns": list(self.patterns[:10]),
            "value_preview": "" if (self.is_password or self.sensitive) else self.value_preview[:160],
            "source": self.source,
            "confidence": round(self.confidence, 3),
        }


@dataclass(slots=True)
class PerceptionSnapshot:
    """Istantanea coerente dello stato visivo, spaziale e semantico del desktop locale."""

    snapshot_id: str
    captured_at: str
    window_title: str = ""
    window_hwnd: int = 0
    process_name: str = ""
    window_bounds: dict[str, int] | None = None
    screen_size: dict[str, int] | None = None
    screenshot_size: dict[str, int] | None = None
    dpi_scaling: float = 1.0
    monitors: list[dict[str, Any]] = field(default_factory=list)
    elements: list[UIElement] = field(default_factory=list)
    ocr_text: str | None = None
    ocr_engine: str = "none"
    content_hash: str = ""
    confidence: float = 1.0
    provider_errors: list[dict[str, str]] = field(default_factory=list)
    local_only: bool = True

    def __post_init__(self) -> None:
        self.dpi_scaling = max(0.5, min(4.0, float(self.dpi_scaling or 1.0)))
        if not self.content_hash:
            self.content_hash = compute_snapshot_hash(self)
        if not self.elements and not self.ocr_text:
            self.confidence = min(self.confidence, 0.35)
        self.confidence = max(0.0, min(1.0, float(self.confidence)))

    def to_dict(self, *, max_elements: int = 60) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "captured_at": self.captured_at,
            "window": {
                "title": self.window_title,
                "hwnd": self.window_hwnd,
                "process_name": self.process_name,
                "bounds": dict(self.window_bounds) if self.window_bounds else None,
            },
            "screen": dict(self.screen_size) if self.screen_size else None,
            "screenshot_size": dict(self.screenshot_size) if self.screenshot_size else None,
            "dpi_scaling": round(self.dpi_scaling, 3),
            "monitors": [dict(m) for m in self.monitors[:8]],
            "element_count": len(self.elements),
            "sensitive_element_count": sum(1 for e in self.elements if e.sensitive or e.is_password),
            "elements": [e.to_dict() for e in self.elements[:max_elements]],
            "ocr_engine": self.ocr_engine,
            "ocr_text": redact_secrets(self.ocr_text)[:2000] if self.ocr_text else None,
            "content_hash": self.content_hash,
            "confidence": round(self.confidence, 3),
            "provider_errors": list(self.provider_errors[:10]),
            "local_only": self.local_only,
        }


def compute_virtual_screen_bounds(monitors: list[dict[str, Any]] | None) -> dict[str, int] | None:
    """Calcola il bounding box globale che include monitor secondari e coordinate negative."""
    if not monitors:
        return None
    lefts: list[int] = []
    tops: list[int] = []
    rights: list[int] = []
    bottoms: list[int] = []
    for m in monitors:
        if not isinstance(m, dict):
            continue
        left = int(m.get("left", 0))
        top = int(m.get("top", 0))
        right = int(m.get("right", left + int(m.get("width", 0))))
        bottom = int(m.get("bottom", top + int(m.get("height", 0))))
        if right > left and bottom > top:
            lefts.append(left)
            tops.append(top)
            rights.append(right)
            bottoms.append(bottom)
    if not lefts:
        return None
    return {
        "left": min(lefts),
        "top": min(tops),
        "right": max(rights),
        "bottom": max(bottoms),
        "width": max(rights) - min(lefts),
        "height": max(bottoms) - min(tops),
    }


def screenshot_to_screen(
    x: float,
    y: float,
    snapshot: PerceptionSnapshot,
    *,
    monitor_index: int | None = None,
) -> tuple[int, int]:
    """Converte coordinate pixel di uno screenshot in coordinate fisiche desktop (multi-monitor/DPI)."""
    origin_x = 0
    origin_y = 0
    logical_w: float | None = None
    logical_h: float | None = None

    if monitor_index is not None and 0 <= monitor_index < len(snapshot.monitors):
        mon = snapshot.monitors[monitor_index]
        origin_x = int(mon.get("left", 0))
        origin_y = int(mon.get("top", 0))
        logical_w = float(mon.get("width") or (int(mon.get("right", 0)) - origin_x) or 0) or None
        logical_h = float(mon.get("height") or (int(mon.get("bottom", 0)) - origin_y) or 0) or None
    elif snapshot.monitors:
        vb = compute_virtual_screen_bounds(snapshot.monitors)
        if vb:
            origin_x = vb["left"]
            origin_y = vb["top"]
            logical_w = float(vb["width"]) or None
            logical_h = float(vb["height"]) or None
    elif snapshot.screen_size:
        logical_w = float(snapshot.screen_size.get("width") or 0) or None
        logical_h = float(snapshot.screen_size.get("height") or 0) or None

    shot_w = float((snapshot.screenshot_size or {}).get("width") or 0) or None
    shot_h = float((snapshot.screenshot_size or {}).get("height") or 0) or None

    if logical_w and logical_h and shot_w and shot_h:
        scale_x = logical_w / shot_w
        scale_y = logical_h / shot_h
    else:
        scale_x = scale_y = 1.0 / float(snapshot.dpi_scaling or 1.0)

    return (int(round(origin_x + x * scale_x)), int(round(origin_y + y * scale_y)))


def screen_to_screenshot(
    x: float,
    y: float,
    snapshot: PerceptionSnapshot,
    *,
    monitor_index: int | None = None,
) -> tuple[int, int]:
    """Converte coordinate fisiche desktop (anche negative) in pixel dello screenshot."""
    origin_x = 0
    origin_y = 0
    logical_w: float | None = None
    logical_h: float | None = None

    if monitor_index is not None and 0 <= monitor_index < len(snapshot.monitors):
        mon = snapshot.monitors[monitor_index]
        origin_x = int(mon.get("left", 0))
        origin_y = int(mon.get("top", 0))
        logical_w = float(mon.get("width") or (int(mon.get("right", 0)) - origin_x) or 0) or None
        logical_h = float(mon.get("height") or (int(mon.get("bottom", 0)) - origin_y) or 0) or None
    elif snapshot.monitors:
        vb = compute_virtual_screen_bounds(snapshot.monitors)
        if vb:
            origin_x = vb["left"]
            origin_y = vb["top"]
            logical_w = float(vb["width"]) or None
            logical_h = float(vb["height"]) or None
    elif snapshot.screen_size:
        logical_w = float(snapshot.screen_size.get("width") or 0) or None
        logical_h = float(snapshot.screen_size.get("height") or 0) or None

    shot_w = float((snapshot.screenshot_size or {}).get("width") or 0) or None
    shot_h = float((snapshot.screenshot_size or {}).get("height") or 0) or None

    if logical_w and logical_h and shot_w and shot_h:
        scale_x = shot_w / logical_w
        scale_y = shot_h / logical_h
    else:
        scale_x = scale_y = float(snapshot.dpi_scaling or 1.0)

    return (int(round((x - origin_x) * scale_x)), int(round((y - origin_y) * scale_y)))


def compute_snapshot_hash(snapshot: PerceptionSnapshot) -> str:
    """Calcola hash deterministico del contesto UI per rilevare cambiamenti reali."""
    parts = [
        f"w:{snapshot.window_title.strip().lower()}",
        f"p:{snapshot.process_name.strip().lower()}",
        f"b:{json.dumps(snapshot.window_bounds or {}, sort_keys=True)}",
        f"dpi:{snapshot.dpi_scaling:.2f}",
    ]
    for el in snapshot.elements[:80]:
        parts.append(
            f"e:{el.control_type}|{el.automation_id}|{el.name[:80]}|"
            f"{int(el.enabled)}|{int(el.focused)}|{int(el.visible)}|"
            f"{json.dumps(el.bounds or {}, sort_keys=True)}"
        )
    if snapshot.ocr_text:
        parts.append("ocr:" + snapshot.ocr_text[:600].strip())
    return hashlib.sha256("\n".join(parts).encode("utf-8", errors="ignore")).hexdigest()[:24]


def diff_snapshots(prev: PerceptionSnapshot | None, curr: PerceptionSnapshot) -> dict[str, Any]:
    """Confronta due istantanee successive per verificare se un'azione ha cambiato la UI."""
    if prev is None:
        return {
            "window_changed": True,
            "layout_changed": True,
            "hash_changed": True,
            "added_elements": [e.name for e in curr.elements[:10] if e.name],
            "removed_elements": [],
            "changed_ratio": 1.0,
            "summary": "Prima osservazione della finestra acquisita.",
        }

    window_changed = (
        prev.window_title.strip().lower() != curr.window_title.strip().lower()
        or prev.window_hwnd != curr.window_hwnd
    )
    prev_sigs = {f"{e.control_type}:{e.name.strip().lower()}:{e.automation_id}" for e in prev.elements if e.name}
    curr_sigs = {f"{e.control_type}:{e.name.strip().lower()}:{e.automation_id}" for e in curr.elements if e.name}
    added = sorted(curr_sigs - prev_sigs)
    removed = sorted(prev_sigs - curr_sigs)
    denom = max(1, len(prev_sigs | curr_sigs))
    changed_ratio = round((len(added) + len(removed)) / denom, 3)
    hash_changed = prev.content_hash != curr.content_hash
    layout_changed = prev.window_bounds != curr.window_bounds or hash_changed

    if window_changed:
        summary = f"Finestra cambiata: '{prev.window_title or '(nessuna)'}' → '{curr.window_title or '(nessuna)'}'."
    elif hash_changed:
        summary = f"UI aggiornata ({len(added)} nuovi elementi, {len(removed)} rimossi)."
    else:
        summary = "Nessuna variazione rilevata nella UI osservata."

    return {
        "window_changed": window_changed,
        "layout_changed": layout_changed,
        "hash_changed": hash_changed,
        "added_elements": [s.split(":", 2)[1] for s in added[:12]],
        "removed_elements": [s.split(":", 2)[1] for s in removed[:12]],
        "changed_ratio": changed_ratio,
        "summary": summary,
    }


def _extract_ocr_lines(ocr_text: str | None) -> list[UIElement]:
    if not ocr_text:
        return []
    out: list[UIElement] = []
    for idx, raw_line in enumerate(ocr_text.splitlines(), start=1):
        line = redact_secrets(raw_line.strip())
        if len(line) < 2:
            continue
        out.append(
            UIElement(
                element_id=f"ocr:{idx}",
                name=line[:140],
                control_type="text_line",
                bounds=None,
                enabled=True,
                source="ocr",
                confidence=0.72,
            )
        )
        if len(out) >= 40:
            break
    return out


def _sort_by_position(matches: list[tuple[float, str, UIElement]], position: str) -> list[tuple[float, str, UIElement]]:
    def _key(item: tuple[float, str, UIElement]) -> tuple[int, float]:
        c = item[2].center()
        if c is None:
            return (1, 0.0)
        cx, cy = c
        if position == "right":
            return (0, -float(cx))
        if position == "left":
            return (0, float(cx))
        if position == "top":
            return (0, float(cy))
        if position == "bottom":
            return (0, -float(cy))
        return (0, 0.0)

    return sorted(matches, key=_key)


def _format_resolution(
    snapshot: PerceptionSnapshot,
    query: str,
    score: float,
    strategy: str,
    el: UIElement,
) -> dict[str, Any]:
    center = el.center()
    if strategy == "uia_ref":
        preferred = "uia_invoke"
    elif el.source in {"uia", "fused", "dom"}:
        preferred = "uia_invoke"
    elif el.source == "vision":
        preferred = "vision_coords"
    else:
        preferred = "ocr_visual_hint"
    return {
        "found": True,
        "ambiguous": False,
        "query": query,
        "strategy": strategy,
        "confidence": round(min(1.0, score), 3),
        "preferred_method": preferred,
        "element": el.to_dict(),
        "click_coords": [center[0], center[1]] if center else None,
        "snapshot_hash": snapshot.content_hash,
        "snapshot_id": snapshot.snapshot_id,
    }


def resolve_target(
    snapshot: PerceptionSnapshot,
    query: str,
    *,
    control_type: str | None = None,
    prefer_uia: bool = True,
    element_ref: str | None = None,
    automation_id: str | None = None,
    fallback_coords: tuple[int, int] | None = None,
    vision_localizer: Callable[[PerceptionSnapshot, str], dict[str, Any] | None] | None = None,
    ambiguity_margin: float = 0.06,
) -> dict[str, Any]:
    """Risolve un target UI seguendo la gerarchia di priorità affidabile:

    1. Riferimento stabile UIA (``element_ref`` / ``element_id``)
    2. ``automation_id`` di accessibilità
    3. Albero UI Automation corrente (con supporto ordinali/posizioni e ambiguità)
    4. Testo OCR e bounding box
    5. Localizzazione tramite modello vision locale opzionale
    6. Coordinate screenshot esplicite come fallback finale
    """
    candidates = list(snapshot.elements)
    if not any(e.source == "ocr" for e in candidates) and snapshot.ocr_text:
        candidates.extend(_extract_ocr_lines(snapshot.ocr_text))

    # 1. Riferimento stabile UIA
    if element_ref and element_ref.strip():
        ref_key = element_ref.strip().lower()
        for el in candidates:
            if el.element_id.strip().lower() == ref_key and el.enabled and el.visible:
                return _format_resolution(snapshot, query or element_ref, 1.0, "uia_ref", el)

    # 2. Identificatore di accessibilità esatto
    if automation_id and automation_id.strip():
        aid_key = automation_id.strip().lower()
        for el in candidates:
            if el.automation_id.strip().lower() == aid_key and el.enabled and el.visible:
                return _format_resolution(snapshot, query or automation_id, 0.98, "automation_id", el)

    q_clean = (query or "").strip()
    if not q_clean:
        if fallback_coords is not None:
            sx, sy = int(fallback_coords[0]), int(fallback_coords[1])
            return {
                "found": True,
                "ambiguous": False,
                "query": "",
                "strategy": "screenshot_coords",
                "confidence": 0.45,
                "preferred_method": "screenshot_coords",
                "element": None,
                "click_coords": [sx, sy],
                "snapshot_hash": snapshot.content_hash,
                "snapshot_id": snapshot.snapshot_id,
            }
        return {"found": False, "ambiguous": False, "reason": "Query elemento vuota."}

    q_core, ordinal, position = _parse_ordinal_and_position(q_clean)
    q_low = q_core.lower()
    q_tokens = _tokenize(q_core)
    ct_filter = (control_type or "").strip().lower()

    scored: list[tuple[float, str, UIElement]] = []
    for el in candidates:
        if ct_filter and ct_filter not in el.control_type.lower():
            continue
        if not el.enabled or not el.visible:
            continue
        name_low = el.name.strip().lower()
        aid_low = el.automation_id.strip().lower()
        eid_low = el.element_id.strip().lower()
        if not name_low and not aid_low and eid_low != q_low:
            continue

        score = 0.0
        strategy = "none"
        if eid_low == q_low:
            score = 1.0
            strategy = "uia_ref"
        elif aid_low and aid_low == q_low:
            score = 0.98
            strategy = "automation_id"
        elif name_low == q_low:
            score = 0.96
            strategy = "uia_exact" if el.source != "ocr" else "ocr_bbox"
        elif q_low in name_low or (aid_low and q_low in aid_low):
            score = 0.84
            strategy = "uia_substring" if el.source != "ocr" else "ocr_bbox"
        else:
            el_tokens = _tokenize(f"{el.name} {el.automation_id}")
            if q_tokens and el_tokens:
                overlap = len(q_tokens & el_tokens) / len(q_tokens)
                if overlap >= 0.5:
                    score = round(0.5 + 0.3 * overlap, 3)
                    strategy = "uia_token" if el.source != "ocr" else "ocr_bbox"

        if score <= 0.0:
            continue

        if prefer_uia and el.source in {"uia", "fused", "dom"}:
            score = min(1.0, score + 0.06)
        elif el.source == "ocr":
            score = max(0.0, score - 0.14)

        scored.append((score, strategy, el))

    if scored:
        scored.sort(key=lambda item: item[0], reverse=True)
        top_score = scored[0][0]
        # Considera tutti i candidati equivalenti entro ambiguity_margin.
        near_top = [item for item in scored if (top_score - item[0]) <= ambiguity_margin]

        if position is not None and len(near_top) > 1:
            near_top = _sort_by_position(near_top, position)
            score, strategy, el = near_top[0]
            return _format_resolution(snapshot, q_clean, score, f"{strategy}_{position}", el)

        if ordinal is not None:
            pool = near_top if len(near_top) > 1 else scored
            try:
                score, strategy, el = pool[ordinal]
                return _format_resolution(snapshot, q_clean, score, f"{strategy}_ordinal", el)
            except IndexError:
                return {
                    "found": False,
                    "ambiguous": False,
                    "query": q_clean,
                    "reason": f"Indice ordinale richiesto non disponibile (elementi trovati: {len(pool)}).",
                }

        if len(near_top) > 1:
            # Controlla se i duplicati rappresentano davvero elementi distinti.
            distinct = []
            seen_ids: set[str] = set()
            for sc, st, el in near_top:
                if el.element_id not in seen_ids:
                    seen_ids.add(el.element_id)
                    distinct.append((sc, st, el))
            if len(distinct) > 1:
                labels = [f"{i + 1}. {e.name} ({e.control_type})" for i, (_, _, e) in enumerate(distinct[:4])]
                return {
                    "found": False,
                    "ambiguous": True,
                    "query": q_clean,
                    "candidates": [e.to_dict() for _, _, e in distinct[:5]],
                    "clarification": f"Ho trovato {len(distinct)} elementi simili per '{q_clean}': " + "; ".join(labels) + ". Quale intendi?",
                    "reason": "multiple_matching_elements",
                    "snapshot_hash": snapshot.content_hash,
                }

        score, strategy, el = scored[0]
        return _format_resolution(snapshot, q_clean, score, strategy, el)

    # 5. Fallback locale con modello Vision (accetta sia bounds sia x/y tramite schema unificato)
    if vision_localizer is not None:
        try:
            vis = vision_localizer(snapshot, q_clean)
            v_bounds = normalize_bounds_payload(vis) if isinstance(vis, dict) and vis.get("found") else None
            if isinstance(vis, dict) and vis.get("found") and v_bounds is not None:
                v_el = UIElement(
                    element_id=f"vision:{uuid.uuid4().hex[:8]}",
                    name=str(vis.get("label") or q_clean),
                    control_type=str(vis.get("control_type") or "visual_region"),
                    bounds=v_bounds,
                    source="vision",
                    confidence=float(vis.get("confidence") or 0.65),
                )
                return _format_resolution(snapshot, q_clean, v_el.confidence, "vision_localization", v_el)
        except Exception:
            pass

    # 6. Coordinate screenshot esplicite come fallback finale
    if fallback_coords is not None:
        sx, sy = int(fallback_coords[0]), int(fallback_coords[1])
        return {
            "found": True,
            "ambiguous": False,
            "query": q_clean,
            "strategy": "screenshot_coords",
            "confidence": 0.4,
            "preferred_method": "screenshot_coords",
            "element": None,
            "click_coords": [sx, sy],
            "snapshot_hash": snapshot.content_hash,
            "snapshot_id": snapshot.snapshot_id,
        }

    return {
        "found": False,
        "ambiguous": False,
        "query": q_clean,
        "reason": f"Nessun elemento UI corrispondente a '{q_clean}' nello snapshot corrente.",
    }


@dataclass(slots=True)
class ScreenMemoryEntry:
    """Voce compatta della memoria schermo a breve termine (zero dati sensibili)."""

    entry_id: str
    recorded_at: str
    snapshot_id: str
    window_title: str
    process_name: str
    summary: str
    user_ref: str = ""
    action_taken: str = ""
    diff_summary: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "entry_id": self.entry_id,
            "recorded_at": self.recorded_at,
            "snapshot_id": self.snapshot_id,
            "window_title": self.window_title,
            "process_name": self.process_name,
            "summary": self.summary,
            "user_ref": self.user_ref,
            "action_taken": self.action_taken,
            "diff_summary": self.diff_summary,
        }


class ScreenMemory:
    """Memoria schermo a breve termine controllata (mai salvata nella memoria personale DB)."""

    def __init__(self, *, max_entries: int = 30) -> None:
        self._lock = threading.RLock()
        self._entries: deque[ScreenMemoryEntry] = deque(maxlen=max(4, int(max_entries)))

    def record(
        self,
        snapshot: PerceptionSnapshot,
        *,
        summary: str = "",
        user_ref: str = "",
        action_taken: str = "",
        diff_summary: str = "",
    ) -> ScreenMemoryEntry:
        safe_title = redact_secrets(snapshot.window_title)[:180]
        visible_names = [
            e.name[:40]
            for e in snapshot.elements[:6]
            if e.name and e.visible and not e.sensitive and not e.is_password
        ]
        default_summary = (
            f"Finestra '{safe_title or '(senza titolo)'}' ({len(snapshot.elements)} elementi)"
            + (f": {', '.join(visible_names)}" if visible_names else "")
        )
        entry = ScreenMemoryEntry(
            entry_id=str(uuid.uuid4())[:12],
            recorded_at=snapshot.captured_at or _utc_now_iso(),
            snapshot_id=snapshot.snapshot_id,
            window_title=safe_title,
            process_name=str(snapshot.process_name or "")[:80],
            summary=redact_secrets(summary or default_summary)[:260],
            user_ref=redact_secrets(user_ref)[:140],
            action_taken=redact_secrets(action_taken)[:180],
            diff_summary=redact_secrets(diff_summary)[:200],
        )
        with self._lock:
            self._entries.append(entry)
        return entry

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._entries)[-max(1, min(30, int(limit))):]
        return [item.to_dict() for item in reversed(items)]

    def recall(self, query: str) -> dict[str, Any] | None:
        """Recupera riferimenti come 'finestra precedente', 'pagina prima' o per nome app."""
        q = (query or "").strip().lower()
        with self._lock:
            items = list(self._entries)
        if not items:
            return None
        if any(k in q for k in ("precedente", "prima", "previous", "last window", "finestra prima")):
            if len(items) >= 2:
                return items[-2].to_dict()
            return items[-1].to_dict()
        q_tokens = _tokenize(q)
        for item in reversed(items):
            blob = f"{item.window_title} {item.user_ref} {item.action_taken} {item.summary}".lower()
            if q and q in blob:
                return item.to_dict()
            if q_tokens and q_tokens & _tokenize(blob):
                return item.to_dict()
        return items[-1].to_dict()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


class PerceptionScheduler:
    """Pianificatore leggero che evita screenshot/UIA ridondanti mantenendo freschezza."""

    def __init__(self, *, min_interval_s: float = 0.75, max_staleness_s: float = 12.0) -> None:
        self._lock = threading.RLock()
        self._min_interval_s = max(0.0, float(min_interval_s))
        self._max_staleness_s = max(1.0, float(max_staleness_s))
        self._last_capture_monotonic: float = 0.0
        self._last_trigger: str = ""

    def should_capture(
        self,
        trigger: str,
        *,
        has_snapshot: bool,
        now_monotonic: float | None = None,
    ) -> tuple[bool, str]:
        trig = (trigger or "periodic").strip().lower()
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        with self._lock:
            if not has_snapshot:
                return True, "no_snapshot_yet"
            elapsed = now - self._last_capture_monotonic
            if trig in _FORCE_CAPTURE_TRIGGERS:
                return True, f"trigger:{trig}"
            if trig == "post_action":
                if elapsed >= self._min_interval_s * 0.5:
                    return True, "trigger:post_action"
                return False, "throttled_post_action"
            if elapsed >= self._max_staleness_s:
                return True, "snapshot_stale"
            if elapsed < self._min_interval_s:
                return False, "throttled"
            return False, "snapshot_fresh"

    def mark_captured(self, trigger: str, *, now_monotonic: float | None = None) -> None:
        now = time.monotonic() if now_monotonic is None else float(now_monotonic)
        with self._lock:
            self._last_capture_monotonic = now
            self._last_trigger = (trigger or "manual").strip().lower()

    def status(self) -> dict[str, Any]:
        with self._lock:
            age = None if self._last_capture_monotonic <= 0 else round(max(0.0, time.monotonic() - self._last_capture_monotonic), 2)
            return {
                "min_interval_s": self._min_interval_s,
                "max_staleness_s": self._max_staleness_s,
                "last_trigger": self._last_trigger or None,
                "seconds_since_last_capture": age,
            }


class StaleContextGuard:
    """Impedisce clic/digitazioni cieche quando la finestra o lo snapshot UI sono cambiati."""

    def __init__(self, *, max_repeated_clicks: int = 3) -> None:
        self._lock = threading.RLock()
        self._max_repeated = max(1, int(max_repeated_clicks))
        self._recent_clicks: deque[tuple[str, int, int]] = deque(maxlen=12)

    def check(
        self,
        *,
        current_window_title: str,
        current_snapshot_hash: str | None = None,
        expected_window: str | None = None,
        expected_snapshot_hash: str | None = None,
    ) -> tuple[bool, str]:
        if expected_window and expected_window.strip():
            exp_w = expected_window.strip().lower()
            curr_w = (current_window_title or "").strip().lower()
            if exp_w not in curr_w:
                return (
                    False,
                    f"Finestra attiva cambiata: attesa '{expected_window}', trovata '{current_window_title or '(nessuna)'}'.",
                )
        if expected_snapshot_hash and current_snapshot_hash:
            if expected_snapshot_hash.strip() != current_snapshot_hash.strip():
                return (
                    False,
                    "Lo stato visivo/UI della finestra è cambiato rispetto all'ultima osservazione (snapshot obsoleto).",
                )
        return True, ""

    def record_click(self, snapshot_hash: str, x: int, y: int) -> tuple[bool, str]:
        """Rileva loop di clic identici su una UI che non reagisce."""
        key = (snapshot_hash or "", int(x) // 8, int(y) // 8)
        with self._lock:
            self._recent_clicks.append(key)
            hits = sum(1 for item in self._recent_clicks if item == key)
            if hits > self._max_repeated:
                return (
                    False,
                    f"Bloccato loop di clic ripetuti su ({x}, {y}) senza variazione dello schermo.",
                )
        return True, ""

    def reset(self) -> None:
        with self._lock:
            self._recent_clicks.clear()


def capture_windows_uia_tree_sync(*, title_filter: str = "", max_elements: int = 60, timeout: float = 10.0) -> dict[str, Any]:
    """Acquisisce albero UIA con pattern, flag password, DPI reale e monitor via PowerShell non-admin."""
    if sys.platform != "win32":
        return {"available": False, "reason": "windows_only", "elements": []}
    enable_dpi_awareness()
    ps = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not ps:
        return {"available": False, "reason": "powershell_missing", "elements": []}

    env = {
        **os.environ,
        "JARVIS_UIA_TITLE": title_filter,
        "JARVIS_UIA_MAX": str(max(10, min(120, int(max_elements)))),
    }
    script = r"""
Add-Type -AssemblyName UIAutomationClient | Out-Null
Add-Type -AssemblyName System.Windows.Forms | Out-Null
Add-Type -AssemblyName System.Drawing | Out-Null
try {
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class JarvisWin32 {
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern uint GetDpiForWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern uint GetDpiForSystem();
  [DllImport("user32.dll")] public static extern IntPtr SetProcessDpiAwarenessContext(IntPtr value);
}
"@ -ErrorAction SilentlyContinue | Out-Null
  [void][JarvisWin32]::SetProcessDpiAwarenessContext([IntPtr](-4))
} catch {}
$root = [System.Windows.Automation.AutomationElement]::RootElement
$target = $null
if ($env:JARVIS_UIA_TITLE) {
  $wins = $root.FindAll([System.Windows.Automation.TreeScope]::Children, [System.Windows.Automation.Condition]::TrueCondition)
  foreach ($w in $wins) {
    if ($w.Current.Name -and $w.Current.Name.ToLower().Contains($env:JARVIS_UIA_TITLE.ToLower())) {
      $target = $w; break
    }
  }
} else {
  try {
    $fg = [JarvisWin32]::GetForegroundWindow()
    if ($fg -ne [IntPtr]::Zero) {
      $target = [System.Windows.Automation.AutomationElement]::FromHandle($fg)
    }
  } catch {}
  if (-not $target) {
    try {
      $focused = [System.Windows.Automation.AutomationElement]::FocusedElement
      if ($focused) {
        $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
        $cur = $focused
        while ($cur -and $cur -ne $root) {
          $parent = $walker.GetParent($cur)
          if (-not $parent -or $parent -eq $root) { $target = $cur; break }
          $cur = $parent
        }
        if (-not $target) { $target = $focused }
      }
    } catch {}
  }
}
if (-not $target) { @{ available = $false; reason = "window_not_found"; elements = @() } | ConvertTo-Json -Compress; exit 0 }
$maxEl = [int]$env:JARVIS_UIA_MAX
$els = $target.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$out = @()
$idx = 0
foreach ($e in $els) {
  if ($out.Count -ge $maxEl) { break }
  $c = $e.Current
  $n = [string]$c.Name
  $aid = [string]$c.AutomationId
  if (-not $n -and -not $aid) { continue }
  $r = $c.BoundingRectangle
  $bounds = $null
  if ($r -and -not [double]::IsInfinity($r.Left) -and $r.Width -gt 0 -and $r.Height -gt 0) {
    $bounds = @{ left = [int]$r.Left; top = [int]$r.Top; right = [int]($r.Left + $r.Width); bottom = [int]($r.Top + $r.Height); width = [int]$r.Width; height = [int]$r.Height }
  }
  $isPwd = [bool]$c.IsPassword
  $patterns = @()
  $valPreview = ""
  $tmp = $null
  if ($e.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$tmp)) { $patterns += "Invoke" }
  if ($e.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$tmp)) { $patterns += "SelectionItem" }
  if ($e.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$tmp)) { $patterns += "Toggle" }
  if ($e.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$tmp)) { $patterns += "ExpandCollapse" }
  if ($e.TryGetCurrentPattern([System.Windows.Automation.ScrollPattern]::Pattern, [ref]$tmp)) { $patterns += "Scroll" }
  $vp = $null
  if ($e.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
    $patterns += "Value"
    if (-not $isPwd) {
      try { $valPreview = ([string]$vp.Current.Value).Substring(0, [Math]::Min(120, ([string]$vp.Current.Value).Length)) } catch {}
    }
  }
  $idx++
  $out += @{
    element_id = "uia:$idx"
    name = $n
    control_type = [string]$c.ControlType.ProgrammaticName
    automation_id = $aid
    bounds = $bounds
    enabled = [bool]$c.IsEnabled
    focused = [bool]$c.HasKeyboardFocus
    visible = (-not [bool]$c.IsOffscreen)
    is_password = $isPwd
    patterns = $patterns
    value_preview = $valPreview
  }
}
$tr = $target.Current.BoundingRectangle
$tb = $null
if ($tr -and -not [double]::IsInfinity($tr.Left) -and $tr.Width -gt 0 -and $tr.Height -gt 0) {
  $tb = @{ left = [int]$tr.Left; top = [int]$tr.Top; right = [int]($tr.Left + $tr.Width); bottom = [int]($tr.Top + $tr.Height); width = [int]$tr.Width; height = [int]$tr.Height }
}
$dpiScale = 1.0
try {
  $thwnd = [IntPtr]$target.Current.NativeWindowHandle
  $dpi = 0
  if ($thwnd -ne [IntPtr]::Zero) { $dpi = [int][JarvisWin32]::GetDpiForWindow($thwnd) }
  if ($dpi -le 0) { $dpi = [int][JarvisWin32]::GetDpiForSystem() }
  if ($dpi -gt 0) { $dpiScale = [Math]::Round($dpi / 96.0, 3) }
} catch {
  try {
    $bmp = New-Object System.Drawing.Bitmap(1, 1)
    $gfx = [System.Drawing.Graphics]::FromImage($bmp)
    $dpiScale = [Math]::Round($gfx.DpiX / 96.0, 3)
    $gfx.Dispose(); $bmp.Dispose()
  } catch {}
}
$monitors = @()
$mIdx = 0
foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
  $b = $s.Bounds
  $wa = $s.WorkingArea
  $monitors += @{
    index = $mIdx
    device = [string]$s.DeviceName
    primary = [bool]$s.Primary
    left = [int]$b.Left
    top = [int]$b.Top
    right = [int]$b.Right
    bottom = [int]$b.Bottom
    width = [int]$b.Width
    height = [int]$b.Height
    work_area = @{ left = [int]$wa.Left; top = [int]$wa.Top; right = [int]$wa.Right; bottom = [int]$wa.Bottom; width = [int]$wa.Width; height = [int]$wa.Height }
  }
  $mIdx++
}
$vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
@{
  available = $true
  window_title = [string]$target.Current.Name
  window_hwnd = [int]$target.Current.NativeWindowHandle
  process_id = [int]$target.Current.ProcessId
  window_bounds = $tb
  screen_size = @{ width = [int]$vs.Width; height = [int]$vs.Height; left = [int]$vs.Left; top = [int]$vs.Top }
  monitors = $monitors
  dpi_scaling = $dpiScale
  elements = $out
} | ConvertTo-Json -Compress -Depth 6
"""
    try:
        res = run_powershell_utf8(ps, script, env=env, timeout=timeout)
        if res.returncode != 0:
            return {
                "available": False,
                "reason": (res.stderr or res.stdout or "uia_error").strip()[:200],
                "elements": [],
            }
        parsed = normalize_ps_json_object(res.stdout or "")
        if not parsed:
            return {"available": False, "reason": "uia_invalid_json", "elements": []}
        return parsed
    except Exception as exc:
        return {"available": False, "reason": str(exc)[:180], "elements": []}


class ComputerPerceptionEngine:
    """Gestore centralizzato delle osservazioni dello schermo, memoria breve e antiloop."""

    def __init__(self, *, history_size: int = 10, memory_size: int = 30) -> None:
        self._lock = threading.RLock()
        self._history: deque[PerceptionSnapshot] = deque(maxlen=max(2, history_size))
        self.guard = StaleContextGuard()
        self.memory = ScreenMemory(max_entries=memory_size)
        self.scheduler = PerceptionScheduler()
        self._vision_localizer: Callable[[PerceptionSnapshot, str], dict[str, Any] | None] | None = None
        self._async_vision_localizer: Callable[[PerceptionSnapshot, str], Any] | None = None
        from app.tools.screen_capture import FrameLifecycleManager

        self.frames = FrameLifecycleManager()
        self._last_frame_id: str | None = None

    def set_vision_localizer(self, fn: Callable[[PerceptionSnapshot, str], dict[str, Any] | None] | None) -> None:
        """Registra opzionalmente un localizzatore vision locale sincrono come fallback dopo UIA/OCR."""
        with self._lock:
            self._vision_localizer = fn

    def set_async_vision_localizer(self, fn: Callable[[PerceptionSnapshot, str], Any] | None) -> None:
        """Registra un localizzatore vision asincrono sicuro anche dentro un event loop FastAPI attivo."""
        with self._lock:
            self._async_vision_localizer = fn

    def capture_frame_sync(
        self,
        *,
        monitor_index: int = 1,
        region: dict[str, int] | None = None,
        all_monitors: bool = False,
        max_dim: int = 1600,
        ttl_seconds: float = 120.0,
    ) -> dict[str, Any]:
        """Acquisisce e registra un frame reale desktop preservandolo vivo fino al consumo."""
        from app.tools.screen_capture import capture_desktop_frame_sync, compute_visual_change

        prev = self.frames.get(self._last_frame_id) if self._last_frame_id else None
        frame, info = capture_desktop_frame_sync(
            monitor_index=monitor_index,
            region=region,
            all_monitors=all_monitors,
            max_dim=max_dim,
            ttl_seconds=ttl_seconds,
        )
        if frame is None:
            return {"ok": False, "status": info.get("status", "unavailable"), "reason": info.get("reason", ""), "frame": None}
        change = compute_visual_change(prev, frame)
        self.frames.store(frame)
        with self._lock:
            self._last_frame_id = frame.frame_id
        return {
            "ok": True,
            "status": "succeeded",
            "frame": frame,
            "frame_meta": frame.metadata(),
            "change": change,
        }

    async def capture_frame(
        self,
        *,
        monitor_index: int = 1,
        region: dict[str, int] | None = None,
        all_monitors: bool = False,
        max_dim: int = 1600,
        ttl_seconds: float = 120.0,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self.capture_frame_sync,
            monitor_index=monitor_index,
            region=region,
            all_monitors=all_monitors,
            max_dim=max_dim,
            ttl_seconds=ttl_seconds,
        )

    def release_frame(self, frame_id: str) -> bool:
        return self.frames.release(frame_id)

    def record_snapshot(
        self,
        snapshot: PerceptionSnapshot,
        *,
        trigger: str = "manual",
        user_ref: str = "",
        action_taken: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            prev = self._history[-1] if self._history else None
            diff = diff_snapshots(prev, snapshot)
            self._history.append(snapshot)
            self.scheduler.mark_captured(trigger)
            self.memory.record(
                snapshot,
                user_ref=user_ref,
                action_taken=action_taken,
                diff_summary=str(diff.get("summary") or ""),
            )
            return diff

    @property
    def latest(self) -> PerceptionSnapshot | None:
        with self._lock:
            return self._history[-1] if self._history else None

    def history(self, limit: int = 10) -> list[dict[str, Any]]:
        return self.memory.recent(limit=limit)

    def should_capture(self, trigger: str) -> tuple[bool, str]:
        return self.scheduler.should_capture(trigger, has_snapshot=self.latest is not None)

    def resolve(
        self,
        query: str,
        *,
        control_type: str | None = None,
        element_ref: str | None = None,
        automation_id: str | None = None,
        fallback_coords: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        snap = self.latest
        if snap is None:
            return {
                "found": False,
                "ambiguous": False,
                "reason": "Nessuno snapshot di percezione disponibile. Acquisisci prima uno snapshot.",
            }
        return resolve_target(
            snap,
            query,
            control_type=control_type,
            element_ref=element_ref,
            automation_id=automation_id,
            fallback_coords=fallback_coords,
            vision_localizer=self._vision_localizer,
        )

    async def resolve_async(
        self,
        query: str,
        *,
        control_type: str | None = None,
        element_ref: str | None = None,
        automation_id: str | None = None,
        fallback_coords: tuple[int, int] | None = None,
    ) -> dict[str, Any]:
        """Risolve un elemento UI usando anche il localizzatore Vision asincrono senza bloccare l'event loop."""
        snap = self.latest
        if snap is None:
            return {
                "found": False,
                "ambiguous": False,
                "reason": "Nessuno snapshot di percezione disponibile. Acquisisci prima uno snapshot.",
            }
        # Prima prova UIA/OCR/ref/automation_id senza chiamare vision sincrona sul loop.
        base = resolve_target(
            snap,
            query,
            control_type=control_type,
            element_ref=element_ref,
            automation_id=automation_id,
            fallback_coords=None,
            vision_localizer=None,
        )
        if base.get("found") or base.get("ambiguous"):
            return base
        # Fallback asincrono reale con modello multimodale locale.
        async_loc = self._async_vision_localizer
        if async_loc is not None:
            try:
                vis = await async_loc(snap, query)
                v_bounds = normalize_bounds_payload(vis) if isinstance(vis, dict) and vis.get("found") else None
                if isinstance(vis, dict) and vis.get("found") and v_bounds is not None:
                    v_el = UIElement(
                        element_id=f"vision:{uuid.uuid4().hex[:8]}",
                        name=str(vis.get("label") or query),
                        control_type=str(vis.get("control_type") or "visual_region"),
                        bounds=v_bounds,
                        source="vision",
                        confidence=float(vis.get("confidence") or 0.65),
                    )
                    return _format_resolution(snap, query, v_el.confidence, "vision_localization", v_el)
            except Exception:
                pass
        if fallback_coords is not None:
            sx, sy = int(fallback_coords[0]), int(fallback_coords[1])
            return {
                "found": True,
                "ambiguous": False,
                "query": query,
                "strategy": "screenshot_coords",
                "confidence": 0.4,
                "preferred_method": "screenshot_coords",
                "element": None,
                "click_coords": [sx, sy],
                "snapshot_hash": snap.content_hash,
                "snapshot_id": snap.snapshot_id,
            }
        return base

    def status(self) -> dict[str, Any]:
        snap = self.latest
        return {
            "platform": sys.platform,
            "native_uia_available": sys.platform == "win32",
            "has_snapshot": snap is not None,
            "latest_snapshot_id": snap.snapshot_id if snap else None,
            "latest_window_title": snap.window_title if snap else "",
            "latest_content_hash": snap.content_hash if snap else None,
            "dpi_scaling": snap.dpi_scaling if snap else None,
            "monitor_count": len(snap.monitors) if snap else 0,
            "element_count": len(snap.elements) if snap else 0,
            "screen_memory_count": len(self.memory),
            "live_frames_count": self.frames.live_count(),
            "vision_localizer_configured": self._vision_localizer is not None or self._async_vision_localizer is not None,
            "async_vision_localizer_configured": self._async_vision_localizer is not None,
            "scheduler": self.scheduler.status(),
            "local_only": True,
        }

    async def capture(
        self,
        *,
        title_filter: str = "",
        ocr_text: str | None = None,
        ocr_engine: str = "none",
        max_elements: int = 60,
        trigger: str = "manual",
        user_ref: str = "",
    ) -> dict[str, Any]:
        """Acquisisce uno snapshot reale Windows UIA (+ OCR opzionale) e lo confronta col precedente."""
        raw = await asyncio.to_thread(
            capture_windows_uia_tree_sync,
            title_filter=title_filter,
            max_elements=max_elements,
        )
        if not raw.get("available"):
            return {
                "ok": False,
                "status": "unavailable",
                "reason": str(raw.get("reason") or "perception_unavailable"),
                "snapshot": None,
            }

        elements: list[UIElement] = []
        for idx, item in enumerate(raw.get("elements") or [], start=1):
            if not isinstance(item, dict):
                continue
            elements.append(
                UIElement(
                    element_id=str(item.get("element_id") or f"uia:{idx}"),
                    name=str(item.get("name") or ""),
                    control_type=str(item.get("control_type") or "unknown"),
                    automation_id=str(item.get("automation_id") or ""),
                    bounds=item.get("bounds") if isinstance(item.get("bounds"), dict) else None,
                    enabled=bool(item.get("enabled", True)),
                    focused=bool(item.get("focused", False)),
                    visible=bool(item.get("visible", True)),
                    is_password=bool(item.get("is_password", False)),
                    patterns=[str(p) for p in (item.get("patterns") or []) if p],
                    value_preview=str(item.get("value_preview") or ""),
                    source="uia",
                )
            )
        if ocr_text:
            elements.extend(_extract_ocr_lines(ocr_text))

        monitors_raw = raw.get("monitors")
        monitors = [m for m in monitors_raw if isinstance(m, dict)] if isinstance(monitors_raw, list) else []
        screen_size = raw.get("screen_size") if isinstance(raw.get("screen_size"), dict) else None
        dpi_scaling = float(raw.get("dpi_scaling") or 1.0)

        snap = PerceptionSnapshot(
            snapshot_id=str(uuid.uuid4()),
            captured_at=_utc_now_iso(),
            window_title=str(raw.get("window_title") or ""),
            window_hwnd=int(raw.get("window_hwnd") or 0),
            process_name=str(raw.get("process_id") or ""),
            window_bounds=raw.get("window_bounds") if isinstance(raw.get("window_bounds"), dict) else None,
            screen_size=screen_size,
            dpi_scaling=dpi_scaling,
            monitors=monitors,
            elements=elements,
            ocr_text=ocr_text,
            ocr_engine=ocr_engine,
            confidence=0.92 if elements else 0.55,
            local_only=True,
        )
        diff = self.record_snapshot(snap, trigger=trigger, user_ref=user_ref)
        return {
            "ok": True,
            "status": "succeeded",
            "snapshot": snap.to_dict(max_elements=max_elements),
            "diff": diff,
        }

