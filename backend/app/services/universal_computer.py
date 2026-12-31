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
    r"cosa\s+c['’]è\s+scritto\s+sullo\s+schermo|cosa\s+ce\s+scritto\s+sullo\s+schermo|leggi\s+lo\s+schermo|"
    r"cosa\s+(?:sto|stiamo|vedi|appare|compare)\s+(?:guardando|vedendo|sullo?\s+schermo|qui|ora)|"
    r"(?:guarda|osserva|vedi|descrivi|descrivimi|analizza|controlla)\s+"
    r"(?:lo\s+schermo|la\s+schermata|questa\s+finestra|la\s+finestra|cosa\s+sta\s+succedendo|l'errore|questo\s+errore|"
    r"questo\s+messaggio|questo\s+pulsante|questo\s+bottone|questo\s+tasto|questo\s+elemento|questo\s+campo|"
    r"questa\s+icona|questo\s+popup|questo\s+avviso|questa\s+dialog|il\s+desktop)|"
    r"(?:che|quale)\s+(?:errore|messaggio|finestra|popup|avviso)\s+(?:[eè]\s+compars[oa]|compare|vedi|appare|mi\s+[eè]\s+uscit[oa])|"
    r"dove\s+(?:devo|dovrei|posso)\s+cliccare|"
    r"look\s+at\s+(?:the|my)\s+screen|what(?:'s| is)\s+on\s+(?:the|my)\s+screen|describe\s+this\s+window|where\s+should\s+i\s+click)\b",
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
    "Sei il motore di ragionamento operativo locale di JARVIS su Windows 11. "
    "Comprendi l'obiettivo reale dell'utente considerando significato semantico, richieste indirette, "
    "espressioni colloquiali, riferimenti contestuali (es. 'aprilo', 'quello di prima', 'più basso') "
    "e il catalogo REALE degli strumenti disponibili.\n"
    "Restituisci ESCLUSIVAMENTE un array JSON (nessun testo extra) di 0..4 azioni ordinate:\n"
    '[{"tool": "<nome_esatto_nel_catalogo>", "args": {<parametri>}, "reason": "<obiettivo breve>"}]\n'
    "Regole obbligatorie:\n"
    "- Ragiona sull'obiettivo finale, non su singole parole chiave.\n"
    "- Distingui SEMPRE tra: (a) aprire un sito (os.app_action open_url), (b) cercare informazioni sul web (web.search/web.fetch), "
    "(c) cercare o avviare musica in Spotify (os.app_action spotify play/search/now_playing), "
    "(d) aprire una cartella Windows (os.app_action explorer open_folder con alias es. 'download', 'desktop', 'documenti'), "
    "(e) leggere file dentro una cartella (fs.list/fs.search/fs.read).\n"
    "- Usa SOLO nomi di tool presenti esattamente nel catalogo.\n"
    "- Preferisci sempre tool specifici LOW/MEDIUM (os.open_app, os.app_action, os.media_control, "
    "os.screen_read, os.list_windows, os.list_apps, fs.search, fs.list, fs.read, system.read, web.search, web.fetch) "
    "prima di tool HIGH (os.powershell, os.ui_automation, os.input_control, os.close_app, os.clipboard).\n"
    "- Se la richiesta è puramente conversazionale, creativa o informativa senza necessità di agire sul PC/web, restituisci [].\n"
    "- Se l'utente fa riferimento a un'app, file, ricerca o brano citato nei turni precedenti, risolvi il riferimento usando il contesto.\n"
    "- Non inventare parametri non previsti dallo schema."
)

_RECOVERY_SYSTEM_PROMPT = (
    "Sei il modulo di adattamento errori di JARVIS su Windows 11. "
    "Un tentativo precedente sul computer è fallito. Analizza la causa probabile, i suggerimenti/tentativi restituiti "
    "e il catalogo REALE degli strumenti disponibili.\n"
    "Proponi al massimo 1 azione alternativa sicura per raggiungere comunque l'obiettivo dell'utente, "
    "oppure restituisci [] se non esiste un metodo sicuro alternativo.\n"
    "Restituisci ESCLUSIVAMENTE un array JSON:\n"
    '[{"tool": "<nome_esatto_nel_catalogo>", "args": {<parametri>}, "reason": "<perché questa alternativa risolve il problema>"}]\n'
    "Regole obbligatorie:\n"
    "- Non ripetere lo stesso identico tentativo fallito.\n"
    "- Se sono presenti 'suggestions' simili (es. nome reale dell'app installata), usale per correggere i parametri.\n"
    "- Usa SOLO nomi presenti esattamente nel catalogo.\n"
    "- Se serve prima osservare lo stato (es. os.list_apps, os.list_windows, os.screen_read), fallo come passo sicuro LOW."
)

