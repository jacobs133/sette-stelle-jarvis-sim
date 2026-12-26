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

_BROAD_PROFILE_RECALL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:che\s+)?cosa\s+(?:ti\s+)?(?:ricordi|sai|hai\s+memorizzato|hai\s+salvato)(?:\s+(?:di|su)\s+me|\s+sul\s+mio\s+profilo)?\??\s*$", re.I),
    re.compile(r"^\s*ti\s+ricordi\s+di\s+me\??\s*$", re.I),
    re.compile(r"^\s*chi\s+sono(?:\s+io)?\??\s*$", re.I),
    re.compile(r"^\s*(?:dimmi|raccontami|elenca(?:mi)?)\s+(?:cosa\s+(?:sai|ricordi)(?:\s+di\s+me)?|tutto\s+quello\s+che\s+(?:sai|ricordi)|qualcosa\s+su\s+di\s+me|i\s+miei\s+ricordi)\??\s*$", re.I),
    re.compile(r"^\s*parlami\s+di\s+me\??\s*$", re.I),
    re.compile(r"^\s*quali\s+sono\s+i\s+miei\s+ricordi\??\s*$", re.I),
    re.compile(r"^\s*(?:what\s+do\s+you\s+(?:know|remember)\s+about\s+me|who\s+am\s+i|tell\s+me\s+about\s+myself)\??\s*$", re.I),
)

_CONVERSATION_RECALL_PATTERNS: tuple[tuple[re.Pattern[str], bool], ...] = (
    (re.compile(r"(?:di\s+cosa\s+abbiamo\s+parlato|cosa\s+abbiamo\s+detto|cosa\s+ti\s+(?:avevo|ho)\s+(?:detto|raccontato|scritto|spiegato|chiesto))\s+(?:su|di|riguardo\s+a(?:l|llo|lla|i|gli|lle)?|in\s+merito\s+a(?:l|llo|lla|i|gli|lle)?|sul|sullo|sulla|sui|sugli|sulle|del|dello|della|dei|degli|delle)\s+(.+?)\??\s*$", re.I), True),
    (re.compile(r"(?:di\s+cosa\s+abbiamo\s+parlato|cosa\s+abbiamo\s+detto|cosa\s+ti\s+(?:avevo|ho)\s+(?:chiesto|detto|raccontato|scritto)|cosa\s+mi\s+hai\s+(?:detto|risposto))(?:\s+(?:ieri|prima|tempo\s+fa|l['’]altro\s+giorno|nell['’]altra\s+chat|nella\s+chat\s+precedente|nella\s+conversazione\s+precedente|l['’]ultima\s+volta|la\s+scorsa\s+volta))?\??\s*$", re.I), False),
    (re.compile(r"(?:nell['’]altra\s+chat|nella\s+chat\s+precedente|nella\s+conversazione\s+precedente|la\s+scorsa\s+volta|l['’]ultima\s+volta)\s+(?:parlavamo|abbiamo\s+parlato|ti\s+(?:avevo|ho)\s+(?:chiesto|detto|raccontato)|mi\s+hai\s+detto)(?:\s+(?:di|su|riguardo\s+a)\s+(.+?))?\??\s*$", re.I), True),
    (re.compile(r"(?:what\s+did\s+(?:we\s+talk|i\s+tell\s+you)\s+about)\s*(.+?)?\??\s*$", re.I), True),
)

