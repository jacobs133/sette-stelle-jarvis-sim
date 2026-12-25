"""Estrazione automatica, classificazione sensibilità e query di richiamo (V4).

Progettata per essere:
- Conservativa: non trasforma ogni frase in un ricordo permanente.
- Sicura: intercetta credenziali/segreti/dati sensibili prima del salvataggio.
- Evoluta: distingue fatti dichiarati, preferenze, ipotesi e note temporanee,
  estrae date/scadenze e genera chiavi normalizzate per rilevare duplicati
  e contraddizioni.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.memory.base import EpistemicStatus, MemoryKind, SensitivityLevel
from app.memory.embeddings import strip_accents, tokenize_for_semantics

# --- Rilevamento dati sensibili / ristretti ---

_RESTRICTED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:password|passwd|pwd|passphrase|pin)\s*(?:è|e|:|=)\s*\S+", re.I),
    re.compile(r"\b(?:api[_ -]?key|secret[_ -]?key|access[_ -]?token|bearer)\s*(?:è|e|:|=)\s*\S+", re.I),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bIT\d{2}[A-Z]\d{10}[A-Z0-9]{12}\b", re.I),  # IBAN italiano
    re.compile(r"\b(?:\d[ -]*?){13,16}\b"),  # numero carta potenziale
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)

_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b[A-Z]{6}\d{2}[A-Z]\d{2}[A-Z]\d{3}[A-Z]\b", re.I),  # Codice Fiscale
    re.compile(r"\b(?:telefono|cellulare|numero di telefono)\s*(?:è|e|:)\s*[\d+\s-]{7,}", re.I),
    re.compile(r"\b(?:stipendio|reddito|mutuo|conto corrente|patrimonio)\b", re.I),
    re.compile(r"\b(?:diagnosi|malattia|farmaco|terapia|allergi[ae])\b", re.I),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
)


def detect_sensitivity(text: str) -> SensitivityLevel:
    """Classifica la sensibilità del testo per applicare tutele esplicite."""
    for pat in _RESTRICTED_PATTERNS:
        if pat.search(text):
            return "restricted"
    for pat in _SENSITIVE_PATTERNS:
        if pat.search(text):
            return "sensitive"
    return "normal"


def normalize_key(prefix: str, value: str) -> str:
    """Crea una chiave stabile per deduplicazione e rilevamento aggiornamenti."""
    tokens = [t for t in tokenize_for_semantics(value) if not t.startswith("__")][:6]
    body = "_".join(tokens) if tokens else re.sub(r"[^a-z0-9]+", "_", strip_accents(value.lower())).strip("_")[:48]
    return f"{prefix}:{body}" if body else prefix


# --- Rilevamento comandi conversazionali di richiamo ---

_RECALL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*cosa\s+(?:ricordi|sai)\s+(?:di|su|riguardo\s+a|del|dello|della|dei|degli|delle)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*(?:ti\s+)?ricordi\s+(?:cosa\s+abbiamo\s+deciso\s+(?:per|su)|qualcosa\s+(?:di|su)|di|su)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*mostra(?:mi)?\s+(?:i\s+ricordi|cosa\s+ricordi)\s+(?:di|su)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*what\s+do\s+you\s+remember\s+about\s+(.+?)\??\s*$", re.I),
)


def detect_recall_query(text: str) -> str | None:
    """Restituisce l'argomento richiesto se l'utente chiede esplicitamente cosa ricorda JARVIS."""
    cleaned = text.strip()
    if not cleaned:
        return None
    for pat in _RECALL_PATTERNS:
        match = pat.match(cleaned)
        if match:
            topic = match.group(1).strip(" ?.!,;:\"'")
            if topic:
                return topic
    return None


# --- Rilevamento date e scadenze ---

_EXPLICIT_DATE_RE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})(?:[/.-](\d{2,4}))?\b")
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_DEADLINE_HINT_RE = re.compile(r"\b(entro|scadenza|scade|deadline|consegna|appuntamento)\b", re.I)


def extract_temporal_info(text: str, *, reference_dt: datetime | None = None) -> tuple[str | None, str | None]:
    """Estrae ``(event_date, valid_until)`` in formato ISO ``YYYY-MM-DD``."""
    ref = reference_dt or datetime.now(timezone.utc)
    lower = strip_accents(text.lower())
    is_deadline = bool(_DEADLINE_HINT_RE.search(text))

    iso_match = _ISO_DATE_RE.search(text)
    if iso_match:
        d = iso_match.group(1)
        return (None, d) if is_deadline else (d, None)

    dmy = _EXPLICIT_DATE_RE.search(text)
    if dmy:
        day, month = int(dmy.group(1)), int(dmy.group(2))
        year_raw = dmy.group(3)
        year = ref.year if not year_raw else (2000 + int(year_raw) if len(year_raw) == 2 else int(year_raw))
        if 1 <= month <= 12 and 1 <= day <= 31:
            try:
                iso = datetime(year, month, day, tzinfo=timezone.utc).date().isoformat()
                return (None, iso) if is_deadline else (iso, None)
            except ValueError:
                pass

    if "domani" in lower:
        iso = (ref + timedelta(days=1)).date().isoformat()
        return (None, iso) if is_deadline else (iso, None)
    if "prossima settimana" in lower or "settimana prossima" in lower:
        iso = (ref + timedelta(days=7)).date().isoformat()
        return (None, iso) if is_deadline else (iso, None)
    if "dopodomani" in lower:
        iso = (ref + timedelta(days=2)).date().isoformat()
        return (None, iso) if is_deadline else (iso, None)

    return None, None


@dataclass(frozen=True, slots=True)
class MemoryCandidate:
    """Candida un ricordo estratto da una frase dell'utente."""

    kind: MemoryKind
    title: str
    content: str
    normalized_key: str
    epistemic_status: EpistemicStatus
    confidence: float
    importance: float
    sensitivity: SensitivityLevel
    polarity: int = 1  # +1 positivo/affermazione, -1 negazione/avversione
    event_date: str | None = None
    valid_until: str | None = None
    tags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class _ExtractionRule:
    pattern: re.Pattern[str]
    kind: MemoryKind
    epistemic_status: EpistemicStatus
    title_template: str
    key_prefix: str
    confidence: float
    importance: float
    polarity: int = 1
    slot_based: bool = False  # True -> stessa chiave sostituisce valore precedente (es. nome/città)