_TRIVIAL_CHAT_RE = re.compile(
    r"^\s*(?:ciao|salve|buongiorno|buonasera|buonanotte|hey|ehi|hi|hello|grazie|grazie\s+mille|"
    r"prego|ok|okay|va\s+bene|perfetto|capito|d['’]accordo|arrivederci|a\s+presto|no|s[ìi]|bene|tutto\s+bene)"
    r"[!.?\s]*$",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ReasoningContext:
    """Contesto semantico completo fornito al motore di ragionamento universale."""

    history: list[dict[str, str]] = field(default_factory=list)
    memory_summary: str = ""
    allowed_roots: list[str] = field(default_factory=list)
    recent_tools: list[str] = field(default_factory=list)
    system_hints: dict[str, Any] = field(default_factory=dict)
    experience_hints: str = ""
    avoided_strategies: list[dict[str, Any]] = field(default_factory=list)


def build_cognitive_stage_trace(
    *,
    goal: str,
    intent_understood: bool = True,
    context_loaded: bool = False,
    missing_info: list[str] | None = None,
    planned_actions: list[Any] | None = None,
    outcomes: list[Any] | None = None,
    permission_blocked: bool = False,
    final_status: str = "none",
) -> dict[str, Any]:
    """Traccia compatta degli 11 stadi cognitivi reali per diagnostica e verifica."""
    executed_tools = [getattr(o, "tool", "") for o in (outcomes or ()) if getattr(o, "tool", "")]
    verified_all = bool(outcomes) and all(bool(getattr(o, "verified", False)) for o in (outcomes or ()))
    recovered = any(getattr(o, "adapted_from", None) for o in (outcomes or ()))
    return {
        "goal": (goal or "")[:240],
        "stages": {
            "1_request_understanding": "ok" if intent_understood else "unclear",
            "2_context_memory": "loaded" if context_loaded else "empty",
            "3_goal_identification": "ok" if bool((goal or "").strip()) else "missing",
            "4_missing_info_check": "missing" if (missing_info or []) else "complete",
            "5_planning": f"{len(planned_actions or ())} azioni" if planned_actions else "direct_or_chat",
            "6_tool_selection": executed_tools[:8],
            "7_risk_permissions": "awaiting_or_blocked" if permission_blocked else "checked",
            "8_execution": "executed" if executed_tools else "skipped",
            "9_observation": "observed" if outcomes else "none",
            "10_verification_correction": (
                "verified_after_recovery" if (verified_all and recovered)
                else ("verified" if verified_all else ("unverified_or_failed" if outcomes else "not_applicable"))
            ),
            "11_final_response_status": final_status,
        },
        "missing_info": list(missing_info or ()),
    }


@dataclass(slots=True)
class ConfidenceVector:
    """Vettore di confidenza a 6 assi (mai sostitutivo dei controlli PermissionManager)."""

    intent: float = 0.75
    action: float = 0.75
    target: float = 0.75
    execution: float = 0.75
    safety: float = 1.0
    completion: float = 0.5

    def __post_init__(self) -> None:
        self.intent = max(0.0, min(1.0, float(self.intent)))
        self.action = max(0.0, min(1.0, float(self.action)))
        self.target = max(0.0, min(1.0, float(self.target)))
        self.execution = max(0.0, min(1.0, float(self.execution)))
        self.safety = max(0.0, min(1.0, float(self.safety)))
        self.completion = max(0.0, min(1.0, float(self.completion)))

    @property
    def overall(self) -> float:
        return round(
            min(
                1.0,
                max(
                    0.0,
                    0.18 * self.intent
                    + 0.16 * self.action
                    + 0.22 * self.target
                    + 0.16 * self.execution
                    + 0.14 * self.safety
                    + 0.14 * self.completion,
                ),
            ),
            3,
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "intent": round(self.intent, 3),
            "action": round(self.action, 3),
            "target": round(self.target, 3),
            "execution": round(self.execution, 3),
            "safety": round(self.safety, 3),
            "completion": round(self.completion, 3),
            "overall": self.overall,
        }


def evaluate_confidence_escalation(
    vec: ConfidenceVector,
    *,
    is_high_risk: bool = False,
    ambiguous_target: bool = False,
    stale_context: bool = False,
) -> dict[str, Any]:
    """Politica deterministica di escalation basata su confidenza multi-asse.

    Restituisce ``decision`` tra: ``proceed``, ``fresh_perception``, ``replan``, ``clarify``.
    La confidenza NON può mai bypassare PermissionManager o le conferme GUI HIGH.
    """
    if stale_context:
        return {
            "decision": "fresh_perception",
            "reason": "Contesto UI obsoleto: acquisire un nuovo snapshot prima di procedere.",
            "confidence": vec.to_dict(),
            "permission_override_allowed": False,
        }
    if ambiguous_target or vec.intent < 0.45:
        return {
            "decision": "clarify",
            "reason": "Intento o bersaglio ambiguo: richiedere un breve chiarimento all'utente.",
            "confidence": vec.to_dict(),
            "permission_override_allowed": False,
        }
    if vec.target < 0.55:
        return {
            "decision": "fresh_perception",
            "reason": "Confidenza bassa sul bersaglio UI: ripetere la percezione con UIA/OCR/vision.",
            "confidence": vec.to_dict(),
            "permission_override_allowed": False,
        }
    if vec.action < 0.55 or (is_high_risk and vec.safety < 0.85):
        return {
            "decision": "replan",
            "reason": "Piano incerto o margine di sicurezza insufficiente: riformulare una strategia alternativa più sicura.",
            "confidence": vec.to_dict(),
            "permission_override_allowed": False,
        }
    return {
        "decision": "proceed",
        "reason": "Confidenza sufficiente per procedere (subject to PermissionManager).",
        "confidence": vec.to_dict(),
        "permission_override_allowed": False,
    }


def choose_reasoning_tier(
    text: str,
    *,
    complexity_hint: str | None = None,
    has_failure: bool = False,
    multi_step: bool = False,
) -> str:
    """Seleziona livello di ragionamento a due stadi ('fast' vs 'main') per il Model Router.

    - ``fast``: comandi singoli, chiari, deterministici o read-only a bassa complessità.
    - ``main``: pianificazione multi-step, recovery da errori, ambiguità o task complessi.
    """
    hint = (complexity_hint or "").strip().lower()
    if hint in {"fast", "main"}:
        return hint
    if has_failure or multi_step:
        return "main"
    cleaned = (text or "").strip()
    if len(cleaned) > 180:
        return "main"
    low = cleaned.lower()
    complex_cues = (
        " poi ",
        " dopo ",
        " infine ",
        " e poi ",
        "organizza",
        "analizza",
        "confronta",
        "pianifica",
        "workflow",
        "multi",
        "automatizza",
        "debug",
        "risolvi",
        "perché",
        "perche",
    )
    if any(cue in low for cue in complex_cues):
        return "main"
    return "fast"


@dataclass(slots=True)
class ExecutionOutcome:
    """Esito verificabile di un singolo passaggio operativo con separazione tra intenzione, esecuzione e verifica."""

    tool: str
    args: dict[str, Any]
    status: str  # "completed" | "partially_completed" | "succeeded" | "partial" | "failed" | "awaiting_approval" | "unavailable" | "impossible"
    summary: str = ""
    error: str = ""
    attempt: int = 1
    adapted_from: str | None = None
    data: Any = None
    approval_id: str | None = None
    stage: str = "action_executed"  # "intent_recognized" | "plan_generated" | "tool_invoked" | "action_executed" | "result_observed" | "task_verified"
    verified: bool = False
    evidence: str = ""
    confidence: ConfidenceVector | None = None
    failure_category: str = ""

    def to_compact_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "args": self.args,
            "status": self.status,
            "stage": self.stage,
            "verified": self.verified,
            "evidence": self.evidence[:200],
            "summary": self.summary[:240],
            "error": self.error[:240],
            "attempt": self.attempt,
            "adapted_from": self.adapted_from,
            "failure_category": self.failure_category or None,
            "confidence": self.confidence.to_dict() if self.confidence else None,
        }