_PROFILE_QUESTION_MAPPINGS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^\s*(?:come\s+mi\s+chiamo|qual\s+[èe]\s+il\s+mio\s+nome|ti\s+ricordi\s+il\s+mio\s+nome|sai\s+come\s+mi\s+chiamo)\??\s*$", re.I), "nome utente"),
    (re.compile(r"^\s*(?:dove\s+(?:vivo|abito)|in\s+che\s+citt[àa]\s+(?:vivo|abito)|di\s+dove\s+sono)\??\s*$", re.I), "città residenza"),
    (re.compile(r"^\s*(?:quanti\s+anni\s+ho|qual\s+[èe]\s+la\s+mia\s+et[àa])\??\s*$", re.I), "età"),
    (re.compile(r"^\s*(?:quando\s+[èe]\s+il\s+mio\s+compleanno|quando\s+sono\s+nat[oa])\??\s*$", re.I), "compleanno"),
    (re.compile(r"^\s*(?:che\s+lavoro\s+faccio|cosa\s+faccio\s+di\s+lavoro|qual\s+[èe]\s+(?:il\s+mio\s+lavoro|la\s+mia\s+professione|il\s+mio\s+ruolo))\??\s*$", re.I), "lavoro ruolo"),
    (re.compile(r"^\s*(?:cosa\s+studio|che\s+cosa\s+studio|cosa\s+frequento)\??\s*$", re.I), "studio"),
    (re.compile(r"^\s*(?:quali\s+sono\s+le\s+mie\s+preferenze|cosa\s+preferisco|cosa\s+(?:non\s+)?mi\s+piace)\??\s*$", re.I), "preferenze"),
    (re.compile(r"^\s*(?:a\s+cosa\s+sto\s+lavorando|su\s+cosa\s+sto\s+lavorando|qual\s+[èe]\s+il\s+mio\s+progetto|quali\s+sono\s+i\s+miei\s+(?:progetti|obiettivi)|qual\s+[èe]\s+il\s+mio\s+obiettivo)\??\s*$", re.I), "progetto obiettivi"),
    (re.compile(r"^\s*qual\s+[èe]\s+(?:il\s+mio|la\s+mia)\s+([A-Za-zÀ-ÖØ-öø-ÿ ]{2,30}?)\s+(?:preferito|preferita)\??\s*$", re.I), "preferito"),
)

_RECALL_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*cosa\s+(?:ricordi|sai|ti\s+(?:avevo|ho)\s+(?:detto|raccontato|scritto|spiegato))\s+(?:di|su|riguardo\s+a(?:l|llo|lla|i|gli|lle)?|in\s+merito\s+a(?:l|llo|lla|i|gli|lle)?|del|dello|della|dei|degli|delle|sul|sullo|sulla)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*(?:ti\s+)?ricordi\s+(?:cosa\s+abbiamo\s+deciso\s+(?:per|su)|qualcosa\s+(?:di|su)|che|del|dello|della|dei|degli|delle|il|la|lo|di|su)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*(?:mostra(?:mi)?|dimmi|parlami\s+di)\s+(?:i\s+ricordi|cosa\s+ricordi|quello\s+che\s+(?:sai|ricordi))\s+(?:di|su|riguardo\s+a(?:l|llo|lla)?)\s+(.+?)\??\s*$", re.I),
    re.compile(r"^\s*what\s+do\s+you\s+remember\s+about\s+(.+?)\??\s*$", re.I),
)


def is_broad_profile_recall(text: str) -> bool:
    """True quando l'utente chiede in generale cosa JARVIS sa/ricorda su di lui."""
    cleaned = text.strip()
    if not cleaned:
        return False
    return any(pat.match(cleaned) for pat in _BROAD_PROFILE_RECALL_PATTERNS)


def detect_conversation_recall_query(text: str) -> str | None:
    """Restituisce il topic o un marker generico se l'utente chiede di conversazioni precedenti."""
    cleaned = text.strip()
    if not cleaned:
        return None
    for pat, has_topic_group in _CONVERSATION_RECALL_PATTERNS:
        match = pat.search(cleaned)
        if not match:
            continue
        if has_topic_group and match.lastindex and match.group(1):
            topic = match.group(1).strip(" ?.!,;:\"'")
            if topic:
                return topic
        return "conversazioni precedenti"
    return None