_RULES: tuple[_ExtractionRule, ...] = (
    # Richiesta esplicita dell'utente: massima priorità.
    _ExtractionRule(
        pattern=re.compile(
            r"(?:ricorda(?:\s+che)?|memorizza(?:\s*:|\s+che)?|tieni\s+a\s+mente(?:\s+che)?)\s+(.{4,240})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Nota richiesta dall'utente",
        key_prefix="explicit",
        confidence=0.96,
        importance=0.92,
    ),
    # Identità e profilo personale (slot univoci: aggiornano i precedenti).
    _ExtractionRule(
        pattern=re.compile(r"\bmi\s+chiamo\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\- ]{1,50})", re.I),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Nome dell'utente",
        key_prefix="slot:user_name",
        confidence=0.96,
        importance=0.95,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:vivo|abito)\s+a\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\- ]{1,60})", re.I
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Città di residenza",
        key_prefix="slot:user_city",
        confidence=0.92,
        importance=0.82,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:lavoro\s+come|faccio\s+il|faccio\s+la|sono\s+un[a']?)\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ0-9'\- ]{2,70})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Ruolo o attività",
        key_prefix="slot:user_role",
        confidence=0.82,
        importance=0.78,
        slot_based=True,
    ),
    # Preferenze positive e negative.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:non\s+mi\s+piace|odio|preferisco\s+evitare|evita(?:\s+di)?)\s+(.{3,160})",
            re.I,
        ),
        kind="preference",
        epistemic_status="preference",
        title_template="Preferenza negativa",
        key_prefix="pref",
        confidence=0.86,
        importance=0.76,
        polarity=-1,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:preferisco|mi\s+piace|amo\s+usare|voglio\s+sempre)\s+(.{3,160})",
            re.I,
        ),
        kind="preference",
        epistemic_status="preference",
        title_template="Preferenza dell'utente",
        key_prefix="pref",
        confidence=0.86,
        importance=0.76,
        polarity=1,
    ),
    # Abitudini e procedure.
    _ExtractionRule(
        pattern=re.compile(r"\b(?:di\s+solito|solitamente|ogni\s+giorno|uso\s+sempre)\s+(.{3,180})", re.I),
        kind="procedural",
        epistemic_status="stated_fact",
        title_template="Abitudine o procedura",
        key_prefix="habit",
        confidence=0.76,
        importance=0.66,
    ),
    # Obiettivi personali.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:il\s+mio\s+obiettivo(?:\s+è|\s+e)?|voglio\s+raggiungere|punto\s+a)\s+(.{4,200})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Obiettivo personale",
        key_prefix="goal",
        confidence=0.88,
        importance=0.86,
    ),
    # Progetti e decisioni architetturali.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:abbiamo\s+deciso(?:\s+di|\s+che)?|la\s+decisione(?:\s+è|\s+e)?|scelta\s+architetturale\s*:?)\s+(.{4,220})",
            re.I,
        ),
        kind="project",
        epistemic_status="stated_fact",
        title_template="Decisione di progetto",
        key_prefix="proj_decision",
        confidence=0.9,
        importance=0.85,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:sto\s+lavorando\s+(?:a|al|alla|su)|stiamo\s+(?:costruendo|sviluppando)|il\s+mio\s+progetto(?:\s+è|\s+e)?)\s+(.{4,200})",
            re.I,
        ),
        kind="project",
        epistemic_status="stated_fact",
        title_template="Progetto attivo",
        key_prefix="project",
        confidence=0.84,
        importance=0.82,
    ),
    # Note temporali e scadenze.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:scadenza|entro\s+il|appuntamento|devo\s+consegnare|ricordami\s+il)\s+(.{3,180})",
            re.I,
        ),
        kind="temporal",
        epistemic_status="temporary",
        title_template="Evento o scadenza",
        key_prefix="temporal",
        confidence=0.84,
        importance=0.84,
    ),
    # Ipotesi e note temporanee (bassa stabilità, etichettate come tali).
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:ipotesi\s*:|forse\s+useremo|per\s+ora\s+|temporaneamente\s+)(.{4,180})",
            re.I,
        ),
        kind="working",
        epistemic_status="hypothesis",
        title_template="Ipotesi o nota temporanea",
        key_prefix="temp",
        confidence=0.58,
        importance=0.5,
    ),
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;\n])\s+")
_QUESTION_END_RE = re.compile(r"\?\s*$")