NON_IDEMPOTENT_NO_BLIND_RETRY_TOOLS: frozenset[str] = frozenset(
    {
        "fs.delete",
        "fs.write",
        "fs.move",
        "fs.rename",
        "fs.organize",
        "os.input_control",
        "os.clipboard",
        "os.powershell",
        "os.shell",
        "os.close_app",
        "system.process_kill",
        "dev.git_commit",
        "dev.git_push",
    }
)


def can_safely_retry(tool_name: str, *, status: str = "", outcome_uncertain: bool = False) -> tuple[bool, str]:
    """Impedisce il retry cieco di azioni non idempotenti o con esito incerto."""
    name = (tool_name or "").strip().lower()
    st = (status or "").strip().lower()
    if st in {"awaiting_approval", "denied", "rate_limited", "kill_switch_active", "internet_disabled"}:
        return False, f"Stato '{st}' non ritentabile automaticamente."
    if name in NON_IDEMPOTENT_NO_BLIND_RETRY_TOOLS:
        return False, f"Tool '{name}' non idempotente: vietato il retry cieco per evitare effetti collaterali doppi."
    if outcome_uncertain:
        return False, f"Esito incerto per '{name}': richiede nuova osservazione o conferma utente prima di ritentare."
    return True, ""


def canonicalize_execution_status(status: str) -> str:
    """Normalizza qualunque stato operativo in uno stato canonico onesto."""
    st = (status or "").strip().lower()
    mapping = {
        "planned": "planned",
        "pending": "planned",
        "awaiting_approval": "awaiting_permission",
        "awaiting_permission": "awaiting_permission",
        "waiting_approval": "awaiting_permission",
        "running": "running",
        "completed": "succeeded",
        "succeeded": "succeeded",
        "ok": "succeeded",
        "failed": "failed",
        "denied": "failed",
        "timeout": "failed",
        "rate_limited": "failed",
        "partial": "partially_completed",
        "partially_completed": "partially_completed",
        "draft_only": "partially_completed",
        "stale_context": "needs_review",
        "needs_review": "needs_review",
        "unavailable": "needs_review",
        "impossible": "needs_review",
        "windows_only": "needs_review",
        "internet_disabled": "needs_review",
        "cancelled": "cancelled",
        "kill_switch_active": "cancelled",
    }
    return mapping.get(st, "needs_review")