def detect_recall_query(text: str) -> str | None:
    """Restituisce l'argomento richiesto se l'utente chiede esplicitamente cosa ricorda JARVIS."""
    cleaned = text.strip()
    if not cleaned:
        return None
    if is_broad_profile_recall(cleaned):
        return "profilo utente"
    for pat, topic_label in _PROFILE_QUESTION_MAPPINGS:
        match = pat.match(cleaned)
        if match:
            if topic_label == "preferito" and match.lastindex and match.group(1):
                return f"{match.group(1).strip()} preferito"
            return topic_label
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


_NON_NAME_WORDS = frozenset(
    {
        "stato", "stata", "molto", "poco", "sicuro", "sicura", "pronto", "pronta",
        "felice", "triste", "stanco", "stanca", "qui", "li", "arrabbiato", "arrabbiata",
        "nuovo", "nuova", "solo", "sola", "tornato", "tornata", "appena", "sempre",
        "ancora", "gia", "già", "davvero", "proprio", "anche", "un", "una", "il", "la",
        "di", "da", "in", "a", "con", "per", "che", "non", "ciao", "salve", "buongiorno",
    }
)


_RULES: tuple[_ExtractionRule, ...] = (
    # Richiesta esplicita dell'utente: massima priorità (nessun troncamento).
    _ExtractionRule(
        pattern=re.compile(
            r"(?:ricordati(?:\s+che|\s+di)?|ricorda(?:\s+che)?|non\s+dimenticare(?:\s+che|\s+di)?|"
            r"memorizza(?:\s*:|\s+che)?|segnati(?:\s+che)?|annota(?:\s+che)?|"
            r"tieni\s+a\s+mente(?:\s+che)?|salva\s+quest[ao](?:\s+informazione|\s+nota)?\s*:?)\s+(.{3,})",
            re.I | re.S,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Nota richiesta dall'utente",
        key_prefix="explicit",
        confidence=0.96,
        importance=0.94,
    ),
    _ExtractionRule(
        pattern=re.compile(r"\brispondi\s+sempre\s+(.{3,})", re.I | re.S),
        kind="preference",
        epistemic_status="preference",
        title_template="Stile di risposta preferito",
        key_prefix="pref:reply_style",
        confidence=0.94,
        importance=0.90,
        slot_based=True,
    ),
    # Identità e profilo personale (slot univoci: aggiornano i precedenti).
    _ExtractionRule(
        pattern=re.compile(
            r"(?:\bmi\s+chiamo|\bil\s+mio\s+nome\s+(?:è|e)|\bda\s+oggi\s+chiamami|\bpuoi\s+chiamarmi)\s+"
            r"([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\- ]{1,60})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Nome dell'utente",
        key_prefix="slot:user_name",
        confidence=0.96,
        importance=0.96,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(r"^\s*[Ss]ono\s+([A-ZÀ-ÖØ-Þ][a-zà-öø-ÿ'\-]{2,30})(?:[.,!?\s]|$)"),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Nome dell'utente",
        key_prefix="slot:user_name",
        confidence=0.86,
        importance=0.94,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:vivo|abito)\s+(?:a|in)\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\- ]{1,80})", re.I
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Città di residenza",
        key_prefix="slot:user_city",
        confidence=0.92,
        importance=0.86,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:vengo\s+da|sono\s+di|sono\s+nat[oa]\s+a|originari[oa]\s+di)\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ'\- ]{1,80})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Origine o città natale",
        key_prefix="slot:user_origin",
        confidence=0.88,
        importance=0.80,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(r"\bho\s+(\d{1,3})\s+anni\b", re.I),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Età dell'utente",
        key_prefix="slot:user_age",
        confidence=0.94,
        importance=0.82,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:il\s+mio\s+compleanno\s+(?:è|e)|sono\s+nat[oa]\s+il)\s+([^.,;!?]{3,60})", re.I
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Compleanno dell'utente",
        key_prefix="slot:user_birthday",
        confidence=0.92,
        importance=0.82,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:lavoro\s+come|faccio\s+il|faccio\s+la|sono\s+un[a']?)\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ0-9'\- ]{2,})",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Ruolo o attività",
        key_prefix="slot:user_role",
        confidence=0.84,
        importance=0.82,
        slot_based=True,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:studio|frequento)\s+([A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ0-9'\- ]{2,})", re.I
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Studi dell'utente",
        key_prefix="slot:user_study",
        confidence=0.84,
        importance=0.80,
        slot_based=True,
    ),
    # Relazioni personali e collaboratori.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:mi[oa]\s+(?:fratello|sorella|madre|padre|mamma|papà|nonn[oa]|zi[oa]|cugin[oa]|"
            r"amic[oa]|collega|partner|compagn[oa]|fidanzat[oa]|moglie|marito|figli[oa]|capo|socio|mentore)"
            r"|il\s+mio\s+(?:fratello|padre|nonno|zio|cugino|amico|collega|partner|compagno|fidanzato|marito|figlio|capo|socio|mentore)"
            r"|la\s+mia\s+(?:sorella|madre|nonna|zia|cugina|amica|collega|partner|compagna|fidanzata|moglie|figlia|socia))"
            r"\s+(.{2,})",
            re.I | re.S,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Relazione personale",
        key_prefix="relation",
        confidence=0.88,
        importance=0.82,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:il\s+mio|la\s+mia)\s+([A-Za-zÀ-ÖØ-öø-ÿ ]{2,30}?\s+(?:preferito|preferita)\s+(?:è|e)\s+[^.,;!?]{2,})",
            re.I,
        ),
        kind="preference",
        epistemic_status="preference",
        title_template="Preferenza personale",
        key_prefix="pref_fav",
        confidence=0.92,
        importance=0.84,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\bho\s+un(?:a)?\s+((?:cane|gatto|gatta|coniglio|criceto|pappagallo)(?:\s+che\s+si\s+chiama\s+[A-Za-zÀ-ÖØ-öø-ÿ'\- ]{2,40})?)",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Animale domestico",
        key_prefix="pet",
        confidence=0.90,
        importance=0.78,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\bparlo\s+((?:bene\s+|correntemente\s+|un\s+po'\s+di\s+)?(?:italiano|inglese|francese|spagnolo|tedesco|portoghese|cinese|giapponese|russo|arabo)[^.,;!?]*)",
            re.I,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Lingue parlate",
        key_prefix="lang",
        confidence=0.86,
        importance=0.74,
    ),
    # Preferenze positive e negative.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:non\s+mi\s+piace|odio|preferisco\s+evitare|evita(?:\s+di)?)\s+(.{3,})",
            re.I | re.S,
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
            r"\b(?:preferisco|mi\s+piace|amo\s+usare|voglio\s+sempre)\s+(.{3,})",
            re.I | re.S,
        ),
        kind="preference",
        epistemic_status="preference",
        title_template="Preferenza dell'utente",
        key_prefix="pref",
        confidence=0.86,
        importance=0.76,
        polarity=1,
    ),
    # Hardware, setup e strumenti personali.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:ho\s+un\s+(?:pc|computer|portatile|notebook|server|mac)|il\s+mio\s+(?:pc|computer|setup|sistema)|"
            r"la\s+mia\s+(?:gpu|scheda\s+video|cpu|ram)|uso\s+(?:windows|linux|macos|ubuntu|ollama|python|rust|react))\s+(.{2,})",
            re.I | re.S,
        ),
        kind="semantic",
        epistemic_status="stated_fact",
        title_template="Setup tecnico",
        key_prefix="setup",
        confidence=0.84,
        importance=0.78,
    ),
    # Abitudini e procedure.
    _ExtractionRule(
        pattern=re.compile(r"\b(?:di\s+solito|solitamente|ogni\s+giorno|ogni\s+mattina|ogni\s+sera|uso\s+sempre)\s+(.{3,})", re.I | re.S),
        kind="procedural",
        epistemic_status="stated_fact",
        title_template="Abitudine o procedura",
        key_prefix="habit",
        confidence=0.78,
        importance=0.68,
    ),
    # Obiettivi personali.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:il\s+mio\s+obiettivo(?:\s+è|\s+e)?|voglio\s+raggiungere|punto\s+a|vorrei\s+costruire|vorrei\s+creare)\s+(.{4,})",
            re.I | re.S,
        ),
        kind="personal",
        epistemic_status="stated_fact",
        title_template="Obiettivo personale",
        key_prefix="goal",
        confidence=0.88,
        importance=0.86,
    ),
    # Progetti e decisioni architetturali (inclusa menzione esplicita di un nome progetto).
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:abbiamo\s+deciso(?:\s+di|\s+che)?|ho\s+deciso(?:\s+di|\s+che)?|la\s+decisione(?:\s+è|\s+e)?|scelta\s+architetturale\s*:?)\s+(.{4,})",
            re.I | re.S,
        ),
        kind="project",
        epistemic_status="stated_fact",
        title_template="Decisione",
        key_prefix="proj_decision",
        confidence=0.90,
        importance=0.85,
    ),
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:sto\s+lavorando\s+(?:a|al|alla|su)|stiamo\s+(?:costruendo|sviluppando)|sto\s+(?:creando|sviluppando|costruendo|progettando)|"
            r"il\s+mio\s+progetto(?:\s+è|\s+e)?|il\s+progetto\s+[A-Za-z0-9_\-À-ÖØ-öø-ÿ]+|progetto\s+[A-Za-z0-9_\-À-ÖØ-öø-ÿ]+)\s*(.{3,})",
            re.I | re.S,
        ),
        kind="project",
        epistemic_status="stated_fact",
        title_template="Progetto",
        key_prefix="project",
        confidence=0.86,
        importance=0.84,
    ),
    # Note temporali e scadenze.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:scadenza|entro\s+il|appuntamento|devo\s+consegnare|ricordami\s+il|domani\s+devo|dopodomani\s+devo)\s+(.{3,})",
            re.I | re.S,
        ),
        kind="temporal",
        epistemic_status="temporary",
        title_template="Evento o scadenza",
        key_prefix="temporal",
        confidence=0.84,
        importance=0.84,
    ),
    # Esperienze ed episodi personali.
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:oggi\s+ho|ieri\s+ho|stamattina\s+ho|stasera\s+ho|settimana\s+scorsa\s+ho|l['’]altro\s+giorno\s+ho|"
            r"ho\s+iniziato|ho\s+comprato|ho\s+venduto|ho\s+incontrato|sono\s+andat[oa]|ho\s+visitato|"
            r"ho\s+risolto|ho\s+scoperto|ho\s+completato|ho\s+finito|mi\s+sono\s+trasferit[oa])\s+(.{3,})",
            re.I | re.S,
        ),
        kind="episodic",
        epistemic_status="stated_fact",
        title_template="Esperienza o evento",
        key_prefix="episodic",
        confidence=0.80,
        importance=0.70,
    ),
    # Ipotesi e note temporanee (bassa stabilità, etichettate come tali).
    _ExtractionRule(
        pattern=re.compile(
            r"\b(?:ipotesi\s*:|forse\s+useremo|per\s+ora\s+|temporaneamente\s+)(.{4,})",
            re.I | re.S,
        ),
        kind="working",
        epistemic_status="hypothesis",
        title_template="Ipotesi o nota temporanea",
        key_prefix="temp",
        confidence=0.60,
        importance=0.52,
    ),
)

