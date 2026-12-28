"""Dynamic Action Discovery & Universal Computer Control Planner (JARVIS v0.4.3).

Consente a JARVIS di interpretare richieste in linguaggio naturale anche quando non
esiste un comando statico dedicato, scoprendo dinamicamente i tool reali presenti
nel ``ToolRegistry`` tramite il ``ModelProvider`` locale.

Garanzie di sicurezza non negoziabili:
- Questo modulo NON esegue MAI comandi né aggira ``PermissionManager`` o ``KillSwitchController``.
- Ogni azione proposta dal modello AI viene validata contro il ``ToolRegistry`` reale;
  tool inventati, argomenti non validi o JSON malformati vengono scartati silenziosamente.
- I livelli di rischio restano esclusivamente lato backend: tutte le operazioni ``HIGH``
  (es. ``os.powershell``, ``os.close_app``, ``os.ui_automation``, ``os.input_control``,
  ``os.clipboard``, ``fs.delete``, ``system.process_kill``) richiedono sempre approvazione GUI.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

# Specchio informativo dei tool ad alto rischio per aiutare il modello a scegliere
# strumenti meno intrusivi quando disponibili (l'enforcement resta sempre nel PermissionManager).
HIGH_RISK_HINT_TOOLS: frozenset[str] = frozenset(
    {
        "os.close_app",
        "os.shell",
        "os.powershell",
        "os.ui_automation",
        "os.input_control",
        "os.clipboard",
        "fs.delete",
        "system.process_kill",
        "dev.git_push",
    }
)

_VOLUME_PERCENT_RE = re.compile(
    r"\b(?:imposta|metti|regola|abbassa|alza|porta|set)?\s*(?:il\s+)?volume\s+"
    r"(?:di\s+sistema\s+|del\s+pc\s+)?(?:al|a|to|at)?\s*(\d{1,3})\s*%?(?=\s|$|[.,;?!])",
    re.IGNORECASE,
)

_EXPLORER_FOLDER_RE = re.compile(
    r"\b(?:apri|mostra|vai\s+(?:a|in|nel|nella)|open)\s+(?:mi\s+)?"
    r"(?:(?:la\s+)?cartella\s+|(?:i|gli|le|il|lo|l')\s*)?"
    r"(download|downloads|scaricati|desktop|documenti|documents|immagini|pictures|musica|music|video|videos)\b",
    re.IGNORECASE,
)

_EXTENSION_ALIASES: dict[str, str] = {
    "pdf": ".pdf",
    "doc": ".doc",
    "docx": ".docx",
    "word": ".docx",
    "xls": ".xls",
    "xlsx": ".xlsx",
    "excel": ".xlsx",
    "ppt": ".ppt",
    "pptx": ".pptx",
    "txt": ".txt",
    "md": ".md",
    "csv": ".csv",
    "json": ".json",
    "zip": ".zip",
    "rar": ".rar",
    "7z": ".7z",
    "png": ".png",
    "jpg": ".jpg",
    "jpeg": ".jpeg",
    "gif": ".gif",
    "webp": ".webp",
    "mp3": ".mp3",
    "wav": ".wav",
    "mp4": ".mp4",
    "mkv": ".mkv",
    "exe": ".exe",
    "py": ".py",
}

_EXT_SEARCH_RE = re.compile(
    r"\b(?:trova|cerca|elenca|mostra|find|search)\s+"
    r"(?:tutti\s+i\s+file\s+|tutte\s+le\s+file\s+|i\s+file\s+|le\s+file\s+|file\s+|"
    r"tutti\s+i\s+|tutte\s+le\s+|i\s+|le\s+)?"
    r"\.?([a-zA-Z0-9]{2,5})\b"
    r"(?:\s+(?:su|sul|sulla|in|nel|nella|dentro)\s+(?:la\s+cartella\s+|il\s+|la\s+)?(desktop|documenti|documents|download|downloads|immagini|pictures|musica|music|video|videos|progetto\s+jarvis))?",
    re.IGNORECASE,
)

_BROWSER_SEARCH_COMPOUND_RE = re.compile(
    r"\b(?:apri|avvia|lancia|open)\s+(?:il\s+)?(chrome|google\s+chrome|edge|microsoft\s+edge|browser)"
    r"\s+e\s+(?:cerca|ricerca|trova|search|google)\s+"
    r"(?:informazioni\s+su(?:lla|llo|lle|l|i|gli)?\s+|notizie\s+su(?:lla|llo|lle|l|i|gli)?\s+|su\s+google\s+)?"
    r"(.{2,180})",
    re.IGNORECASE,
)

_BROWSER_SEARCH_DIRECT_RE = re.compile(
    r"\b(?:cerca|ricerca|google)\s+(?:su|con|in)\s+(chrome|google\s+chrome|edge|microsoft\s+edge|browser)\s+"
    r"(?:informazioni\s+su(?:lla|llo|lle|l|i|gli)?\s+)?(.{2,180})",
    re.IGNORECASE,
)

_CLIPBOARD_READ_RE = re.compile(
    r"\b(?:leggi|mostra|cosa\s+c['’]è|cosa\s+ce|controlla)\s+(?:negli\s+|gli\s+|la\s+)?(?:appunti|clipboard)\b",
    re.IGNORECASE,
)

_CLIPBOARD_WRITE_RE = re.compile(
    r"\b(?:copia|metti|salva)\s+negli\s+appunti\s*[:,-]?\s*([\"']?)(.{1,2000})\1$",
    re.IGNORECASE,
)

_OCR_SCREEN_CUE_RE = re.compile(
    r"\b(?:ocr|screenshot|schermata|cattura\s+lo\s+schermo|leggi\s+(?:il\s+)?testo\s+sullo\s+schermo|"
    r"cosa\s+c['’]è\s+scritto\s+sullo\s+schermo|cosa\s+ce\s+scritto\s+sullo\s+schermo|leggi\s+lo\s+schermo)\b",
    re.IGNORECASE,
)

_WINDOW_QUALIFIER_RE = re.compile(
    r"^(?:tutte\s+le\s+finestre\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"ogni\s+finestra\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"la\s+finestra\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"le\s+finestre\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"tutti\s+i\s+processi\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"il\s+processo\s+(?:di|del|della|dello|degli|delle)\s+|"
    r"all\s+windows\s+of\s+|all\s+)",
    re.IGNORECASE,
)

_COMPUTER_ACTION_CUE_RE = re.compile(
    r"\b(?:pc|computer|windows|schermo|schermata|screenshot|ocr|finestra|finestre|app|applicazione|applicazioni|"
    r"programma|programmi|mouse|clicca|click|tasto|tastiera|digita|scrivi\s+in|scorciatoia|hotkey|"
    r"volume|audio|microfono|muto|cartella|file|desktop|documenti|download|esplora\s+file|explorer|"
    r"appunti|clipboard|powershell|terminale|cmd|comando|processo|processi|disco|spazio|batteria|rete|wifi|ip|"
    r"bluetooth|luminosit[àa]|impostazioni|browser|chrome|edge|spotify|discord|steam|telegram|whatsapp|"
    r"notepad|blocco\s+note|calcolatrice|vscode|duplicati|organizza|riproduci|metti\s+in\s+pausa|salta\s+brano)\b",
    re.IGNORECASE,
)

_DISCOVERY_SYSTEM_PROMPT = (
    "Sei il pianificatore locale di azioni PC per JARVIS su Windows 11. "
    "Ricevi la richiesta dell'utente e il catalogo REALE degli strumenti disponibili. "
    "Restituisci ESCLUSIVAMENTE un array JSON (nessun testo extra) di 0..3 azioni da eseguire:\n"
    '[{"tool": "<nome_esatto_nel_catalogo>", "args": {<parametri>}, "reason": "<motivo breve>"}]\n'
    "Regole obbligatorie:\n"
    "- Usa SOLO nomi di tool presenti esattamente nel catalogo.\n"
    "- Preferisci sempre tool specifici LOW/MEDIUM (es. os.open_app, os.app_action, os.media_control, "
    "os.screen_read, fs.search, fs.list) prima di tool HIGH (os.powershell, os.ui_automation, os.input_control, os.close_app).\n"
    "- Se la richiesta è puramente conversazionale e non richiede azioni sul PC, restituisci [].\n"
    "- Non inventare parametri non previsti dallo schema."
)


@dataclass(slots=True)
class PlannedAction:
    """Singola azione concreta validata contro il registro tool reale."""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    source: str = "deterministic"


def parse_volume_percent(text: str) -> int | None:
    """Estrae una percentuale volume esatta (0..100) da comandi naturali IT/EN."""
    m = _VOLUME_PERCENT_RE.search(text)
    if not m:
        return None
    raw = m.group(1)
    try:
        value = int(raw)
    except ValueError:
        return None
    if not (0 <= value <= 100):
        return None
    # Evita falsi positivi quando l'utente chiede solo "volume" senza numero o con verbo non pertinente
    return value


def parse_explorer_folder(text: str) -> str | None:
    """Estrae alias di cartella utente standard per apertura in Esplora file."""
    low = text.lower()
    if "progetto jarvis" in low:
        return None
    m = _EXPLORER_FOLDER_RE.search(text)
    if not m:
        return None
    alias = m.group(1).strip().lower()
    mapping = {
        "download": "download",
        "downloads": "download",
        "scaricati": "download",
        "desktop": "desktop",
        "documenti": "documenti",
        "documents": "documenti",
        "immagini": "immagini",
        "pictures": "immagini",
        "musica": "musica",
        "music": "musica",
        "video": "video",
        "videos": "video",
    }
    return mapping.get(alias)


def parse_extension_search(text: str) -> tuple[str | None, str] | None:
    """Riconosce ricerche per estensione file (es. 'Trova tutti i PDF sul desktop')."""
    for m in _EXT_SEARCH_RE.finditer(text):
        token = m.group(1).strip().lower().lstrip(".")
        if token not in _EXTENSION_ALIASES:
            continue
        raw_loc = m.group(2)
        loc = raw_loc.strip().lower() if raw_loc else None
        if loc in {"downloads"}:
            loc = "download"
        elif loc in {"documents"}:
            loc = "documenti"
        elif loc in {"pictures"}:
            loc = "immagini"
        elif loc in {"videos"}:
            loc = "video"
        return (loc, _EXTENSION_ALIASES[token])
    return None


def _normalize_browser_alias(raw: str) -> str:
    low = raw.strip().lower()
    if "edge" in low:
        return "edge"
    return "chrome"


def parse_browser_search(text: str) -> tuple[str, str] | None:
    """Riconosce richieste composte 'Apri Chrome e cerca informazioni sulla Ducati Panigale V4'."""
    for regex in (_BROWSER_SEARCH_COMPOUND_RE, _BROWSER_SEARCH_DIRECT_RE):
        m = regex.search(text)
        if not m:
            continue
        browser = _normalize_browser_alias(m.group(1))
        query = m.group(2).strip().rstrip("?!.,;:")
        if len(query) >= 2:
            return (browser, query[:160])
    return None


def parse_clipboard_intent(text: str) -> dict[str, Any] | None:
    """Riconosce richieste su appunti (eseguite sempre tramite os.clipboard HIGH)."""
    mw = _CLIPBOARD_WRITE_RE.search(text)
    if mw:
        payload = mw.group(2).strip()
        if payload:
            return {"action": "write", "text": payload}
    if _CLIPBOARD_READ_RE.search(text):
        return {"action": "read"}
    return None


def wants_ocr_screen_read(text: str) -> bool:
    return bool(_OCR_SCREEN_CUE_RE.search(text))


def strip_window_qualifiers(raw: str) -> str:
    """Normalizza espressioni come 'tutte le finestre di Chrome' -> 'Chrome'."""
    cleaned = _WINDOW_QUALIFIER_RE.sub("", raw.strip()).strip(" \"'.,;:")
    return cleaned or raw.strip()


def looks_like_computer_request(text: str) -> bool:
    """Heuristica veloce per evitare chiamate LLM extra su pura conversazione."""
    if not text or len(text.strip()) < 4:
        return False
    return bool(_COMPUTER_ACTION_CUE_RE.search(text))


def extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    """Estrae in modo tollerante e sicuro un array JSON dalla risposta del modello locale."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return []
    # Rimuovi eventuali code fence Markdown
    fence = re.search(r"```(?:json)?\s*(\[[\s\S]*?\])\s*```", cleaned, re.IGNORECASE)
    candidate = fence.group(1) if fence else cleaned
    if not candidate.startswith("["):
        start = candidate.find("[")
        end = candidate.rfind("]")
        if start == -1 or end <= start:
            return []
        candidate = candidate[start : end + 1]
    try:
        parsed = json.loads(candidate)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def build_tool_catalog(registry: Any, *, max_tools: int = 32) -> list[dict[str, Any]]:
    """Produce un catalogo compatto dei tool reali disponibili nel ToolRegistry."""
    if registry is None:
        return []
    if hasattr(registry, "list_catalog"):
        raw_items = registry.list_catalog()
    else:
        return []
    compact: list[dict[str, Any]] = []
    for item in raw_items[:max_tools]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        if not name:
            continue
        avail = item.get("availability") if isinstance(item.get("availability"), dict) else {}
        schema = item.get("parameters_schema") if isinstance(item.get("parameters_schema"), dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        compact.append(
            {
                "name": name,
                "description": str(item.get("description") or "")[:140],
                "available": bool(avail.get("available", True)),
                "risk": str(item.get("risk_level") or ("high" if name in HIGH_RISK_HINT_TOOLS else "medium")),
                "requires_gui_approval": name in HIGH_RISK_HINT_TOOLS or str(item.get("risk_level") or "") == "high",
                "params": list(props.keys())[:10],
            }
        )
    return compact


class UniversalComputerPlanner:
    """Dynamic Action Discovery guidata dal modello AI locale sui tool reali registrati."""

    def __init__(self, *, max_actions: int = 3) -> None:
        self._max_actions = max(1, min(5, max_actions))

    async def discover_actions(
        self,
        text: str,
        *,
        registry: Any | None,
        provider: Any | None,
        max_actions: int | None = None,
    ) -> list[PlannedAction]:
        """Interroga il modello locale per scoprire azioni compatibili col ToolRegistry reale."""
        if registry is None or provider is None or not hasattr(provider, "generate"):
            return []
        if not looks_like_computer_request(text):
            return []

        catalog = build_tool_catalog(registry)
        if not catalog:
            return []

        # Solo i nomi realmente esistenti nel registro possono essere accettati
        valid_names = {entry["name"] for entry in catalog}
        limit = max(1, min(5, max_actions or self._max_actions))

        user_prompt = (
            f"Richiesta utente:\n{text.strip()[:500]}\n\n"
            f"Catalogo tool reali:\n{json.dumps(catalog, ensure_ascii=False)}"
        )
        req = _build_generation_request(_DISCOVERY_SYSTEM_PROMPT, user_prompt)
        try:
            gen_result = await provider.generate(req)
        except Exception:
            return []

        raw_reply = str(getattr(gen_result, "text", "") or "")
        items = extract_json_array(raw_reply)
        planned: list[PlannedAction] = []
        seen: set[tuple[str, str]] = set()
        for entry in items:
            if len(planned) >= limit:
                break
            tool_name = str(entry.get("tool") or "").strip().lower()
            if not tool_name or tool_name not in valid_names:
                continue
            args = entry.get("args")
            if args is None:
                args = {}
            if not isinstance(args, dict):
                continue
            if hasattr(registry, "get") and registry.get(tool_name) is None:
                continue
            dedup_key = (tool_name, json.dumps(args, sort_keys=True, ensure_ascii=False))
            if dedup_key in seen:
                continue
            seen.add(dedup_key)
            reason = str(entry.get("reason") or f"Azione scoperta dinamicamente per '{tool_name}'.").strip()[:200]
            planned.append(
                PlannedAction(
                    tool=tool_name,
                    args=dict(args),
                    reason=reason,
                    source="llm_discovery",
                )
            )
        return planned


def _build_generation_request(system_prompt: str, user_prompt: str) -> Any:
    """Costruisce una GenerationRequest compatibile con ModelProvider senza hard-fail nei test isolati."""
    try:
        from app.providers.base import GenerationRequest, ProviderMessage

        return GenerationRequest(
            messages=[
                ProviderMessage(role="system", content=system_prompt),
                ProviderMessage(role="user", content=user_prompt),
            ],
            temperature=0.0,
        )
    except Exception:
        from types import SimpleNamespace

        return SimpleNamespace(
            messages=[
                SimpleNamespace(role="system", content=system_prompt),
                SimpleNamespace(role="user", content=user_prompt),
            ],
            model=None,
            conversation_id=None,
            temperature=0.0,
            num_ctx=None,
        )


def format_tool_suggestions_hint(data: Any) -> str:
    """Formatta eventuali suggerimenti e tentativi falliti restituiti dai tool OS."""
    if not isinstance(data, dict):
        return ""
    parts: list[str] = []
    suggestions = data.get("suggestions")
    if isinstance(suggestions, list) and suggestions:
        names = [
            str(s.get("name") or s.get("id") or s) if isinstance(s, dict) else str(s)
            for s in suggestions[:5]
        ]
        parts.append("Suggerimenti simili trovati: " + ", ".join(n for n in names if n))
    attempts = data.get("attempts")
    if isinstance(attempts, list) and attempts:
        tried = [
            f"{a.get('method') or a.get('source') or '?'}: {'ok' if a.get('ok') else (a.get('error_code') or a.get('error') or 'fallito')}"
            for a in attempts[:4]
            if isinstance(a, dict)
        ]
        if tried:
            parts.append("Metodi provati: " + "; ".join(tried))
    return " · ".join(parts)