def verify_tool_result(tool_name: str, args: dict[str, Any], result: Any) -> tuple[str, str, bool, str]:
    """Valuta in modo indipendente se il risultato di un tool è davvero verificato.

    Restituisce ``(status, stage, verified, evidence)`` distinguendo rigorosamente tra:
    - ``succeeded`` (evidenza osservata del risultato reale),
    - ``partially_completed`` (azione avviata ma risultato non ancora confermato o sola bozza),
    - ``stale_context`` (UI cambiata rispetto all'osservazione iniziale),
    - ``awaiting_approval`` (bloccata in attesa di conferma GUI),
    - ``cancelled`` (interrotta da Kill Switch o cancellazione esplicita),
    - ``unavailable`` (funzionalità/risorsa/rete non disponibile),
    - ``failed`` (errore reale o permesso negato).
    """
    def _get(obj: Any, key: str, default: Any = None) -> Any:
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    raw_status = str(_get(result, "status", "") or "").strip().lower()
    ok = bool(_get(result, "ok", False))
    cancelled = bool(_get(result, "cancelled", False))
    data = _get(result, "data", result if isinstance(result, dict) else None)
    summary = str(_get(result, "summary", "") or "")
    error = str(_get(result, "error", "") or "")
    canonical_path = _get(result, "canonical_path", None)

    if cancelled or raw_status in {"cancelled", "kill_switch_active"}:
        return "cancelled", "cancelled", False, error or summary or "Operazione interrotta."
    if raw_status == "awaiting_approval":
        return "awaiting_approval", "tool_invoked", False, f"In attesa di approvazione GUI ({_get(result, 'approval_id', '')})."
    if raw_status == "denied":
        return "failed", "permission_denied", False, error or summary or "Operazione negata dal Permission Manager."
    if raw_status == "stale_context":
        return "stale_context", "result_observed", False, error or summary or "Contesto UI cambiato prima dell'azione."
    if raw_status in {"unavailable", "windows_only", "internet_disabled"}:
        return "unavailable", "tool_invoked", False, error or summary
    if raw_status == "partially_completed":
        return "partially_completed", "action_executed", False, error or str(_get(data, "warning", "") or summary)
    if not ok:
        return "failed", "action_executed", False, error or summary

    # Verifica basata su evidenza concreta in base al tipo di tool
    if tool_name == "os.open_app":
        if isinstance(data, dict) and data.get("verified") is True:
            pid = data.get("pid")
            target = data.get("app") or args.get("app") or "applicazione"
            ev = f"Avvio confermato per {target}" + (f" (PID {pid})." if pid else ".")
            return "succeeded", "task_verified", True, ev
        return "partially_completed", "action_executed", False, "Avvio richiesto senza conferma osservata del processo o della finestra."

    if tool_name == "os.close_app":
        if isinstance(data, dict):
            closed_count = int(data.get("closed_count") or 0)
            if closed_count > 0:
                return "succeeded", "task_verified", True, f"Chiusi {closed_count} processi."
            return "failed", "result_observed", False, "Nessun processo trovato o chiuso."
        return "partially_completed", "action_executed", False, "Chiusura richiesta senza conteggio processi verificato."

    if tool_name in {"fs.write", "fs.mkdir"}:
        if isinstance(data, dict):
            path_ev = data.get("path") or canonical_path or args.get("path")
            has_bytes = data.get("bytes_written") is not None or data.get("size_bytes") is not None
            has_created = bool(data.get("created") or data.get("exists") or data.get("written") or path_ev)
            if path_ev and (tool_name == "fs.mkdir" or has_bytes or has_created):
                extra = f" ({data.get('bytes_written')} byte)" if data.get("bytes_written") is not None else ""
                return "succeeded", "task_verified", True, f"Confermato su percorso {path_ev}{extra}."
        if canonical_path:
            return "succeeded", "result_observed", True, f"Confermato su percorso {canonical_path}."
        return "partially_completed", "action_executed", False, "Operazione filesystem segnalata senza conferma del percorso."

    if tool_name == "fs.read":
        if isinstance(data, dict):
            has_content = any(
                k in data and data.get(k) is not None
                for k in ("content", "text", "preview", "excerpt", "lines")
            )
            if has_content:
                return "succeeded", "task_verified", True, summary[:180] or "Contenuto file letto correttamente."
        return "partially_completed", "action_executed", False, "Lettura file senza contenuto verificabile restituito."

    if tool_name == "os.ui_automation":
        if isinstance(data, dict):
            act = str(args.get("action") or "").lower()
            if act in {"list_ui_elements", "list_windows", "active_window", "get_bounds"}:
                return "succeeded", "result_observed", True, summary[:180] or "Stato UI acquisito."
            if data.get("verified") is False or data.get("foreground_verified") is False or data.get("focused") is False:
                return "partially_completed", "action_executed", False, str(data.get("warning") or "Azione UI eseguita ma stato finale non confermato.")
            if any(data.get(k) is True for k in ("verified", "foreground_verified", "focused")):
                return "succeeded", "task_verified", True, summary[:180] or "Azione UI verificata."
        return "partially_completed", "action_executed", False, "Azione UI eseguita senza evidenza di verifica."

    if tool_name == "os.input_control":
        if isinstance(data, dict):
            act = str(args.get("action") or "").lower()
            if act == "type_text":
                txt_len = len(str(args.get("text") or ""))
                events_sent = int(data.get("events_sent") or 0)
                if data.get("verified") is True or (txt_len > 0 and events_sent >= txt_len * 2):
                    return "succeeded", "task_verified", True, f"Digitazione inviata ({events_sent} eventi tastiera)."
                return "partially_completed", "action_executed", False, f"Digitazione non verificata (events_sent={events_sent}, attesi>={txt_len * 2})."
            if data.get("verified") is True:
                return "succeeded", "task_verified", True, summary[:180] or "Input verificato."
            if data.get("verified") is False:
                return "partially_completed", "action_executed", False, str(data.get("warning") or "Input inviato senza verifica.")
        return "partially_completed", "action_executed", False, "Input inviato senza conferma osservata."

    if tool_name == "os.app_action":
        app = str(args.get("app") or "").lower()
        act = str(args.get("action") or "").lower()
        if isinstance(data, dict):
            if data.get("draft_only") is True or (app == "discord" and act == "draft_message"):
                return "partially_completed", "action_executed", False, "Bozza preparata (invio non eseguito automaticamente)."
            if app == "office" and act == "open_document":
                doc_path = data.get("path") or args.get("path")
                if doc_path and data.get("verified", True):
                    return "succeeded", "task_verified", True, f"Documento Office aperto: {doc_path}."
                return "partially_completed", "action_executed", False, "Apertura documento Office senza conferma del percorso."
            if app == "spotify" and act in {"search", "play", "pause", "resume", "next", "prev", "now_playing"}:
                if data.get("verified"):
                    return "succeeded", "task_verified", True, f"Confermato da {data.get('source', 'spotify')}."
                return "partially_completed", "action_executed", False, str(data.get("warning") or "Spotify aperto ma stato riproduzione non confermato.")
            if app in {"chrome", "edge"} and act == "search":
                # Aprire una pagina di ricerca nel browser NON equivale ad aver letto/estratto risultati
                return "partially_completed", "action_executed", False, f"Browser avviato su {data.get('url', 'motore di ricerca')}; risultati non letti direttamente."
            if app == "explorer" and act == "open_folder":
                has_pid = bool(data.get("pid"))
                return ("succeeded", "result_observed", has_pid, f"Esplora file avviato su {data.get('path', '')}.") if has_pid else ("partially_completed", "action_executed", False, "Apertura cartella richiesta senza conferma processo.")

    if tool_name == "web.search" and isinstance(data, dict):
        items = data.get("results") or []
        if len(items) > 0 and data.get("verified", True):
            return "succeeded", "task_verified", True, f"{len(items)} risultati reali da {data.get('provider', 'web')}."
        return "failed", "result_observed", False, "Ricerca eseguita ma 0 risultati reali ottenuti."

    if tool_name.startswith("browser."):
        if isinstance(data, dict):
            if tool_name in {"browser.open", "browser.close", "browser.list_tabs", "browser.list_downloads", "browser.page_state", "browser.accessibility", "browser.extract", "browser.screenshot", "browser.scroll", "browser.new_tab", "browser.switch_tab", "browser.close_tab"}:
                if data.get("verified") is False:
                    return "partially_completed", "action_executed", False, str(data.get("error") or summary or "Stato browser non completamente verificato.")
                return "succeeded", "result_observed", True, summary[:180] or f"{tool_name} completato (dati web non fidati)."
            if tool_name == "browser.search":
                items = data.get("results") or []
                if len(items) > 0 and data.get("verified", True):
                    return "succeeded", "task_verified", True, f"{len(items)} risultati reali dal browser isolato (tainted=web)."
                return "failed", "result_observed", False, "Ricerca browser eseguita ma 0 risultati reali ottenuti."
            if tool_name == "browser.navigate":
                if data.get("verified") is True:
                    return "succeeded", "task_verified", True, f"Navigazione verificata su {data.get('url', '')} (tainted=web)."
                return "partially_completed", "action_executed", False, "Navigazione avviata ma contenuto non confermato."
            if tool_name in {"browser.click", "browser.fill", "browser.download", "browser.interact"}:
                if data.get("verified") is False:
                    return "partially_completed", "action_executed", False, "Azione browser eseguita ma esito non confermato."
                return "succeeded", "result_observed", True, summary[:180] or f"{tool_name} eseguito."

    if tool_name == "os.screen_read":
        if isinstance(data, dict):
            ocr_ok = bool(data.get("ocr_available"))
            vis_ok = bool(data.get("vision_available"))
            req_ocr = bool(args.get("include_ocr"))
            req_vis = bool(str(args.get("describe_query") or "").strip())
            win_info = data.get("active_window") if isinstance(data.get("active_window"), dict) else {}
            has_window = bool(str(win_info.get("title") or "").strip())
            if (req_ocr or req_vis) and not ocr_ok and not vis_ok:
                reason = str(data.get("vision_reason") or data.get("ocr_reason") or "OCR e Vision non disponibili.")
                return "unavailable", "result_observed", False, reason[:180]
            if req_ocr and req_vis and (ocr_ok ^ vis_ok):
                ok_part = "OCR" if ocr_ok else "Vision"
                miss_part = "Vision" if ocr_ok else "OCR"
                return "partially_completed", "result_observed", False, f"Acquisito {ok_part}; {miss_part} non disponibile."
            if ocr_ok or vis_ok:
                parts = []
                if ocr_ok:
                    parts.append(f"OCR ({data.get('ocr_engine', 'locale')})")
                if vis_ok:
                    parts.append(f"Vision ({data.get('vision_model', 'locale')})")
                return "succeeded", "task_verified", True, " · ".join(parts)
            if has_window and not req_ocr and not req_vis:
                return "succeeded", "result_observed", True, f"Finestra attiva rilevata: {win_info.get('title')}."
            return "unavailable", "result_observed", False, "Nessun dato reale di finestra, OCR o Vision acquisito."
        return "unavailable", "result_observed", False, "Output os.screen_read privo di dati verificabili."

    if tool_name == "os.media_control" and isinstance(data, dict):
        if args.get("action") == "set_volume" and data.get("ok"):
            return "succeeded", "result_observed", True, f"Volume impostato al {data.get('level')}% ({data.get('method', 'os')})."
        if data.get("verified") is True or "muted" in data:
            return "succeeded", "result_observed", True, summary[:180] or "Stato audio confermato."
        return "partially_completed", "action_executed", False, "Tasto media inviato senza lettura di conferma dello stato di riproduzione."

    return "succeeded", "result_observed", True, summary[:180]