_PARAGRAPH_SPLIT_RE = re.compile(r"\n{2,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?;\n])\s+")
_CLAUSE_SPLIT_RE = re.compile(
    r"(?:,\s+|\s+(?:e|ma|inoltre|poi)\s+)(?=(?:"
    r"mi\s+chiamo|il\s+mio\s+nome|chiamami|vivo\s+(?:a|in)|abito\s+(?:a|in)|"
    r"vengo\s+da|sono\s+di|sono\s+nat[oa]|ho\s+\d{1,3}\s+anni|il\s+mio\s+compleanno|"
    r"lavoro\s+come|faccio\s+il|faccio\s+la|sono\s+un[a']?|studio\s+|frequento\s+|"
    r"preferisco|non\s+mi\s+piace|mi\s+piace|odio\s+|amo\s+usare|voglio\s+sempre|"
    r"rispondi\s+sempre|il\s+mio\s+[A-Za-zÀ-ÖØ-öø-ÿ ]{2,30}\s+preferito|"
    r"la\s+mia\s+[A-Za-zÀ-ÖØ-öø-ÿ ]{2,30}\s+preferita|ho\s+un(?:a)?\s+(?:cane|gatto|gatta)|"
    r"parlo\s+|ricorda(?:ti)?|non\s+dimenticare|memorizza|segnati|annota|"
    r"sto\s+lavorando|sto\s+(?:creando|sviluppando|costruendo)|il\s+mio\s+obiettivo|"
    r"abbiamo\s+deciso|ho\s+deciso|entro\s+il|scadenza|mi[oa]\s+(?:fratello|sorella|madre|padre|amic[oa]|collega|moglie|marito)"
    r")\b)",
    re.I,
)
_QUESTION_END_RE = re.compile(r"\?\s*$")
_FILLER_RE = re.compile(
    r"^\s*(?:ciao|salve|buongiorno|buonasera|buonanotte|hey|ok|okay|va\s+bene|perfetto|"
    r"grazie(?:\s+mille)?|prego|s[iì]|no|certo|esatto|capito|d['’]accordo|bene|ottimo|grande|"
    r"a\s+presto|arrivederci)[.!,\s]*$",
    re.I,
)
_PROJECT_HINT_RE = re.compile(
    r"\b(?:progetto|architettura|repository|backend|frontend|database|api|server|app|prototipo|"
    r"milestone|roadmap|modulo|pipeline|algoritmo|sensore|client)\b",
    re.I,
)


