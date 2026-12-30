"""Database locale delle esperienze operative e apprendimento continuo (JARVIS v0.5.2).

Progettato come estensione additiva di ``jarvis_memory.db`` (zero DB paralleli,
zero modifiche distruttive alle migrazioni esistenti ``MEMORY_SCHEMA_VERSION``).

Garanzie di sicurezza e qualità epistemica:
- Nessuna auto-modifica autonoma di codice, permessi, regole di sicurezza o componenti critici.
- Redazione sistematica di credenziali, token, API key, IBAN, chiavi private e dati ``restricted``.
- Calibrazione bayesiana dell'affidabilità delle strategie: un singolo errore non diventa
  mai una regola universale.
- Classificazione prudente delle correzioni utente (permanente, preferenza, situazionale,
  occasionale, non verificata) con rilevamento di ambiguità (``needs_clarification``).
- Ricerca per analogia (FTS5 + tokenizzazione italiana / Jaccard) che separa esperienze
  analoghe da situazioni non correlate.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import unicodedata

from app.memory.schema import (
    configure_sqlite_connection,
    detect_fts5_support,
    utc_now_iso,
)

_IT_STOPWORDS = frozenset(
    {
        "il", "lo", "la", "i", "gli", "le", "un", "uno", "una", "di", "del", "dello",
        "della", "dei", "degli", "delle", "a", "al", "allo", "alla", "ai", "agli",
        "alle", "da", "dal", "dallo", "dalla", "in", "nel", "nello", "nella", "nei",
        "con", "su", "sul", "sullo", "sulla", "per", "tra", "fra", "e", "ed", "o",
        "che", "chi", "cui", "non", "si", "mi", "ti", "ci", "vi", "se", "ma", "come",
        "quando", "dove", "sono", "sei", "era", "ha", "ho", "hai", "the", "and", "for",
    }
)


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def tokenize_for_semantics(text: str) -> list[str]:
    cleaned = strip_accents((text or "").lower())
    return [
        tok
        for tok in re.findall(r"[a-z0-9_]{2,}", cleaned)
        if tok not in _IT_STOPWORDS
    ]


def normalize_key(prefix: str, value: str) -> str:
    tokens = tokenize_for_semantics(value)[:6]
    body = "_".join(tokens) if tokens else re.sub(r"[^a-z0-9]+", "_", strip_accents((value or "").lower())).strip("_")[:48]
    return f"{prefix}:{body}" if body else prefix


_RESTRICTED_SENSITIVITY_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:password|passwd|pwd|passphrase|pin)\s*(?:è|e|:|=)\s*\S+", re.I),
    re.compile(r"\b(?:api[_ -]?key|secret[_ -]?key|access[_ -]?token|bearer)\s*(?:è|e|:|=)\s*\S+", re.I),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bIT\d{2}[A-Z]\d{10}[A-Z0-9]{12}\b", re.I),
    re.compile(r"\b(?:\d[ -]*?){13,16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
_SENSITIVE_ONLY_RE: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b", re.I),
    re.compile(r"\b(?:telefono|cellulare|numero di telefono)\s*(?:è|e|:)\s*[\d+\s-]{7,}", re.I),
    re.compile(r"\b(?:stipendio|reddito|mutuo|conto corrente|patrimonio)\b", re.I),
    re.compile(r"\b(?:diagnosi|malattia|farmaco|terapia|allergi[ae])\b", re.I),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)


def detect_sensitivity(text: str) -> str:
    try:
        from app.memory.extractor import detect_sensitivity as _ext_detect

        return _ext_detect(text)
    except Exception:
        for pat in _RESTRICTED_SENSITIVITY_RE:
            if pat.search(text or ""):
                return "restricted"
        for pat in _SENSITIVE_ONLY_RE:
            if pat.search(text or ""):
                return "sensitive"
        return "normal"

ExperienceKind = Literal[
    "error",
    "success",
    "correction",
    "preference_rule",
    "workaround",
    "proposal",
]
ALL_EXPERIENCE_KINDS: tuple[ExperienceKind, ...] = (
    "error",
    "success",
    "correction",
    "preference_rule",
    "workaround",
    "proposal",
)

ExperienceScopeType = Literal[
    "permanent",
    "preference",
    "situational",
    "occasional",
    "unverified",
]
ALL_SCOPE_TYPES: tuple[ExperienceScopeType, ...] = (
    "permanent",
    "preference",
    "situational",
    "occasional",
    "unverified",
)

ExperienceEpistemicStatus = Literal[
    "verified_experience",
    "user_correction",
    "hypothesis",
    "temporary",
]

ExperienceStatus = Literal["active", "superseded", "archived", "deleted"]

_SENSITIVE_REDACT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"Bearer\s+[A-Za-z0-9\-._~+/=]{8,}", re.I), "Bearer [REDACTED]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"), "[REDACTED_KEY]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"\bIT\d{2}[A-Z]\d{10}[A-Z0-9]{12}\b", re.I), "[REDACTED_IBAN]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (
        re.compile(
            r"(?i)\b(authorization|session_token|access_token|jarvis_session_token|api[_ -]?key|secret[_ -]?key|password|passwd|pwd|passphrase|pin|secret)\b"
            r"(\s*(?:[:=]|è|e)\s*['\"]?)([^\s'\",;}]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    (re.compile(r"\b(?:\d[ -]*?){13,16}\b"), "[REDACTED_CARD]"),
)

_FORBIDDEN_AUTO_APPLY_CATEGORIES = frozenset(
    {
        "source_code",
        "permissions",
        "security_rules",
        "kill_switch",
        "path_guard",
        "auth",
        "updater",
    }
)


def redact_learning_text(text: str | None) -> str:
    """Rimuove segreti, token e dati bancari/chiavi prima della persistenza."""
    if not text:
        return ""
    cleaned = str(text)
    for pat, repl in _SENSITIVE_REDACT_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned.strip()


def _sanitize_for_fts(query: str) -> list[str]:
    raw_tokens = tokenize_for_semantics(query)
    out: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if tok.startswith("__"):
            continue
        clean = re.sub(r"[^a-zA-Z0-9À-ÖØ-öø-ÿ_]", "", tok)
        if len(clean) >= 2 and clean not in seen:
            seen.add(clean)
            out.append(clean)
        if len(out) >= 12:
            break
    return out


def _token_set(text: str) -> set[str]:
    return {
        strip_accents(t.lower())
        for t in tokenize_for_semantics(text or "")
        if not t.startswith("__") and len(t) >= 2
    }


def _jaccard(a: str, b: str) -> float:
    ta = _token_set(a)
    tb = _token_set(b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    if inter == 0:
        return 0.0
    return inter / len(ta | tb)


def _overlap_ratio(query: str, doc: str) -> float:
    tq = _token_set(query)
    td = _token_set(doc)
    if not tq or not td:
        return 0.0
    return len(tq & td) / len(tq)


def compute_strategy_reliability(success_count: int, failure_count: int) -> float:
    """Stima bayesiana regolare dell'affidabilità (prior debole uniforme: Beta(2, 2)).

    Un solo errore (0 successi, 1 fallimento) produce 0.40, NON 0.00: impedisce
    che un errore occasionale diventi immediatamente una regola universale.
    Con 0 successi e 3 fallimenti scende a ~0.29; con 4 successi e 0 fallimenti
    sale a ~0.75.
    """
    s = max(0, int(success_count))
    f = max(0, int(failure_count))
    return round((s + 2.0) / (s + f + 4.0), 4)


def compute_experience_confidence(
    *,
    kind: ExperienceKind,
    scope_type: ExperienceScopeType,
    success_count: int,
    failure_count: int,
    evidence_count: int,
) -> float:
    """Calibra la confidenza in base a evidenze osservate e tipo di ambito."""
    ev = max(1, int(evidence_count))
    if kind == "correction" or scope_type == "permanent":
        # Le correzioni esplicite dell'utente partono da una confidenza solida ma
        # crescono ulteriormente con conferme ripetute.
        base = 0.72 if scope_type == "permanent" else 0.65
        bonus = min(0.23, math.log1p(ev - 1) * 0.12)
        return round(min(0.95, base + bonus), 4)
    if scope_type == "preference":
        return round(min(0.94, 0.70 + min(0.24, (ev - 1) * 0.08)), 4)
    if scope_type == "unverified":
        return round(min(0.45, 0.30 + (ev - 1) * 0.05), 4)
    if scope_type == "occasional":
        return round(min(0.50, 0.32 + (ev - 1) * 0.05), 4)
    # Per esperienze operative (error / success / workaround):
    # 1 solo evento resta prudente (~0.45–0.52); 3+ eventi coerenti rafforzano la stima.
    total = max(1, success_count + failure_count)
    dominant = max(success_count, failure_count)
    consistency = dominant / total
    evidence_weight = 1.0 - math.exp(-ev / 2.6)
    conf = 0.34 + 0.56 * evidence_weight * consistency
    return round(max(0.20, min(0.95, conf)), 4)


# --- Classificatore di correzioni e feedback utente in italiano ---

_CORRECTION_CUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bnon\s+funziona\s+cos[ìi]\b", re.I),
    re.compile(r"\bhai\s+sbagliato\b", re.I),
    re.compile(r"\bsi\s+apre\s+in\s+un\s+altro\s+modo\b", re.I),
    re.compile(r"\bnon\s+devi\s+(?:ripetere|fare|usare|aprire|toccare|cancellare)\b", re.I),
    re.compile(r"\bpreferisco\s+che\s+tu\b", re.I),
    re.compile(r"\bda\s+(?:oggi|ora|adesso)\s+in\s+poi\b", re.I),
    re.compile(r"\bla\s+soluzione\s+corretta\s+[èe]\b", re.I),
    re.compile(r"\bin\s+realt[àa]\s+(?:si\s+fa|funziona|devi|va\s+fatto)\b", re.I),
    re.compile(r"\b(?:evita|smetti)\s+di\s+(?:ripetere|usare|fare|aprire)\b", re.I),
    re.compile(r"\b(?:ricordati|impara)\s+(?:che|di)\b", re.I),
    re.compile(r"\b(?:no,?\s*)?sbagliat[oa]\b", re.I),
    re.compile(r"\bquella\s+procedura\s+(?:non\s+funziona|[èe]\s+errata)\b", re.I),
    re.compile(r"\bper\s+questa\s+volta\b", re.I),
    re.compile(r"\b(?:non\s+[èe]\s+cos[ìi]|cos[ìi]\s+non\s+va)\b", re.I),
    re.compile(
        r"\b(?:quando\s+(?:usi|apri|sei|siamo|lavori)|in\s+quest[ao]\s+(?:caso|cartella|progetto))\b.{1,80}\b(?:devi|usa|apri|passa|imposta|evita)\b",
        re.I,
    ),
)

_PERMANENT_MARKERS = re.compile(
    r"\b(?:sempre|mai|ogni\s+volta|da\s+(?:oggi|ora|adesso)\s+in\s+poi|la\s+soluzione\s+corretta|"
    r"si\s+apre\s+in\s+un\s+altro\s+modo|non\s+devi\s+ripetere|regola\s+generale)\b",
    re.I,
)
_PREFERENCE_MARKERS = re.compile(
    r"\b(?:preferisco\s+che\s+tu|mi\s+piace\s+che|vorrei\s+che\s+tu\s+facessi|di\s+solito\s+preferisco)\b",
    re.I,
)
_SITUATIONAL_MARKERS = re.compile(
    r"\b(?:quando\s+(?:sei|siamo|apri|usi|lavoro|manca|c'[èe])|in\s+questo\s+caso|"
    r"con\s+(?:windows|chrome|edge|spotify|discord|explorer|excel|word|office|outlook)|"
    r"su\s+questo\s+pc|su\s+questo\s+progetto|in\s+questa\s+cartella|se\s+non\s+funziona)\b",
    re.I,
)
_OCCASIONAL_MARKERS = re.compile(
    r"\b(?:per\s+questa\s+volta|solo\s+oggi|stavolta|solo\s+ora|temporaneamente|adesso\s+solo|"
    r"era\s+un\s+caso|capita\s+ogni\s+tanto|momentaneamente)\b",
    re.I,
)
_UNVERIFIED_MARKERS = re.compile(
    r"\b(?:forse|credo\s+che|mi\s+sembra|probabilmente|penso\s+che|non\s+sono\s+sicur[oa]|"
    r"dovrebbe\s+funzionare|prova\s+a\s+vedere)\b",
    re.I,
)
_AMBIGUOUS_ONLY_RE = re.compile(
    r"^\s*(?:no,?\s*)?(?:hai\s+sbagliato|non\s+funziona(?:\s+cos[ìi])?|sbagliat[oa]|cos[ìi]\s+non\s+va|"
    r"non\s+[èe]\s+cos[ìi]|rifallo|no)\s*[.!?]?\s*$",
    re.I,
)


@dataclass(slots=True)
class CorrectionClassification:
    is_correction: bool
    scope_type: ExperienceScopeType
    epistemic_status: ExperienceEpistemicStatus
    kind: ExperienceKind
    needs_clarification: bool
    clarification_question: str = ""
    confidence: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_user_correction(text: str) -> CorrectionClassification:
    """Classifica un messaggio utente come correzione, preferenza o feedback.

    Distingue:
    - ``permanent``: correzione stabile / regola operativa esplicita
    - ``preference``: preferenza personale su come JARVIS deve agire
    - ``situational``: indicazione valida per un contesto/app/ambiente specifico
    - ``occasional``: eccezione temporanea valida solo questa volta
    - ``unverified``: ipotesi o tentativo suggerito non ancora confermato
    """
    cleaned = (text or "").strip()
    if len(cleaned) < 4:
        return CorrectionClassification(
            is_correction=False,
            scope_type="unverified",
            epistemic_status="hypothesis",
            kind="correction",
            needs_clarification=False,
            confidence=0.0,
            reason="Testo troppo breve.",
        )

    matched_cue = any(pat.search(cleaned) for pat in _CORRECTION_CUE_PATTERNS)
    if not matched_cue:
        return CorrectionClassification(
            is_correction=False,
            scope_type="unverified",
            epistemic_status="hypothesis",
            kind="correction",
            needs_clarification=False,
            confidence=0.0,
            reason="Nessun segnale di correzione rilevato.",
        )

    # Caso ambiguo: l'utente segnala l'errore ma non spiega cosa cambiare né se è permanente.
    if _AMBIGUOUS_ONLY_RE.match(cleaned) or len(_token_set(cleaned)) <= 2:
        return CorrectionClassification(
            is_correction=True,
            scope_type="unverified",
            epistemic_status="hypothesis",
            kind="correction",
            needs_clarification=True,
            clarification_question=(
                "Capisco che non sia andato bene. Vuoi indicarmi qual è il modo corretto "
                "e se devo ricordarlo sempre o solo per questa volta?"
            ),
            confidence=0.35,
            reason="Correzione priva di dettaglio operativo.",
        )

    if _OCCASIONAL_MARKERS.search(cleaned):
        return CorrectionClassification(
            is_correction=True,
            scope_type="occasional",
            epistemic_status="temporary",
            kind="correction",
            needs_clarification=False,
            confidence=0.45,
            reason="Indicazione esplicitamente temporanea/occasionale.",
        )

    if _UNVERIFIED_MARKERS.search(cleaned):
        return CorrectionClassification(
            is_correction=True,
            scope_type="unverified",
            epistemic_status="hypothesis",
            kind="correction",
            needs_clarification=True,
            clarification_question=(
                "Lo annoto come ipotesi da verificare: vuoi che lo proviamo ora e, se funziona, "
                "che lo memorizzi come soluzione stabile?"
            ),
            confidence=0.40,
            reason="Suggerimento espresso in forma ipotetica.",
        )

    if _PREFERENCE_MARKERS.search(cleaned):
        return CorrectionClassification(
            is_correction=True,
            scope_type="preference",
            epistemic_status="user_correction",
            kind="preference_rule",
            needs_clarification=False,
            confidence=0.80,
            reason="Preferenza personale sul comportamento operativo.",
        )

    if _SITUATIONAL_MARKERS.search(cleaned) and not re.search(r"\b(?:sempre|da\s+oggi\s+in\s+poi)\b", cleaned, re.I):
        return CorrectionClassification(
            is_correction=True,
            scope_type="situational",
            epistemic_status="user_correction",
            kind="correction",
            needs_clarification=False,
            confidence=0.72,
            reason="Correzione dipendente da contesto, app o ambiente.",
        )

    if _PERMANENT_MARKERS.search(cleaned):
        return CorrectionClassification(
            is_correction=True,
            scope_type="permanent",
            epistemic_status="user_correction",
            kind="correction",
            needs_clarification=False,
            confidence=0.82,
            reason="Correzione permanente esplicita dell'utente.",
        )

    # Se dice solo "Non funziona così" / "Si apre in un altro modo" senza specificare la soluzione:
    has_solution_hint = bool(
        re.search(
            r"\b(?:usa|apri|devi|bisogna|clicca|vai\s+su|scrivi|esegui|passa\s+da|prima\s+.*poi|invece\s+di)\b",
            cleaned,
            re.I,
        )
    )
    if not has_solution_hint:
        return CorrectionClassification(
            is_correction=True,
            scope_type="unverified",
            epistemic_status="hypothesis",
            kind="correction",
            needs_clarification=True,
            clarification_question=(
                "Ho registrato la segnalazione, ma non è chiaro quale sia la procedura alternativa "
                "o se valga sempre: come preferisci che proceda?"
            ),
            confidence=0.42,
            reason="Segnalazione di errore senza procedura sostitutiva chiara.",
        )

    return CorrectionClassification(
        is_correction=True,
        scope_type="situational",
        epistemic_status="user_correction",
        kind="correction",
        needs_clarification=False,
        confidence=0.70,
        reason="Correzione operativa con indicazione alternativa.",
    )


@dataclass(slots=True)
class ExperienceRecord:
    id: str
    kind: ExperienceKind
    situation: str
    goal: str
    actions: tuple[str, ...]
    tools_used: tuple[str, ...]
    outcome_status: str
    observed_result: str
    error_summary: str
    identified_cause: str
    solution: str
    component: str
    confidence: float
    evidence_count: int
    success_count: int
    failure_count: int
    environment_scope: str
    limitations: str
    scope_type: ExperienceScopeType
    epistemic_status: ExperienceEpistemicStatus
    sensitivity: str
    status: ExperienceStatus
    created_at: str
    updated_at: str
    score: float | None = None
    match_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["actions"] = list(self.actions)
        data["tools_used"] = list(self.tools_used)
        return data


@dataclass(slots=True)
class StrategyStats:
    tool_name: str
    context_key: str
    environment_scope: str
    success_count: int
    failure_count: int
    reliability: float
    last_error: str
    preferred_alternative: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _row_to_experience(
    row: sqlite3.Row,
    *,
    score: float | None = None,
    match_reason: str | None = None,
) -> ExperienceRecord:
    try:
        actions = tuple(str(x) for x in json.loads(row["actions_json"] or "[]"))
    except json.JSONDecodeError:
        actions = ()
    try:
        tools = tuple(str(x) for x in json.loads(row["tools_json"] or "[]"))
    except json.JSONDecodeError:
        tools = ()
    return ExperienceRecord(
        id=str(row["id"]),
        kind=row["kind"],  # type: ignore[arg-type]
        situation=str(row["situation"]),
        goal=str(row["goal"]),
        actions=actions,
        tools_used=tools,
        outcome_status=str(row["outcome_status"]),
        observed_result=str(row["observed_result"]),
        error_summary=str(row["error_summary"]),
        identified_cause=str(row["identified_cause"]),
        solution=str(row["solution"]),
        component=str(row["component"]),
        confidence=float(row["confidence"]),
        evidence_count=int(row["evidence_count"] or 1),
        success_count=int(row["success_count"] or 0),
        failure_count=int(row["failure_count"] or 0),
        environment_scope=str(row["environment_scope"]),
        limitations=str(row["limitations"]),
        scope_type=row["scope_type"],  # type: ignore[arg-type]
        epistemic_status=row["epistemic_status"],  # type: ignore[arg-type]
        sensitivity=str(row["sensitivity"]),
        status=row["status"],  # type: ignore[arg-type]
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        score=score,
        match_reason=match_reason,
    )


def _ensure_experience_schema(conn: sqlite3.Connection, *, has_fts5: bool) -> None:
    """Crea in modo idempotente le tabelle additive del database esperienze."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS experiences (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            dedup_key TEXT NOT NULL,
            situation TEXT NOT NULL,
            goal TEXT NOT NULL,
            actions_json TEXT NOT NULL DEFAULT '[]',
            tools_json TEXT NOT NULL DEFAULT '[]',
            outcome_status TEXT NOT NULL DEFAULT 'unknown',
            observed_result TEXT NOT NULL DEFAULT '',
            error_summary TEXT NOT NULL DEFAULT '',
            identified_cause TEXT NOT NULL DEFAULT '',
            solution TEXT NOT NULL DEFAULT '',
            component TEXT NOT NULL DEFAULT 'general',
            confidence REAL NOT NULL DEFAULT 0.5 CHECK (confidence >= 0.0 AND confidence <= 1.0),
            evidence_count INTEGER NOT NULL DEFAULT 1,
            success_count INTEGER NOT NULL DEFAULT 0,
            failure_count INTEGER NOT NULL DEFAULT 0,
            environment_scope TEXT NOT NULL DEFAULT 'windows_local',
            limitations TEXT NOT NULL DEFAULT '',
            scope_type TEXT NOT NULL DEFAULT 'situational',
            epistemic_status TEXT NOT NULL DEFAULT 'verified_experience',
            sensitivity TEXT NOT NULL DEFAULT 'normal',
            status TEXT NOT NULL DEFAULT 'active',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_experiences_dedup ON experiences(dedup_key, status);
        CREATE INDEX IF NOT EXISTS idx_experiences_kind_status ON experiences(kind, status);
        CREATE INDEX IF NOT EXISTS idx_experiences_component ON experiences(component, status);
        CREATE INDEX IF NOT EXISTS idx_experiences_updated ON experiences(updated_at DESC);

        CREATE TABLE IF NOT EXISTS strategy_feedback (
            tool_name TEXT NOT NULL,
            context_key TEXT NOT NULL,
            environment_scope TEXT NOT NULL,
            success_count INTEGER NOT NULL DEFAULT 0,
            failure_count INTEGER NOT NULL DEFAULT 0,
            reliability REAL NOT NULL DEFAULT 0.5,
            last_error TEXT NOT NULL DEFAULT '',
            preferred_alternative TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (tool_name, context_key, environment_scope)
        );

        CREATE TABLE IF NOT EXISTS improvement_proposals (
            id TEXT PRIMARY KEY,
            category TEXT NOT NULL,
            title TEXT NOT NULL,
            description TEXT NOT NULL,
            rationale TEXT NOT NULL DEFAULT '',
            source_experience_id TEXT,
            risk_level TEXT NOT NULL DEFAULT 'low',
            status TEXT NOT NULL DEFAULT 'proposed',
            auto_applicable INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )

    if has_fts5:
        conn.executescript(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS experiences_fts USING fts5(
                experience_id UNINDEXED,
                situation,
                goal,
                observed_result,
                error_summary,
                identified_cause,
                solution,
                component,
                tokenize='unicode61 remove_diacritics 2'
            );

            CREATE TRIGGER IF NOT EXISTS trg_experiences_ai AFTER INSERT ON experiences BEGIN
                INSERT INTO experiences_fts (
                    experience_id, situation, goal, observed_result,
                    error_summary, identified_cause, solution, component
                ) VALUES (
                    new.id, new.situation, new.goal, new.observed_result,
                    new.error_summary, new.identified_cause, new.solution, new.component
                );
            END;

            CREATE TRIGGER IF NOT EXISTS trg_experiences_ad AFTER DELETE ON experiences BEGIN
                DELETE FROM experiences_fts WHERE experience_id = old.id;
            END;

            CREATE TRIGGER IF NOT EXISTS trg_experiences_au AFTER UPDATE ON experiences BEGIN
                DELETE FROM experiences_fts WHERE experience_id = old.id;
                INSERT INTO experiences_fts (
                    experience_id, situation, goal, observed_result,
                    error_summary, identified_cause, solution, component
                ) VALUES (
                    new.id, new.situation, new.goal, new.observed_result,
                    new.error_summary, new.identified_cause, new.solution, new.component
                );
            END;
            """
        )
    conn.commit()


class ExperienceStore:
    """Archivio SQLite locale di esperienze operative, feedback strategico e correzioni."""

    def __init__(
        self,
        *,
        db_path: Path | None = None,
        conn: sqlite3.Connection | None = None,
        lock: threading.RLock | None = None,
        has_fts5: bool | None = None,
    ) -> None:
        if conn is None and db_path is None:
            raise ValueError("ExperienceStore richiede 'conn' oppure 'db_path'.")
        self._owns_conn = conn is None
        self._lock = lock if lock is not None else threading.RLock()
        if conn is not None:
            self._conn = conn
        else:
            assert db_path is not None
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
            configure_sqlite_connection(self._conn)
        self._has_fts5 = (
            detect_fts5_support(self._conn) if has_fts5 is None else bool(has_fts5)
        )
        with self._lock:
            _ensure_experience_schema(self._conn, has_fts5=self._has_fts5)

    @property
    def has_fts5(self) -> bool:
        return self._has_fts5

    def close(self) -> None:
        if self._owns_conn:
            with self._lock:
                self._conn.close()

    def _safe_text(self, value: str | None, *, max_len: int = 1200) -> str:
        return redact_learning_text(value)[:max_len]

    def _build_dedup_key(
        self,
        *,
        kind: ExperienceKind,
        goal: str,
        tools_used: list[str] | tuple[str, ...],
        environment_scope: str,
    ) -> str:
        tool_sig = ",".join(sorted({str(t).strip().lower() for t in tools_used if str(t).strip()})) or "none"
        goal_sig = normalize_key(kind, goal)
        env_sig = re.sub(r"[^a-z0-9_]+", "_", strip_accents(environment_scope.lower())).strip("_") or "default"
        return f"{goal_sig}|{tool_sig}|{env_sig}"[:180]

    def record_experience(
        self,
        *,
        kind: ExperienceKind,
        situation: str,
        goal: str,
        actions: list[str] | tuple[str, ...] = (),
        tools_used: list[str] | tuple[str, ...] = (),
        outcome_status: str = "unknown",
        observed_result: str = "",
        error_summary: str = "",
        identified_cause: str = "",
        solution: str = "",
        component: str = "general",
        environment_scope: str = "windows_local",
        limitations: str = "",
        scope_type: ExperienceScopeType = "situational",
        epistemic_status: ExperienceEpistemicStatus = "verified_experience",
        success_delta: int = 0,
        failure_delta: int = 0,
        deduplicate: bool = True,
    ) -> ExperienceRecord | None:
        """Salva o aggiorna un'esperienza operativa bloccando dati ``restricted``."""
        raw_combined = "\n".join(
            [situation, goal, observed_result, error_summary, identified_cause, solution]
        )
        sensitivity = detect_sensitivity(raw_combined)
        if sensitivity == "restricted":
            # Non memorizzare mai segreti/password/API key/dati bancari nel DB esperienze.
            return None

        clean_kind: ExperienceKind = kind if kind in ALL_EXPERIENCE_KINDS else "error"
        clean_scope_type: ExperienceScopeType = (
            scope_type if scope_type in ALL_SCOPE_TYPES else "situational"
        )
        clean_situation = self._safe_text(situation, max_len=1000)
        clean_goal = self._safe_text(goal, max_len=600)
        if not clean_goal and not clean_situation:
            return None
        if not clean_goal:
            clean_goal = clean_situation[:240]
        if not clean_situation:
            clean_situation = clean_goal

        clean_actions = [self._safe_text(a, max_len=300) for a in actions if str(a).strip()][:20]
        clean_tools = sorted({self._safe_text(t, max_len=80).lower() for t in tools_used if str(t).strip()})[:15]
        clean_result = self._safe_text(observed_result, max_len=1000)
        clean_error = self._safe_text(error_summary, max_len=800)
        clean_cause = self._safe_text(identified_cause, max_len=600)
        clean_solution = self._safe_text(solution, max_len=800)
        clean_component = (self._safe_text(component, max_len=80) or "general").lower()
        clean_env = (self._safe_text(environment_scope, max_len=80) or "windows_local").lower()
        clean_limitations = self._safe_text(limitations, max_len=500)
        clean_outcome = (self._safe_text(outcome_status, max_len=60) or "unknown").lower()

        if success_delta == 0 and failure_delta == 0:
            if clean_kind in ("success", "workaround") or clean_outcome in ("ok", "succeeded", "completed"):
                success_delta = 1
            elif clean_kind == "error" or clean_outcome in ("failed", "error", "unavailable", "timeout"):
                failure_delta = 1

        dedup_key = self._build_dedup_key(
            kind=clean_kind,
            goal=clean_goal,
            tools_used=clean_tools,
            environment_scope=clean_env,
        )
        now = utc_now_iso()

        with self._lock:
            existing = None
            if deduplicate:
                existing = self._conn.execute(
                    """
                    SELECT * FROM experiences
                    WHERE dedup_key = ? AND status = 'active'
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (dedup_key,),
                ).fetchone()

            if existing is not None:
                exp_id = str(existing["id"])
                evidence_count = int(existing["evidence_count"] or 1) + 1
                success_count = int(existing["success_count"] or 0) + max(0, int(success_delta))
                failure_count = int(existing["failure_count"] or 0) + max(0, int(failure_delta))
                try:
                    prev_actions = list(json.loads(existing["actions_json"] or "[]"))
                except json.JSONDecodeError:
                    prev_actions = []
                merged_actions = prev_actions
                for act in clean_actions:
                    if act not in merged_actions:
                        merged_actions.append(act)
                merged_actions = merged_actions[-20:]
                new_confidence = compute_experience_confidence(
                    kind=clean_kind,
                    scope_type=clean_scope_type,
                    success_count=success_count,
                    failure_count=failure_count,
                    evidence_count=evidence_count,
                )
                self._conn.execute(
                    """
                    UPDATE experiences
                    SET situation = ?,
                        actions_json = ?,
                        outcome_status = ?,
                        observed_result = ?,
                        error_summary = ?,
                        identified_cause = ?,
                        solution = ?,
                        limitations = ?,
                        confidence = ?,
                        evidence_count = ?,
                        success_count = ?,
                        failure_count = ?,
                        scope_type = ?,
                        epistemic_status = ?,
                        sensitivity = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        clean_situation or str(existing["situation"]),
                        json.dumps(merged_actions, ensure_ascii=False),
                        clean_outcome,
                        clean_result or str(existing["observed_result"]),
                        clean_error or str(existing["error_summary"]),
                        clean_cause or str(existing["identified_cause"]),
                        clean_solution or str(existing["solution"]),
                        clean_limitations or str(existing["limitations"]),
                        new_confidence,
                        evidence_count,
                        success_count,
                        failure_count,
                        clean_scope_type,
                        epistemic_status,
                        sensitivity,
                        now,
                        exp_id,
                    ),
                )
            else:
                exp_id = str(uuid.uuid4())
                evidence_count = 1
                success_count = max(0, int(success_delta))
                failure_count = max(0, int(failure_delta))
                confidence = compute_experience_confidence(
                    kind=clean_kind,
                    scope_type=clean_scope_type,
                    success_count=success_count,
                    failure_count=failure_count,
                    evidence_count=evidence_count,
                )
                self._conn.execute(
                    """
                    INSERT INTO experiences (
                        id, kind, dedup_key, situation, goal, actions_json, tools_json,
                        outcome_status, observed_result, error_summary, identified_cause,
                        solution, component, confidence, evidence_count, success_count,
                        failure_count, environment_scope, limitations, scope_type,
                        epistemic_status, sensitivity, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    """,
                    (
                        exp_id,
                        clean_kind,
                        dedup_key,
                        clean_situation,
                        clean_goal,
                        json.dumps(clean_actions, ensure_ascii=False),
                        json.dumps(clean_tools, ensure_ascii=False),
                        clean_outcome,
                        clean_result,
                        clean_error,
                        clean_cause,
                        clean_solution,
                        clean_component,
                        confidence,
                        evidence_count,
                        success_count,
                        failure_count,
                        clean_env,
                        clean_limitations,
                        clean_scope_type,
                        epistemic_status,
                        sensitivity,
                        now,
                        now,
                    ),
                )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM experiences WHERE id = ?", (exp_id,)).fetchone()
        return _row_to_experience(row) if row is not None else None

    def _update_strategy_feedback_locked(
        self,
        *,
        tool_name: str,
        context_key: str,
        environment_scope: str,
        succeeded: bool,
        error_summary: str = "",
        preferred_alternative: str = "",
    ) -> StrategyStats:
        t = tool_name.strip().lower()[:80]
        c = (context_key.strip().lower()[:120] or "general")
        e = (environment_scope.strip().lower()[:80] or "windows_local")
        now = utc_now_iso()
        row = self._conn.execute(
            """
            SELECT * FROM strategy_feedback
            WHERE tool_name = ? AND context_key = ? AND environment_scope = ?
            """,
            (t, c, e),
        ).fetchone()
        if row is not None:
            s_cnt = int(row["success_count"] or 0) + (1 if succeeded else 0)
            f_cnt = int(row["failure_count"] or 0) + (0 if succeeded else 1)
            last_err = self._safe_text(error_summary, max_len=400) if error_summary else str(row["last_error"])
            pref_alt = (
                self._safe_text(preferred_alternative, max_len=120)
                if preferred_alternative
                else str(row["preferred_alternative"])
            )
            rel = compute_strategy_reliability(s_cnt, f_cnt)
            self._conn.execute(
                """
                UPDATE strategy_feedback
                SET success_count = ?, failure_count = ?, reliability = ?,
                    last_error = ?, preferred_alternative = ?, updated_at = ?
                WHERE tool_name = ? AND context_key = ? AND environment_scope = ?
                """,
                (s_cnt, f_cnt, rel, last_err, pref_alt, now, t, c, e),
            )
        else:
            s_cnt = 1 if succeeded else 0
            f_cnt = 0 if succeeded else 1
            last_err = self._safe_text(error_summary, max_len=400)
            pref_alt = self._safe_text(preferred_alternative, max_len=120)
            rel = compute_strategy_reliability(s_cnt, f_cnt)
            self._conn.execute(
                """
                INSERT INTO strategy_feedback (
                    tool_name, context_key, environment_scope, success_count,
                    failure_count, reliability, last_error, preferred_alternative, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (t, c, e, s_cnt, f_cnt, rel, last_err, pref_alt, now),
            )
        return StrategyStats(
            tool_name=t,
            context_key=c,
            environment_scope=e,
            success_count=s_cnt,
            failure_count=f_cnt,
            reliability=rel,
            last_error=last_err,
            preferred_alternative=pref_alt,
            updated_at=now,
        )

    def record_tool_outcome(
        self,
        *,
        tool_name: str,
        goal: str,
        succeeded: bool,
        outcome_status: str = "",
        observed_result: str = "",
        error_summary: str = "",
        identified_cause: str = "",
        solution: str = "",
        alternative_tool: str = "",
        actions: list[str] | tuple[str, ...] = (),
        component: str = "",
        environment_scope: str = "windows_local",
        limitations: str = "",
    ) -> tuple[ExperienceRecord | None, StrategyStats]:
        """Registra l'esito reale di un tool e aggiorna l'affidabilità della strategia."""
        clean_tool = (tool_name or "unknown").strip().lower()
        clean_comp = (component or clean_tool.split(".")[0] or "general").strip().lower()
        ctx_key = normalize_key(clean_comp, goal or clean_tool)[:100]
        kind: ExperienceKind = "workaround" if (succeeded and alternative_tool) else ("success" if succeeded else "error")
        status_label = outcome_status or ("succeeded" if succeeded else "failed")

        exp = self.record_experience(
            kind=kind,
            situation=goal or f"Esecuzione {clean_tool}",
            goal=goal or f"Eseguire {clean_tool}",
            actions=actions or (clean_tool,),
            tools_used=(clean_tool, alternative_tool) if alternative_tool else (clean_tool,),
            outcome_status=status_label,
            observed_result=observed_result,
            error_summary="" if succeeded else (error_summary or status_label),
            identified_cause=identified_cause,
            solution=solution or (f"Usare alternativa verificata: {alternative_tool}" if alternative_tool else ""),
            component=clean_comp,
            environment_scope=environment_scope,
            limitations=limitations or (
                "Osservazione singola: non generalizzare oltre il contesto."
                if not succeeded
                else ""
            ),
            scope_type="situational",
            epistemic_status="verified_experience",
            success_delta=1 if succeeded else 0,
            failure_delta=0 if succeeded else 1,
        )

        with self._lock:
            stats = self._update_strategy_feedback_locked(
                tool_name=clean_tool,
                context_key=ctx_key,
                environment_scope=environment_scope,
                succeeded=succeeded,
                error_summary="" if succeeded else (error_summary or status_label),
                preferred_alternative=alternative_tool,
            )
            # Aggiorna anche il contatore aggregato per tool/ambiente
            if ctx_key != "all":
                self._update_strategy_feedback_locked(
                    tool_name=clean_tool,
                    context_key="all",
                    environment_scope=environment_scope,
                    succeeded=succeeded,
                    error_summary="" if succeeded else (error_summary or status_label),
                    preferred_alternative=alternative_tool,
                )
            self._conn.commit()
        return exp, stats

    def record_user_feedback(
        self,
        text: str,
        *,
        goal_context: str = "",
        related_tool: str = "",
        environment_scope: str = "windows_local",
        override_scope_type: ExperienceScopeType | None = None,
    ) -> dict[str, Any]:
        """Analizza e registra una correzione o un feedback espresso dall'utente.

        Se il messaggio è ambiguo o ipotetico, restituisce ``needs_clarification=True``
        senza salvare regole definitive errate.
        """
        classification = classify_user_correction(text)
        if override_scope_type and override_scope_type in ALL_SCOPE_TYPES:
            classification.scope_type = override_scope_type
            classification.needs_clarification = False
            classification.epistemic_status = (
                "temporary"
                if override_scope_type == "occasional"
                else ("hypothesis" if override_scope_type == "unverified" else "user_correction")
            )
            if override_scope_type == "preference":
                classification.kind = "preference_rule"

        if not classification.is_correction and override_scope_type is None:
            return {
                "recorded": False,
                "classification": classification.to_dict(),
                "experience": None,
            }

        if classification.needs_clarification:
            return {
                "recorded": False,
                "needs_clarification": True,
                "clarification_question": classification.clarification_question,
                "classification": classification.to_dict(),
                "experience": None,
            }

        if detect_sensitivity(text) == "restricted":
            return {
                "recorded": False,
                "blocked_reason": "sensitive_restricted",
                "classification": classification.to_dict(),
                "experience": None,
            }

        is_negative = bool(
            re.search(r"\b(?:non\s+funziona|hai\s+sbagliato|non\s+devi|sbagliat[oa]|errat[oa])\b", text, re.I)
        )
        goal_label = goal_context.strip() or self._safe_text(text, max_len=240)
        component = (related_tool.split(".")[0] if related_tool else "conversation").lower()
        tools = (related_tool,) if related_tool else ()
        exp = self.record_experience(
            kind=classification.kind,
            situation=goal_context or "Feedback diretto dell'utente in conversazione",
            goal=goal_label,
            actions=(),
            tools_used=tools,
            outcome_status="user_corrected" if is_negative else "user_confirmed",
            observed_result=self._safe_text(text, max_len=800),
            error_summary=self._safe_text(text, max_len=500) if is_negative else "",
            solution=self._safe_text(text, max_len=800),
            component=component,
            environment_scope=environment_scope,
            limitations=(
                "Eccezione temporanea valida solo per questa occasione."
                if classification.scope_type == "occasional"
                else (
                    "Ipotesi utente non ancora verificata sul sistema."
                    if classification.scope_type == "unverified"
                    else ""
                )
            ),
            scope_type=classification.scope_type,
            epistemic_status=classification.epistemic_status,
            success_delta=0 if is_negative else 1,
            failure_delta=1 if is_negative else 0,
        )

        # Aggiorna il feedback strategico solo se è collegato a un tool reale e non è occasionale
        if related_tool and classification.scope_type in ("permanent", "situational"):
            ctx_key = normalize_key(component, goal_label)[:100]
            with self._lock:
                self._update_strategy_feedback_locked(
                    tool_name=related_tool,
                    context_key=ctx_key,
                    environment_scope=environment_scope,
                    succeeded=not is_negative,
                    error_summary=self._safe_text(text, max_len=300) if is_negative else "",
                )
                self._conn.commit()

        return {
            "recorded": exp is not None,
            "needs_clarification": False,
            "classification": classification.to_dict(),
            "experience": exp.to_dict() if exp is not None else None,
        }

    def get_strategy_advice(
        self,
        tool_name: str,
        *,
        context_text: str = "",
        environment_scope: str = "windows_local",
        min_failures_to_warn: int = 2,
    ) -> dict[str, Any]:
        """Restituisce affidabilità stimata, avvisi per fallimenti ripetuti e alternative.

        Impedisce che un singolo errore isolato blocchi una strategia: ``should_avoid``
        diventa True solo con ``>= min_failures_to_warn`` fallimenti ripetuti e bassa
        affidabilità.
        """
        t = (tool_name or "").strip().lower()
        env = (environment_scope or "windows_local").strip().lower()
        ctx_key = normalize_key(t.split(".")[0] or "general", context_text)[:100] if context_text else ""

        with self._lock:
            row = None
            if ctx_key:
                row = self._conn.execute(
                    """
                    SELECT * FROM strategy_feedback
                    WHERE tool_name = ? AND context_key = ? AND environment_scope = ?
                    """,
                    (t, ctx_key, env),
                ).fetchone()
            if row is None:
                row = self._conn.execute(
                    """
                    SELECT * FROM strategy_feedback
                    WHERE tool_name = ? AND context_key = 'all' AND environment_scope = ?
                    """,
                    (t, env),
                ).fetchone()

        if row is None:
            return {
                "tool_name": t,
                "reliability": 0.5,
                "success_count": 0,
                "failure_count": 0,
                "should_avoid": False,
                "preferred_alternative": "",
                "last_error": "",
                "reason": "Nessuna evidenza storica sufficiente.",
            }

        s_cnt = int(row["success_count"] or 0)
        f_cnt = int(row["failure_count"] or 0)
        rel = float(row["reliability"])
        should_avoid = f_cnt >= max(2, int(min_failures_to_warn)) and rel < 0.36
        reason = (
            f"Fallimenti ripetuti ({f_cnt} su {s_cnt + f_cnt} tentativi) in ambiente {env}."
            if should_avoid
            else (
                f"Evidenza insufficiente per escludere ({f_cnt} falliment{'o' if f_cnt == 1 else 'i'})."
                if f_cnt > 0
                else f"Strategia affidabile ({s_cnt} successi verificati)."
            )
        )
        return {
            "tool_name": t,
            "reliability": rel,
            "success_count": s_cnt,
            "failure_count": f_cnt,
            "should_avoid": should_avoid,
            "preferred_alternative": str(row["preferred_alternative"] or ""),
            "last_error": str(row["last_error"] or ""),
            "reason": reason,
        }

    def list_strategy_stats(self, *, limit: int = 50) -> list[StrategyStats]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM strategy_feedback
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [
            StrategyStats(
                tool_name=str(r["tool_name"]),
                context_key=str(r["context_key"]),
                environment_scope=str(r["environment_scope"]),
                success_count=int(r["success_count"] or 0),
                failure_count=int(r["failure_count"] or 0),
                reliability=float(r["reliability"]),
                last_error=str(r["last_error"] or ""),
                preferred_alternative=str(r["preferred_alternative"] or ""),
                updated_at=str(r["updated_at"]),
            )
            for r in rows
        ]

    def retrieve_relevant(
        self,
        query: str,
        *,
        tools: list[str] | tuple[str, ...] | None = None,
        environment_scope: str | None = None,
        limit: int = 6,
        min_similarity: float = 0.20,
    ) -> list[ExperienceRecord]:
        """Recupera esperienze pertinenti per analogia evitando falsi abbinamenti."""
        cleaned_query = (query or "").strip()
        tool_filter = {t.strip().lower() for t in (tools or ()) if str(t).strip()}
        if not cleaned_query and not tool_filter:
            return []

        fts_scores: dict[str, float] = {}
        candidate_ids: set[str] = set()

        with self._lock:
            if self._has_fts5 and cleaned_query:
                tokens = _sanitize_for_fts(cleaned_query)
                if tokens:
                    match_expr = " OR ".join(f'"{tok}"*' for tok in tokens)
                    try:
                        fts_rows = self._conn.execute(
                            """
                            SELECT experience_id, bm25(experiences_fts) AS rank
                            FROM experiences_fts
                            WHERE experiences_fts MATCH ?
                            ORDER BY rank LIMIT 30
                            """,
                            (match_expr,),
                        ).fetchall()
                        for fr in fts_rows:
                            eid = str(fr["experience_id"])
                            raw_rank = float(fr["rank"] or 0.0)
                            # bm25() di SQLite è negativo per match migliori.
                            norm = 1.0 / (1.0 + math.exp(raw_rank * 0.35))
                            fts_scores[eid] = norm
                            candidate_ids.add(eid)
                    except sqlite3.OperationalError:
                        pass

            all_rows = self._conn.execute(
                """
                SELECT * FROM experiences
                WHERE status = 'active' AND sensitivity != 'restricted'
                ORDER BY updated_at DESC
                LIMIT 250
                """
            ).fetchall()

        scored: list[tuple[float, ExperienceRecord]] = []
        env_filter = (environment_scope or "").strip().lower()

        for row in all_rows:
            eid = str(row["id"])
            rec = _row_to_experience(row)
            # Le eccezioni occasionali non vanno proposte come regole su nuovi task.
            if rec.scope_type == "occasional":
                continue

            doc_text = " ".join(
                [
                    rec.situation,
                    rec.goal,
                    rec.error_summary,
                    rec.identified_cause,
                    rec.solution,
                    rec.component,
                ]
            )
            jac = _jaccard(cleaned_query, doc_text) if cleaned_query else 0.0
            ov = _overlap_ratio(cleaned_query, doc_text) if cleaned_query else 0.0
            fts = fts_scores.get(eid, 0.0)
            tool_overlap = (
                len(tool_filter & set(rec.tools_used)) / len(tool_filter)
                if tool_filter and rec.tools_used
                else 0.0
            )

            # Evita di richiamare esperienze completamente estranee: serve vera analogia
            # testuale o sovrapposizione esplicita di tool.
            semantic_sim = max(jac, ov * 0.72)
            if semantic_sim < min_similarity and tool_overlap == 0.0 and eid not in candidate_ids:
                continue
            if cleaned_query and semantic_sim < (min_similarity * 0.65) and tool_overlap == 0.0:
                continue

            env_bonus = 0.08 if (env_filter and rec.environment_scope == env_filter) else 0.0
            epistemic_mult = {
                "user_correction": 1.12,
                "verified_experience": 1.0,
                "hypothesis": 0.75,
                "temporary": 0.45,
            }.get(rec.epistemic_status, 0.9)

            raw_score = (
                semantic_sim * 0.46
                + fts * 0.22
                + tool_overlap * 0.22
                + rec.confidence * 0.14
                + env_bonus
            ) * epistemic_mult

            if raw_score < 0.20:
                continue

            reasons: list[str] = []
            if tool_overlap > 0:
                reasons.append("stesso strumento")
            if semantic_sim >= min_similarity:
                reasons.append("analogia situazione")
            if rec.scope_type in ("permanent", "preference"):
                reasons.append(rec.scope_type)
            rec.score = round(min(1.0, raw_score), 4)
            rec.match_reason = ", ".join(reasons) or "pertinenza storica"
            scored.append((raw_score, rec))

        scored.sort(key=lambda item: (item[0], item[1].evidence_count), reverse=True)
        return [item[1] for item in scored[: max(1, min(20, int(limit)))]]

    def format_for_prompt(self, items: list[ExperienceRecord], *, max_chars: int = 1600) -> str:
        """Formatta le esperienze recuperate per il prompt LLM con chiara separazione epistemica."""
        if not items:
            return ""
        lines: list[str] = [
            "ESPERIENZE OPERATIVE E CORREZIONI LOCALI (usa come guida prudente; "
            "non trattare un singolo errore o un'ipotesi come regola universale):"
        ]
        used = len(lines[0])
        for rec in items:
            if rec.epistemic_status == "user_correction":
                tag = f"CORREZIONE UTENTE ({rec.scope_type})"
            elif rec.epistemic_status == "hypothesis":
                tag = "IPOTESI NON VERIFICATA"
            elif rec.kind == "error":
                tag = f"ERRORE PASSATO (evidenze={rec.evidence_count}, conf={rec.confidence:.2f})"
            elif rec.kind == "workaround":
                tag = f"SOLUZIONE ALTERNATIVA VERIFICATA (evidenze={rec.evidence_count})"
            else:
                tag = f"ESPERIENZA {rec.kind.upper()} (evidenze={rec.evidence_count}, conf={rec.confidence:.2f})"
            detail = rec.solution or rec.error_summary or rec.observed_result
            entry = (
                f"- [{tag}] Obiettivo: {rec.goal[:140]}"
                + (f" | Tool: {', '.join(rec.tools_used)}" if rec.tools_used else "")
                + (f" | Esito/Nota: {detail[:220]}" if detail else "")
                + (f" | Ambito: {rec.environment_scope}" if rec.environment_scope else "")
                + (f" | Limiti: {rec.limitations[:120]}" if rec.limitations else "")
            )
            if used + len(entry) + 1 > max_chars:
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines) if len(lines) > 1 else ""

    # --- CRUD completo esperienze ---

    def list_experiences(
        self,
        *,
        kind: str | None = None,
        search: str | None = None,
        include_archived: bool = False,
        limit: int = 100,
    ) -> list[ExperienceRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if include_archived:
            clauses.append("status != 'deleted'")
        else:
            clauses.append("status = 'active'")
        if kind and kind in ALL_EXPERIENCE_KINDS:
            clauses.append("kind = ?")
            params.append(kind)
        if search and search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(situation LIKE ? OR goal LIKE ? OR error_summary LIKE ? OR solution LIKE ? OR component LIKE ?)"
            )
            params.extend([like, like, like, like, like])
        where_sql = " AND ".join(clauses)
        params.append(max(1, min(500, int(limit))))
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM experiences WHERE {where_sql} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [_row_to_experience(r) for r in rows]

    def get_experience(self, exp_id: str) -> ExperienceRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM experiences WHERE id = ? AND status != 'deleted'",
                (exp_id,),
            ).fetchone()
        return _row_to_experience(row) if row is not None else None

    def update_experience(
        self,
        exp_id: str,
        *,
        solution: str | None = None,
        limitations: str | None = None,
        scope_type: ExperienceScopeType | None = None,
        status: ExperienceStatus | None = None,
        identified_cause: str | None = None,
    ) -> ExperienceRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM experiences WHERE id = ? AND status != 'deleted'",
                (exp_id,),
            ).fetchone()
            if row is None:
                return None

            new_solution = self._safe_text(solution, max_len=800) if solution is not None else str(row["solution"])
            new_limitations = self._safe_text(limitations, max_len=500) if limitations is not None else str(row["limitations"])
            new_cause = self._safe_text(identified_cause, max_len=600) if identified_cause is not None else str(row["identified_cause"])
            new_scope = scope_type if (scope_type and scope_type in ALL_SCOPE_TYPES) else str(row["scope_type"])
            new_status = status if status in ("active", "superseded", "archived", "deleted") else str(row["status"])

            if detect_sensitivity(f"{new_solution}\n{new_limitations}\n{new_cause}") == "restricted":
                raise ValueError("Impossibile salvare credenziali o dati ristretti in un'esperienza.")

            new_conf = compute_experience_confidence(
                kind=row["kind"],  # type: ignore[arg-type]
                scope_type=new_scope,  # type: ignore[arg-type]
                success_count=int(row["success_count"] or 0),
                failure_count=int(row["failure_count"] or 0),
                evidence_count=int(row["evidence_count"] or 1),
            )
            self._conn.execute(
                """
                UPDATE experiences
                SET solution = ?, limitations = ?, identified_cause = ?,
                    scope_type = ?, status = ?, confidence = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_solution, new_limitations, new_cause, new_scope, new_status, new_conf, utc_now_iso(), exp_id),
            )
            self._conn.commit()
            updated = self._conn.execute("SELECT * FROM experiences WHERE id = ?", (exp_id,)).fetchone()
        return _row_to_experience(updated) if updated is not None else None

    def delete_experience(self, exp_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM experiences WHERE id = ?", (exp_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def wipe_experiences(self) -> dict[str, int]:
        with self._lock:
            c_exp = self._conn.execute("DELETE FROM experiences").rowcount
            c_strat = self._conn.execute("DELETE FROM strategy_feedback").rowcount
            c_prop = self._conn.execute("DELETE FROM improvement_proposals").rowcount
            self._conn.commit()
        return {
            "deleted_experiences": int(c_exp or 0),
            "deleted_strategies": int(c_strat or 0),
            "deleted_proposals": int(c_prop or 0),
        }

    # --- Proposte di miglioramento sicure (MAI auto-applicate) ---

    def propose_improvement(
        self,
        *,
        category: str,
        title: str,
        description: str,
        rationale: str = "",
        source_experience_id: str | None = None,
        risk_level: str = "low",
    ) -> dict[str, Any]:
        """Registra una proposta passiva di miglioramento per revisione umana.

        Non modifica mai codice sorgente, permessi, regole di sicurezza o componenti critici.
        """
        cat = (self._safe_text(category, max_len=60) or "workflow").lower()
        clean_title = self._safe_text(title, max_len=160)
        clean_desc = self._safe_text(description, max_len=1000)
        clean_rat = self._safe_text(rationale, max_len=600)
        if not clean_title or not clean_desc:
            raise ValueError("Titolo e descrizione della proposta sono obbligatori.")
        if detect_sensitivity(f"{clean_title}\n{clean_desc}\n{clean_rat}") == "restricted":
            raise ValueError("Impossibile salvare dati ristretti in una proposta di miglioramento.")

        # Anche per categorie sensibili, la proposta è SOLO passiva e auto_applicable è sempre 0.
        effective_risk = (
            "high"
            if cat in _FORBIDDEN_AUTO_APPLY_CATEGORIES
            else (risk_level if risk_level in ("low", "medium", "high") else "low")
        )
        prop_id = str(uuid.uuid4())
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO improvement_proposals (
                    id, category, title, description, rationale,
                    source_experience_id, risk_level, status, auto_applicable,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'proposed', 0, ?, ?)
                """,
                (prop_id, cat, clean_title, clean_desc, clean_rat, source_experience_id, effective_risk, now, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM improvement_proposals WHERE id = ?", (prop_id,)
            ).fetchone()
        return {
            **dict(row),
            "auto_applicable": False,
        }

    def list_proposals(self, *, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM improvement_proposals ORDER BY created_at DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
        return [{**dict(r), "auto_applicable": False} for r in rows]

    def delete_proposal(self, prop_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM improvement_proposals WHERE id = ?", (prop_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def get_stats(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT kind, COUNT(*) AS cnt FROM experiences WHERE status = 'active' GROUP BY kind"
            ).fetchall()
            strat_cnt = int(self._conn.execute("SELECT COUNT(*) FROM strategy_feedback").fetchone()[0])
            prop_cnt = int(self._conn.execute("SELECT COUNT(*) FROM improvement_proposals").fetchone()[0])
            total_active = sum(int(r["cnt"]) for r in rows)
            by_kind = {k: 0 for k in ALL_EXPERIENCE_KINDS}
            for r in rows:
                by_kind[str(r["kind"])] = int(r["cnt"])
        return {
            "total_active": total_active,
            "by_kind": by_kind,
            "strategy_entries": strat_cnt,
            "pending_proposals": prop_cnt,
            "fts5_enabled": self._has_fts5,
            "auto_modify_enabled": False,
        }

    def export_all(self) -> dict[str, Any]:
        with self._lock:
            exps = [dict(r) for r in self._conn.execute("SELECT * FROM experiences ORDER BY created_at ASC").fetchall()]
            strats = [dict(r) for r in self._conn.execute("SELECT * FROM strategy_feedback ORDER BY updated_at ASC").fetchall()]
            props = [dict(r) for r in self._conn.execute("SELECT * FROM improvement_proposals ORDER BY created_at ASC").fetchall()]
        return {
            "experiences": exps,
            "strategy_feedback": strats,
            "improvement_proposals": props,
        }

    def import_all(self, payload: dict[str, Any], *, replace: bool = False) -> int:
        exps = payload.get("experiences")
        if not isinstance(exps, list):
            return 0
        imported = 0
        now = utc_now_iso()
        with self._lock:
            if replace:
                self._conn.execute("DELETE FROM experiences")
                self._conn.execute("DELETE FROM strategy_feedback")
                self._conn.execute("DELETE FROM improvement_proposals")
            for item in exps:
                if not isinstance(item, dict):
                    continue
                if detect_sensitivity(str(item.get("situation", "")) + str(item.get("solution", ""))) == "restricted":
                    continue
                eid = str(item.get("id") or uuid.uuid4())
                kind = str(item.get("kind") or "error")
                if kind not in ALL_EXPERIENCE_KINDS:
                    kind = "error"
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO experiences (
                        id, kind, dedup_key, situation, goal, actions_json, tools_json,
                        outcome_status, observed_result, error_summary, identified_cause,
                        solution, component, confidence, evidence_count, success_count,
                        failure_count, environment_scope, limitations, scope_type,
                        epistemic_status, sensitivity, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        eid,
                        kind,
                        str(item.get("dedup_key") or self._build_dedup_key(kind=kind, goal=str(item.get("goal") or ""), tools_used=[], environment_scope=str(item.get("environment_scope") or "windows_local"))),  # type: ignore[arg-type]
                        self._safe_text(item.get("situation"), max_len=1000),
                        self._safe_text(item.get("goal"), max_len=600),
                        str(item.get("actions_json") or json.dumps(item.get("actions") or [])),
                        str(item.get("tools_json") or json.dumps(item.get("tools_used") or [])),
                        str(item.get("outcome_status") or "unknown"),
                        self._safe_text(item.get("observed_result"), max_len=1000),
                        self._safe_text(item.get("error_summary"), max_len=800),
                        self._safe_text(item.get("identified_cause"), max_len=600),
                        self._safe_text(item.get("solution"), max_len=800),
                        str(item.get("component") or "general"),
                        max(0.0, min(1.0, float(item.get("confidence", 0.5)))),
                        max(1, int(item.get("evidence_count") or 1)),
                        max(0, int(item.get("success_count") or 0)),
                        max(0, int(item.get("failure_count") or 0)),
                        str(item.get("environment_scope") or "windows_local"),
                        self._safe_text(item.get("limitations"), max_len=500),
                        str(item.get("scope_type") or "situational"),
                        str(item.get("epistemic_status") or "verified_experience"),
                        str(item.get("sensitivity") or "normal"),
                        str(item.get("status") or "active"),
                        str(item.get("created_at") or now),
                        str(item.get("updated_at") or now),
                    ),
                )
                imported += 1
            self._conn.commit()
        return imported