_COMPLETION_CLAIM_RE = re.compile(
    r"\b(?:ho\s+(?:aperto|creato|chiuso|avviato|scritto|salvato|eliminato|cancellato|scaricato|"
    r"clicca?to|digitato|impostato|modificato|spostato|rinominato|copiato|riprodotto|messo\s+in\s+pausa|"
    r"cercato|ricercato|controllato|verificato|inviato|mandato|navigato|trovato|letto|fatto|eseguito|completato)|"
    r"(?:sto|vado\s+a)\s+(?:aprendo|cercando|controllando|eseguendo|cliccando|scaricando|leggendo)|"
    r"(?:operazione|azione|task|richiesta|ricerca)\s+(?:completat[ao]|eseguit[ao]|riuscit[ao]|avviat[ao])|"
    r"è\s+stato\s+(?:aperto|creato|chiuso|avviato|scritto|salvato|eliminato|eseguito|completato|cercato|trovato)|"
    r"i\s+(?:opened|created|closed|started|wrote|saved|deleted|downloaded|clicked|typed|set|searched|checked|completed|executed))\b",
    re.IGNORECASE,
)

_HONEST_DISCLAIMER_RE = re.compile(
    r"\b(?:non\s+(?:sono\s+riuscito|riesco|è\s+stato\s+possibile|posso|è\s+stata?\s+eseguit|è\s+stata?\s+completat|è\s+confermat|verificat)|"
    r"in\s+attesa\s+di\s+(?:approvazione|conferma)|"
    r"approvazione\s+gui|"
    r"kill\s+switch|"
    r"non\s+disponibile|"
    r"parzialmente|"
    r"bozza\s+preparata)\b",
    re.IGNORECASE,
)


def build_honest_guard_note(reply: str, action_ctx: Any, *, user_message: str = "") -> str:
    """Rileva dichiarazioni di completamento non supportate dagli esiti reali del backend."""
    text = (reply or "").strip()
    if not text or not _COMPLETION_CLAIM_RE.search(text):
        return ""
    if _HONEST_DISCLAIMER_RE.search(text):
        return ""

    outcomes = list(getattr(action_ctx, "outcomes", None) or []) if action_ctx is not None else []
    blocks = list(getattr(action_ctx, "blocks", None) or []) if action_ctx is not None else []
    has_kill_switch_block = any("kill switch" in str(b).lower() for b in blocks)

    if has_kill_switch_block:
        return (
            "\n\n[Nota di verifica] Il Kill Switch globale era attivo: "
            "nessuna azione reale sul computer o sul web è stata eseguita."
        )

    problematic = [
        o for o in outcomes
        if str(getattr(o, "status", "")).lower() not in {"succeeded", "completed"}
        or not bool(getattr(o, "verified", False))
    ]
    if problematic:
        parts = []
        for o in problematic[:4]:
            tool = getattr(o, "tool", "azione")
            st = str(getattr(o, "status", "unknown"))
            ev = str(getattr(o, "evidence", "") or getattr(o, "error", "") or "").strip()
            detail = f" ({ev[:140]})" if ev else ""
            parts.append(f"`{tool}`: {st}{detail}")
        return (
            "\n\n[Nota di verifica] Alcune azioni non risultano completate o verificate dal backend: "
            + "; ".join(parts)
            + ". Considera effettivamente eseguite solo le operazioni confermate."
        )

    # Nessun tool eseguito ma il modello sostiene di aver compiuto un'azione sul computer
    if not outcomes and action_ctx is not None and looks_like_computer_request(user_message):
        return (
            "\n\n[Nota di verifica] Nessuna azione reale sul computer è stata invocata o confermata dal backend "
            "per questa richiesta: la frase precedente è solo una risposta testuale del modello."
        )
    return ""