def _split_oversized_sentence(sentence: str, max_chars: int) -> list[str]:
    """Spezza una frase eccezionalmente lunga sui confini di parola senza perdere caratteri."""
    if len(sentence) <= max_chars:
        return [sentence]
    chunks: list[str] = []
    start = 0
    total = len(sentence)
    while start < total:
        end = min(total, start + max_chars)
        if end < total:
            ws = sentence.rfind(" ", start + max(1, max_chars // 2), end)
            if ws > start:
                end = ws
        piece = sentence[start:end].strip()
        if piece:
            chunks.append(piece)
        start = end
    return chunks


def segment_text_for_extraction(
    text: str,
    *,
    max_segment_chars: int = 1200,
    overlap_sentences: int = 1,
) -> list[str]:
    """Segmenta un messaggio di QUALSIASI lunghezza dall'inizio alla fine senza perdere contenuto."""
    cleaned = text.strip()
    if not cleaned:
        return []
    safe_max = max(200, max_segment_chars)
    sentences: list[str] = []
    for para in _PARAGRAPH_SPLIT_RE.split(cleaned):
        para = para.strip()
        if not para:
            continue
        for sent in _SENTENCE_SPLIT_RE.split(para):
            sent = sent.strip()
            if not sent:
                continue
            sentences.extend(_split_oversized_sentence(sent, safe_max))

    if not sentences:
        return [cleaned]

    segments: list[str] = []
    current: list[str] = []
    current_len = 0
    for sent in sentences:
        add_len = len(sent) + (1 if current else 0)
        if current and current_len + add_len > safe_max:
            segments.append(" ".join(current))
            if overlap_sentences > 0:
                tail = current[-overlap_sentences:]
                current = list(tail)
                current_len = sum(len(s) for s in current) + max(0, len(current) - 1)
            else:
                current = []
                current_len = 0
        current.append(sent)
        current_len += len(sent) + (1 if len(current) > 1 else 0)
    if current:
        segments.append(" ".join(current))
    return segments


def _build_title(base: str, detail: str) -> str:
    clean = " ".join(detail.strip(" .,;:!?").split())
    short = clean[:64].rstrip() + ("…" if len(clean) > 64 else "")
    return f"{base}: {short}" if short else base


def _is_trivial_message(text: str) -> bool:
    cleaned = text.strip()
    if len(cleaned) < 7:
        return True
    if _FILLER_RE.match(cleaned):
        return True
    lower = cleaned.lower()
    if _QUESTION_END_RE.search(cleaned) and not lower.startswith(
        ("ricorda", "memorizza", "non dimenticare", "segnati", "annota")
    ):
        return True
    return False


def _is_informative_episodic(sentence: str) -> bool:
    """Valuta se una frase dichiarativa priva di pattern espliciti merita archiviazione episodica."""
    cleaned = sentence.strip()
    if len(cleaned) < 28 or _is_trivial_message(cleaned):
        return False
    # Ignora frasi di puro comando breve senza contenuto fattuale.
    lower = cleaned.lower()
    imperative_starts = ("spiega ", "spiegami ", "scrivi ", "scrivimi ", "dimmi ", "riassumi ", "traduci ", "calcola ", "elenca ")
    if lower.startswith(imperative_starts) and len(cleaned) < 120:
        return False
    content_tokens = [t for t in tokenize_for_semantics(cleaned) if not t.startswith("__") and len(t) >= 3]
    return len(content_tokens) >= 4


def _split_clauses(sentence: str) -> list[str]:
    lower = sentence.lstrip().lower()
    if lower.startswith(("ricorda", "memorizza", "non dimenticare", "segnati", "annota", "tieni a mente")):
        return [sentence]
    parts = [p.strip(" ,") for p in _CLAUSE_SPLIT_RE.split(sentence) if p.strip(" ,")]
    return parts if parts else [sentence]


def _extract_from_sentence(
    sentence: str,
    *,
    reference_dt: datetime | None = None,
    project_id: str | None = None,
    include_episodic_fallback: bool = True,
) -> list[MemoryCandidate]:
    """Estrae tutti i ricordi pertinenti da una singola frase senza troncamenti silenziosi."""
    sentence = sentence.strip()
    if _is_trivial_message(sentence):
        return []

    # Valuta la sensibilità sull'intera frase: se contiene un segreto, blocca/etichetta tutto.
    sensitivity = detect_sensitivity(sentence)
    event_date, valid_until = extract_temporal_info(sentence, reference_dt=reference_dt)
    clauses = _split_clauses(sentence)
    extracted: list[MemoryCandidate] = []
    matched_any_rule = False

    for clause in clauses:
        if _is_trivial_message(clause):
            continue
        clause_event_date, clause_valid_until = (
            (event_date, valid_until)
            if len(clauses) == 1
            else extract_temporal_info(clause, reference_dt=reference_dt)
        )
        for rule in _RULES:
            match = rule.pattern.search(clause)
            if not match:
                continue
            matched_any_rule = True
            captured = match.group(1).strip(" .,;:!?\"'")
            min_len = 1 if rule.key_prefix == "slot:user_age" else 2
            if len(captured) < min_len:
                continue
            if rule.key_prefix == "slot:user_name" and captured.lower().split()[0] in _NON_NAME_WORDS:
                continue

            # Conserva l'intera clausola senza troncamenti a 320 caratteri.
            content = clause.strip()
            if rule.key_prefix == "pref_fav":
                subject = captured.split("preferit")[0].strip()
                key = normalize_key("slot:fav", subject or captured)
                title = _build_title(rule.title_template, captured)
            elif rule.slot_based:
                key = rule.key_prefix
                title = rule.title_template
            elif rule.key_prefix == "project":
                key = normalize_key("project", clause[:120])
                title = _build_title(rule.title_template, clause)
            else:
                key = normalize_key(rule.key_prefix, captured[:120])
                title = _build_title(rule.title_template, captured)

            tags: list[str] = [rule.kind]
            if project_id:
                tags.append(project_id)
            if clause_event_date or clause_valid_until:
                tags.append("temporale")
            if rule.polarity < 0:
                tags.append("evitare")

            extracted.append(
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
                    event_date=clause_event_date,
                    valid_until=clause_valid_until,
                    tags=tuple(tags),
                )
            )
            break

    # Fallback episodico/di progetto: cattura frasi informative in qualsiasi punto
    # di un messaggio lungo (anche alla fine di un testo di 30 frasi o 50 KB).
    if not matched_any_rule and include_episodic_fallback and _is_informative_episodic(sentence):
        is_project_note = bool(_PROJECT_HINT_RE.search(sentence))
        kind: MemoryKind = "project" if is_project_note else "episodic"
        prefix = "project_note" if is_project_note else "episodic_note"
        base_title = "Nota di progetto" if is_project_note else "Contesto conversazionale"
        tags = [kind, "auto-episodico"]
        if project_id:
            tags.append(project_id)
        if event_date or valid_until:
            tags.append("temporale")
        extracted.append(
            MemoryCandidate(
                kind=kind,
                title=_build_title(base_title, sentence),
                content=sentence,
                normalized_key=normalize_key(prefix, sentence[:160]),
                epistemic_status="stated_fact",
                confidence=0.68,
                importance=0.64 if is_project_note else 0.56,
                sensitivity=sensitivity,
                polarity=detect_polarity(sentence),
                event_date=event_date,
                valid_until=valid_until,
                tags=tuple(tags),
            )
        )

    return extracted


def extract_memory_candidates(
    user_text: str,
    *,
    reference_dt: datetime | None = None,
    project_id: str | None = None,
    include_episodic_fallback: bool = True,
    max_segment_chars: int = 1200,
) -> list[MemoryCandidate]:
    """Analizza l'INTERO messaggio utente (segmentato dall'inizio alla fine) senza limiti arbitrari."""
    if not user_text or not user_text.strip():
        return []
    # Salta la sola estrazione se l'intero messaggio è una breve domanda di richiamo.
    if len(user_text.strip()) < 260 and (
        detect_recall_query(user_text) or detect_conversation_recall_query(user_text)
    ):
        return []

    candidates: list[MemoryCandidate] = []
    seen_fingerprints: set[tuple[str, str]] = set()
    segments = segment_text_for_extraction(user_text, max_segment_chars=max_segment_chars, overlap_sentences=0)

    for segment in segments:
        for sentence in _SENTENCE_SPLIT_RE.split(segment):
            for cand in _extract_from_sentence(
                sentence,
                reference_dt=reference_dt,
                project_id=project_id,
                include_episodic_fallback=include_episodic_fallback,
            ):
                # Per slot univoci (es. città cambiata dentro lo stesso messaggio) manteniamo l'ultima
                # dichiarazione sostituendo eventualmente la precedente; per tutto il resto deduplica
                # solo coppie identiche (chiave, contenuto normalizzato).
                norm_content = " ".join(cand.content.lower().split())
                fp = (cand.normalized_key, norm_content)
                if fp in seen_fingerprints:
                    continue
                seen_fingerprints.add(fp)
                candidates.append(cand)

    return candidates


def detect_polarity(text: str) -> int:
    lower = strip_accents(text.lower())
    negative_markers = ("non mi piace", "odio", "preferisco evitare", "evita ", "non voglio", "non uso")
    return -1 if any(marker in lower for marker in negative_markers) else 1
