"""Motore locale di Computer Perception, UI Change Detection e Stale-Context Guard (JARVIS v0.5.0).

Implementazione indipendente (clean-room) integrata nell'architettura JARVIS:
- Osserva finestra attiva, albero Windows UI Automation (non-admin) e, se disponibile,
  testo OCR locale (zero upload cloud).
- Fonde elementi UIA con metadati spaziali (bounding box, stato enabled/focused, ruolo)
  e preferisce sempre elementi semantici UIA rispetto a coordinate grezze.
- Calcola un ``content_hash`` deterministico per rilevare cambiamenti della UI
  ed evitare clic ripetuti su coordinate obsolete (``StaleContextGuard``).
- Su piattaforme non-Windows riporta onestamente ``unavailable`` senza simulare dati reali.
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
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.security.auth import redact_secrets

_TOKEN_RE = re.compile(r"[^\w]+", re.UNICODE)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tokenize(text: str) -> set[str]:
    return {t for t in _TOKEN_RE.sub(" ", (text or "").lower()).split() if len(t) >= 2}


@dataclass(slots=True)
class UIElement:
    """Elemento semantico UI normalizzato proveniente da UI Automation o OCR locale."""

    element_id: str
    name: str
    control_type: str = "unknown"
    automation_id: str = ""
    bounds: dict[str, int] | None = None
    enabled: bool = True
    focused: bool = False
    value_preview: str = ""
    source: str = "uia"  # "uia" | "ocr" | "fused"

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
            "value_preview": self.value_preview[:160],
            "source": self.source,
        }


@dataclass(slots=True)
class PerceptionSnapshot:
    """Istantanea coerente dello stato visivo e semantico del desktop locale."""

    snapshot_id: str
    captured_at: str
    window_title: str = ""
    window_hwnd: int = 0
    process_name: str = ""
    window_bounds: dict[str, int] | None = None
    screen_size: dict[str, int] | None = None
    elements: list[UIElement] = field(default_factory=list)
    ocr_text: str | None = None
    ocr_engine: str = "none"
    content_hash: str = ""
    local_only: bool = True

    def __post_init__(self) -> None:
        if not self.content_hash:
            self.content_hash = compute_snapshot_hash(self)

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
            "element_count": len(self.elements),
            "elements": [e.to_dict() for e in self.elements[:max_elements]],
            "ocr_engine": self.ocr_engine,
            "ocr_text": redact_secrets(self.ocr_text)[:2000] if self.ocr_text else None,
            "content_hash": self.content_hash,
            "local_only": self.local_only,
        }


def compute_snapshot_hash(snapshot: PerceptionSnapshot) -> str:
    """Calcola hash deterministico del contesto UI per rilevare cambiamenti reali."""
    parts = [
        f"w:{snapshot.window_title.strip().lower()}",
        f"p:{snapshot.process_name.strip().lower()}",
        f"b:{json.dumps(snapshot.window_bounds or {}, sort_keys=True)}",
    ]
    for el in snapshot.elements[:80]:
        parts.append(
            f"e:{el.control_type}|{el.automation_id}|{el.name[:80]}|"
            f"{int(el.enabled)}|{int(el.focused)}|"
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
        line = raw_line.strip()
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
            )
        )
        if len(out) >= 40:
            break
    return out


def resolve_target(
    snapshot: PerceptionSnapshot,
    query: str,
    *,
    control_type: str | None = None,
    prefer_uia: bool = True,
) -> dict[str, Any]:
    """Individua l'elemento UI migliore preferendo sempre UI Automation rispetto a OCR/coordinate."""
    q_clean = (query or "").strip()
    if not q_clean:
        return {"found": False, "reason": "Query elemento vuota."}

    q_low = q_clean.lower()
    q_tokens = _tokenize(q_clean)
    ct_filter = (control_type or "").strip().lower()

    best: tuple[float, str, UIElement] | None = None
    candidates = list(snapshot.elements)
    if not any(e.source == "ocr" for e in candidates) and snapshot.ocr_text:
        candidates.extend(_extract_ocr_lines(snapshot.ocr_text))

    for el in candidates:
        if ct_filter and ct_filter not in el.control_type.lower():
            continue
        name_low = el.name.strip().lower()
        aid_low = el.automation_id.strip().lower()
        if not name_low and not aid_low:
            continue
        if not el.enabled:
            continue

        score = 0.0
        strategy = "none"
        if name_low == q_low or (aid_low and aid_low == q_low):
            score = 1.0
            strategy = "uia_exact" if el.source != "ocr" else "ocr_hint"
        elif q_low in name_low or (aid_low and q_low in aid_low):
            score = 0.85
            strategy = "uia_substring" if el.source != "ocr" else "ocr_hint"
        else:
            el_tokens = _tokenize(f"{el.name} {el.automation_id}")
            if q_tokens and el_tokens:
                overlap = len(q_tokens & el_tokens) / len(q_tokens)
                if overlap >= 0.5:
                    score = round(0.5 + 0.3 * overlap, 3)
                    strategy = "uia_token" if el.source != "ocr" else "ocr_hint"

        if score <= 0.0:
            continue

        if prefer_uia and el.source in {"uia", "fused"}:
            score = min(1.05, score + 0.12)
        elif el.source == "ocr":
            score = max(0.0, score - 0.1)

        if best is None or score > best[0]:
            best = (score, strategy, el)

    if best is None:
        return {
            "found": False,
            "query": q_clean,
            "reason": f"Nessun elemento UI corrispondente a '{q_clean}' nello snapshot corrente.",
        }

    score, strategy, el = best
    center = el.center()
    return {
        "found": True,
        "query": q_clean,
        "strategy": strategy,
        "confidence": round(min(1.0, score), 3),
        "preferred_method": "uia_invoke" if el.source in {"uia", "fused"} else "ocr_visual_hint",
        "element": el.to_dict(),
        "click_coords": [center[0], center[1]] if center else None,
        "snapshot_hash": snapshot.content_hash,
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
    """Acquisisce albero UIA con bounds, enabled, focused e value tramite PowerShell non-admin."""
    if sys.platform != "win32":
        return {"available": False, "reason": "windows_only", "elements": []}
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
  $target = [System.Windows.Automation.AutomationElement]::FocusedElement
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
  $valPreview = ""
  $vp = $null
  if ($e.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
    try { $valPreview = ([string]$vp.Current.Value).Substring(0, [Math]::Min(120, ([string]$vp.Current.Value).Length)) } catch {}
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
    value_preview = $valPreview
  }
}
$tr = $target.Current.BoundingRectangle
$tb = $null
if ($tr -and -not [double]::IsInfinity($tr.Left) -and $tr.Width -gt 0 -and $tr.Height -gt 0) {
  $tb = @{ left = [int]$tr.Left; top = [int]$tr.Top; right = [int]($tr.Left + $tr.Width); bottom = [int]($tr.Top + $tr.Height); width = [int]$tr.Width; height = [int]$tr.Height }
}
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
@{
  available = $true
  window_title = [string]$target.Current.Name
  window_hwnd = [int]$target.Current.NativeWindowHandle
  process_id = [int]$target.Current.ProcessId
  window_bounds = $tb
  elements = $out
} | ConvertTo-Json -Compress -Depth 5
"""
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if res.returncode != 0:
            return {
                "available": False,
                "reason": (res.stderr or res.stdout or "uia_error").strip()[:200],
                "elements": [],
            }
        parsed = json.loads((res.stdout or "{}").strip() or "{}")
        if not isinstance(parsed, dict):
            return {"available": False, "reason": "uia_invalid_json", "elements": []}
        return parsed
    except Exception as exc:
        return {"available": False, "reason": str(exc)[:180], "elements": []}


class ComputerPerceptionEngine:
    """Gestore centralizzato delle osservazioni dello schermo e del controllo antiloop."""

    def __init__(self, *, history_size: int = 10) -> None:
        self._lock = threading.RLock()
        self._history: deque[PerceptionSnapshot] = deque(maxlen=max(2, history_size))
        self.guard = StaleContextGuard()

    def record_snapshot(self, snapshot: PerceptionSnapshot) -> dict[str, Any]:
        with self._lock:
            prev = self._history[-1] if self._history else None
            diff = diff_snapshots(prev, snapshot)
            self._history.append(snapshot)
            return diff

    @property
    def latest(self) -> PerceptionSnapshot | None:
        with self._lock:
            return self._history[-1] if self._history else None

    async def capture(
        self,
        *,
        title_filter: str = "",
        ocr_text: str | None = None,
        ocr_engine: str = "none",
        max_elements: int = 60,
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
                    value_preview=redact_secrets(str(item.get("value_preview") or ""))[:120],
                    source="uia",
                )
            )
        if ocr_text:
            elements.extend(_extract_ocr_lines(ocr_text))

        snap = PerceptionSnapshot(
            snapshot_id=str(uuid.uuid4()),
            captured_at=_utc_now_iso(),
            window_title=str(raw.get("window_title") or ""),
            window_hwnd=int(raw.get("window_hwnd") or 0),
            process_name=str(raw.get("process_id") or ""),
            window_bounds=raw.get("window_bounds") if isinstance(raw.get("window_bounds"), dict) else None,
            elements=elements,
            ocr_text=ocr_text,
            ocr_engine=ocr_engine,
            local_only=True,
        )
        diff = self.record_snapshot(snap)
        return {
            "ok": True,
            "status": "succeeded",
            "snapshot": snap.to_dict(max_elements=max_elements),
            "diff": diff,
        }