def apply_honest_execution_guard(reply: str, action_ctx: Any, *, user_message: str = "") -> str:
    """Appende una correzione onesta se la risposta del modello dichiara un successo non verificato."""
    note = build_honest_guard_note(reply, action_ctx, user_message=user_message)
    if not note:
        return reply
    return (reply or "").rstrip() + note



@dataclass(slots=True)
class PlannedAction:
    """Singola azione concreta validata contro il registro tool reale."""

    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    source: str = "deterministic"
    idempotent: bool = True
    depends_on: list[str] = field(default_factory=list)
    expected_context: str = ""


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
    """Heuristica rapida di compatibilità per cue espliciti sul PC."""
    if not text or len(text.strip()) < 4:
        return False
    return bool(_COMPUTER_ACTION_CUE_RE.search(text))


def should_consult_planner(text: str, history: Sequence[Any] | None = None) -> bool:
    """Determina se consultare il motore di ragionamento semantico (senza dipendere da sole keyword).

    Esclude soltanto saluti banali/conferme monosillabiche prive di intento operativo così da non
    rallentare scambi triviali, lasciando passare espressioni colloquiali, indirette, nuove o
    riferimenti contestuali al turno precedente.
    """
    cleaned = (text or "").strip()
    if len(cleaned) < 3:
        return False
    if _TRIVIAL_CHAT_RE.match(cleaned):
        return False
    if looks_like_computer_request(cleaned):
        return True
    # Domande enciclopediche/creative pure senza contesto operativo recente restano al modello conversazionale,
    # mentre verbi d'azione, imperativi, richieste indirette ("ho bisogno di...", "vorrei...", "mi serve...")
    # o riferimenti pronominali ("aprilo", "chiudilo", "fallo") passano sempre al ragionamento semantico.
    has_prior_context = bool(history)
    if has_prior_context and len(cleaned) <= 120:
        return True
    low = cleaned.lower()
    low_no_greet = re.sub(
        r"^(?:(?:ciao|salve|buongiorno|buonasera|hey|ehi|hi|hello|jarvis)[,!\s]+)+",
        "",
        low,
    ).strip()
    pure_theory_prefix = (
        "spiegami ",
        "cosa significa ",
        "cos'è ",
        "cos'e ",
        "chi era ",
        "chi è ",
        "chi e ",
        "definisci ",
        "scrivi una poesia",
        "scrivi un racconto",
        "scrivi una storia",
        "raccontami una storia",
        "raccontami un racconto",
        "raccontami una barzelletta",
        "dimmi una barzelletta",
        "traduci ",
        "riassumi questa frase",
        "tell me a story",
        "tell me a joke",
    )
    if (low.startswith(pure_theory_prefix) or low_no_greet.startswith(pure_theory_prefix)) and not any(
        tok in low for tok in ("pc", "schermo", "file", "cartella", "app", "finestra", "sistema", "disco", "memoria")
    ):
        return False
    return True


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


def build_tool_catalog(
    registry: Any,
    *,
    goal_text: str = "",
    max_tools: int | None = None,
    preferred_domains: list[str] | tuple[str, ...] | None = None,
    extra_names: list[str] | tuple[str, ...] | set[str] | None = None,
) -> list[dict[str, Any]]:
    """Produce un catalogo compatto dei tool reali usando selezione per dominio (mai taglio alfabetico)."""
    if registry is None:
        return []
    if hasattr(registry, "select_tools_for_goal"):
        raw_items = registry.select_tools_for_goal(
            goal_text,
            max_tools=max_tools,
            include_unavailable=True,
            preferred_domains=preferred_domains,
            extra_names=extra_names,
        )
    elif hasattr(registry, "list_catalog"):
        listed = registry.list_catalog()
        raw_items = listed if max_tools is None else listed[:max_tools]
    else:
        return []
    compact: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip().lower()
        if not name:
            continue
        avail = item.get("availability") if isinstance(item.get("availability"), dict) else {}
        schema = item.get("parameters_schema") if isinstance(item.get("parameters_schema"), dict) else {}
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        entry: dict[str, Any] = {
            "name": name,
            "domain": str(item.get("domain") or "general"),
            "description": str(item.get("description") or "")[:160],
            "available": bool(avail.get("available", True)),
            "risk": str(item.get("risk_level") or ("high" if name in HIGH_RISK_HINT_TOOLS else "medium")),
            "requires_gui_approval": name in HIGH_RISK_HINT_TOOLS or str(item.get("risk_level") or "") == "high",
            "params": list(props.keys())[:12],
        }
        req = schema.get("required")
        if isinstance(req, list) and req:
            entry["required"] = [str(r) for r in req[:8]]
        compact.append(entry)
    return compact