def _build_title(base: str, detail: str) -> str:
    clean = detail.strip(" .,;:!?")
    short = clean[:52].rstrip() + ("…" if len(clean) > 52 else "")
    return f"{base}: {short}" if short else base


def _is_trivial_message(text: str) -> bool:
    cleaned = text.strip()
    if len(cleaned) < 12:
        return True
    if _QUESTION_END_RE.search(cleaned) and not cleaned.lower().startswith(("ricorda", "memorizza")):
        return True
    return False


def extract_memory_candidates(
    user_text: str,
    *,
    reference_dt: datetime | None = None,
    project_id: str | None = None,
) -> list[MemoryCandidate]:
    """Estrae in modo conservativo i ricordi ad alto segnale da un messaggio utente."""
    if not user_text or not user_text.strip():
        return []
    if detect_recall_query(user_text):
        return []

    candidates: list[MemoryCandidate] = []
    seen_keys: set[str] = set()

    for sentence in _SENTENCE_SPLIT_RE.split(user_text.strip()):
        sentence = sentence.strip()
        if _is_trivial_message(sentence):
            continue

        sensitivity = detect_sensitivity(sentence)
        event_date, valid_until = extract_temporal_info(sentence, reference_dt=reference_dt)

        for rule in _RULES:
            match = rule.pattern.search(sentence)
            if not match:
                continue
            captured = match.group(1).strip(" .,;:!?\"'")
            if len(captured) < 3:
                continue

            content = sentence if len(sentence) <= 320 else captured
            if rule.slot_based:
                key = rule.key_prefix
                title = rule.title_template
            else:
                key = normalize_key(rule.key_prefix, captured)
                title = _build_title(rule.title_template, captured)

            if key in seen_keys:
                continue
            seen_keys.add(key)

            tags: list[str] = [rule.kind]
            if project_id:
                tags.append(project_id)
            if event_date or valid_until:
                tags.append("temporale")
            if rule.polarity < 0:
                tags.append("evitare")

            candidates.append(
                MemoryCandidate(
                    kind=rule.kind,
                    title=title,
                    content=content,
                    normalized_key=key,
                    epistemic_status=rule.epistemic_status,
                    confidence=rule.confidence,
                    importance=rule.importance,
                    sensitivity=sensitivity,
                    polarity=rule.polarity,
                    event_date=event_date,
                    valid_until=valid_until,
                    tags=tuple(tags),
                )
            )
            break  # Una sola regola principale per frase per evitare duplicati rumore.

    return candidates


def detect_polarity(text: str) -> int:
    lower = strip_accents(text.lower())
    negative_markers = ("non mi piace", "odio", "preferisco evitare", "evita ", "non voglio", "non uso")
    return -1 if any(marker in lower for marker in negative_markers) else 1