class UniversalComputerPlanner:
    """Motore locale di ragionamento semantico, pianificazione e adattamento su tool reali."""

    def __init__(self, *, max_actions: int = 4) -> None:
        self._max_actions = max(1, min(6, max_actions))

    def _validate_actions(
        self,
        raw_reply: str,
        *,
        registry: Any,
        valid_names: set[str],
        limit: int,
        source: str,
        exclude_keys: set[tuple[str, str]] | None = None,
    ) -> list[PlannedAction]:
        items = extract_json_array(raw_reply)
        planned: list[PlannedAction] = []
        seen: set[tuple[str, str]] = set(exclude_keys or ())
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
            reason = str(entry.get("reason") or f"Azione pianificata per '{tool_name}'.").strip()[:220]
            planned.append(
                PlannedAction(
                    tool=tool_name,
                    args=dict(args),
                    reason=reason,
                    source=source,
                )
            )
        return planned

    async def plan_goal(
        self,
        text: str,
        *,
        registry: Any | None,
        provider: Any | None,
        context: ReasoningContext | None = None,
        max_actions: int | None = None,
        force: bool = False,
        model_name: str | None = None,
    ) -> list[PlannedAction]:
        """Interpreta semanticamente l'obiettivo considerando contesto, memoria e stato reale."""
        if registry is None or provider is None or not hasattr(provider, "generate"):
            return []
        history = context.history if context is not None else []
        if not force and not should_consult_planner(text, history):
            return []

        # Catalogo completo (o ordinato per rilevanza semantica): nessun tool viene tagliato alfabeticamente.
        catalog = build_tool_catalog(registry, goal_text=text, max_tools=None)
        if not catalog:
            return []

        valid_names = {entry["name"] for entry in catalog}
        limit = max(1, min(6, max_actions or self._max_actions))

        prompt_parts: list[str] = [f"Obiettivo / richiesta attuale dell'utente:\n{text.strip()[:700]}"]
        if context is not None:
            if context.history:
                recent = [
                    f"{m.get('role', 'user')}: {str(m.get('content', ''))[:260]}"
                    for m in context.history[-6:]
                    if str(m.get("content", "")).strip()
                ]
                if recent:
                    prompt_parts.append("Contesto conversazionale recente:\n" + "\n".join(recent))
            if context.memory_summary.strip():
                prompt_parts.append(f"Preferenze/ricordi rilevanti:\n{context.memory_summary.strip()[:500]}")
            if context.experience_hints.strip():
                prompt_parts.append(context.experience_hints.strip()[:900])
            if context.avoided_strategies:
                prompt_parts.append(
                    "Strategie da evitare se esiste un'alternativa sicura (fallimenti ripetuti osservati):\n"
                    + json.dumps(context.avoided_strategies[:5], ensure_ascii=False)[:500]
                )
            if context.allowed_roots:
                prompt_parts.append(
                    "Cartelle autorizzate in PathGuard:\n" + ", ".join(context.allowed_roots[:8])
                )
            if context.system_hints:
                prompt_parts.append(
                    "Contesto di sistema attuale:\n" + json.dumps(context.system_hints, ensure_ascii=False)[:600]
                )
        prompt_parts.append(f"Catalogo tool reali ({len(catalog)} disponibili per dominio):\n{json.dumps(catalog, ensure_ascii=False)}")

        req = _build_generation_request(_DISCOVERY_SYSTEM_PROMPT, "\n\n".join(prompt_parts), model=model_name)
        try:
            gen_result = await provider.generate(req)
        except Exception:
            return []

        raw_reply = str(getattr(gen_result, "text", "") or "")
        return self._validate_actions(
            raw_reply,
            registry=registry,
            valid_names=valid_names,
            limit=limit,
            source="semantic_reasoning",
        )

    async def discover_actions(
        self,
        text: str,
        *,
        registry: Any | None,
        provider: Any | None,
        max_actions: int | None = None,
    ) -> list[PlannedAction]:
        """Wrapper compatibile con la firma precedente."""
        return await self.plan_goal(
            text,
            registry=registry,
            provider=provider,
            max_actions=max_actions,
            force=looks_like_computer_request(text),
        )

    async def replan_after_failure(
        self,
        goal_text: str,
        *,
        failed_action: PlannedAction,
        error_summary: str,
        tool_data: Any = None,
        registry: Any | None,
        provider: Any | None,
        tried_keys: set[tuple[str, str]] | None = None,
        experience_hints: str = "",
        model_name: str | None = None,
    ) -> list[PlannedAction]:
        """Ragionamento adattivo: analizza un fallimento reale e propone al massimo 1 strategia alternativa."""
        if registry is None or provider is None or not hasattr(provider, "generate"):
            return []
        catalog = build_tool_catalog(registry, goal_text=f"{goal_text} {failed_action.tool}", max_tools=None)
        if not catalog:
            return []
        valid_names = {entry["name"] for entry in catalog}
        failed_key = (
            failed_action.tool.strip().lower(),
            json.dumps(failed_action.args, sort_keys=True, ensure_ascii=False),
        )
        excluded = set(tried_keys or ())
        excluded.add(failed_key)

        payload_hint = ""
        if isinstance(tool_data, dict) and tool_data:
            safe_preview = json.dumps(tool_data, ensure_ascii=False)[:900]
            payload_hint = f"\nDati/suggerimenti restituiti dal tool:\n{safe_preview}"
        exp_block = f"\n\n{experience_hints.strip()[:700]}" if experience_hints.strip() else ""

        user_prompt = (
            f"Obiettivo utente:\n{goal_text.strip()[:500]}\n\n"
            f"Tentativo fallito:\n{json.dumps({'tool': failed_action.tool, 'args': failed_action.args, 'error': error_summary[:300]}, ensure_ascii=False)}"
            f"{payload_hint}{exp_block}\n\n"
            f"Catalogo tool reali ({len(catalog)} disponibili per dominio):\n{json.dumps(catalog, ensure_ascii=False)}"
        )
        req = _build_generation_request(_RECOVERY_SYSTEM_PROMPT, user_prompt, model=model_name)
        try:
            gen_result = await provider.generate(req)
        except Exception:
            return []
        raw_reply = str(getattr(gen_result, "text", "") or "")
        return self._validate_actions(
            raw_reply,
            registry=registry,
            valid_names=valid_names,
            limit=1,
            source="adaptive_recovery",
            exclude_keys=excluded,
        )


DISCOVER_TOOLS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "tools.discover",
        "description": (
            "Scopre ulteriori strumenti reali registrati in JARVIS quando lo strumento necessario "
            "non compare ancora nello schema corrente. Sola lettura, non concede permessi."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Cosa cerchi (es. 'powershell', 'clipboard', 'duplicati', 'finestre')."},
                "domain": {"type": "string", "description": "Dominio opzionale (es. computer_perception, ui_automation, file_system, browser, memory)."},
            },
            "required": ["query"],
        },
    },
}


def build_ollama_tool_schemas(
    registry: Any | None,
    *,
    goal_text: str = "",
    max_tools: int | None = 36,
    preferred_domains: list[str] | tuple[str, ...] | None = None,
    extra_names: list[str] | tuple[str, ...] | set[str] | None = None,
    include_discover_tool: bool = False,
) -> list[dict[str, Any]]:
    """Converte i tool reali selezionati per dominio in schemi nativi Ollama ``tools``."""
    if registry is None:
        return []
    if hasattr(registry, "select_tools_for_goal"):
        raw_items = registry.select_tools_for_goal(
            goal_text,
            max_tools=max_tools,
            include_unavailable=False,
            preferred_domains=preferred_domains,
            extra_names=extra_names,
        )
    elif hasattr(registry, "list_catalog"):
        listed = registry.list_catalog()
        raw_items = listed if max_tools is None else listed[:max_tools]
    else:
        return []

    schemas: list[dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        avail = item.get("availability") if isinstance(item.get("availability"), dict) else {}
        if avail and not bool(avail.get("available", True)):
            continue
        params = item.get("parameters_schema")
        if not isinstance(params, dict) or params.get("type") != "object":
            params = {"type": "object", "properties": {}}
        else:
            props = params.get("properties")
            clean_params: dict[str, Any] = {
                "type": "object",
                "properties": dict(props) if isinstance(props, dict) else {},
            }
            req = params.get("required")
            if isinstance(req, list):
                valid_req = [r for r in req if isinstance(r, str) and r in clean_params["properties"]]
                if valid_req:
                    clean_params["required"] = valid_req
            params = clean_params
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": str(item.get("description") or item.get("title") or name)[:320],
                    "parameters": params,
                },
            }
        )
    if include_discover_tool:
        schemas.append(DISCOVER_TOOLS_SCHEMA)
    return schemas


async def run_native_or_json_tool_step(
    *,
    goal_text: str,
    registry: Any | None,
    provider: Any | None,
    tool_results_history: list[dict[str, Any]] | None = None,
    model_name: str | None = None,
    max_actions: int = 4,
    context: ReasoningContext | None = None,
) -> tuple[list[PlannedAction], str]:
    """Propone le prossime azioni usando tool calling nativo Ollama con fallback JSON validato.

    Non auto-autorizza MAI permessi: restituisce solo ``PlannedAction`` validate
    contro il registro reale, pronte per passare da ``ToolExecutionEngine`` -> ``PermissionManager``.
    """
    if registry is None or provider is None or not hasattr(provider, "generate"):
        return [], "unavailable"

    schemas = build_ollama_tool_schemas(registry, goal_text=goal_text, max_tools=36)
    if not schemas:
        return [], "empty_registry"
    valid_names = {s["function"]["name"] for s in schemas}

    # Verifica capacità reali del modello se supportato dal provider.
    use_native_tools = False
    show_fn = getattr(provider, "show_model", None)
    if callable(show_fn):
        try:
            caps = await show_fn(model_name or getattr(provider, "default_model", ""))
            use_native_tools = bool(getattr(caps, "supports_tools", False))
        except Exception:
            use_native_tools = False

    history_block = ""
    if tool_results_history:
        history_block = "\n\nEsiti tool già eseguiti:\n" + json.dumps(tool_results_history[-6:], ensure_ascii=False)[:2200]

    # 1) Percorso primario: native Ollama `tools` / `tool_calls`.
    if use_native_tools:
        try:
            from app.providers.base import GenerationRequest, ProviderMessage

            req = GenerationRequest(
                model=model_name,
                temperature=0.0,
                tools=schemas,
                messages=[
                    ProviderMessage(
                        role="system",
                        content=(
                            "Sei il planner operativo di JARVIS. Chiama SOLO i tool necessari dal catalogo fornito "
                            "per soddisfare la richiesta reale dell'utente. Non inventare tool o permessi."
                        ),
                    ),
                    ProviderMessage(role="user", content=f"Richiesta: {goal_text.strip()[:700]}{history_block}"),
                ],
            )
            gen = await provider.generate(req)
            raw_calls = tuple(getattr(gen, "tool_calls", ()) or ())
            if raw_calls:
                planned: list[PlannedAction] = []
                for tc in raw_calls[:max_actions]:
                    tname = str(getattr(tc, "name", "") or "").strip().lower()
                    targs = dict(getattr(tc, "arguments", {}) or {})
                    if tname not in valid_names:
                        continue
                    adapter = registry.get(tname)
                    if adapter is None:
                        continue
                    try:
                        adapter.validate_args(targs)
                    except Exception:
                        continue
                    planned.append(
                        PlannedAction(
                            tool=tname,
                            args=targs,
                            reason=f"Tool call nativo ({tname})",
                            source="native_tool_call",
                        )
                    )
                if planned:
                    return planned, "native_tool_calls"
        except Exception:
            pass

    # 2) Fallback controllato e validato: JSON strutturato (format="json").
    planner = UniversalComputerPlanner(max_actions=max_actions)
    fallback_actions = await planner.plan_goal(
        goal_text + history_block,
        registry=registry,
        provider=provider,
        context=context,
        max_actions=max_actions,
        force=True,
        model_name=model_name,
    )
    return fallback_actions, "json_fallback" if fallback_actions else "no_action"


def _build_generation_request(
    system_prompt: str,
    user_prompt: str,
    *,
    response_format: str | None = "json",
    model: str | None = None,
) -> Any:
    """Costruisce una GenerationRequest compatibile con ModelProvider senza hard-fail nei test isolati."""
    try:
        from app.providers.base import GenerationRequest, ProviderMessage

        return GenerationRequest(
            messages=[
                ProviderMessage(role="system", content=system_prompt),
                ProviderMessage(role="user", content=user_prompt),
            ],
            model=model,
            temperature=0.0,
            response_format=response_format,
        )
    except Exception:
        from types import SimpleNamespace

        return SimpleNamespace(
            messages=[
                SimpleNamespace(role="system", content=system_prompt),
                SimpleNamespace(role="user", content=user_prompt),
            ],
            model=model,
            conversation_id=None,
            temperature=0.0,
            num_ctx=None,
            tools=None,
            response_format=response_format,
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
