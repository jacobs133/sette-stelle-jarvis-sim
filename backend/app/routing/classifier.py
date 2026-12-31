"""Classificatore locale leggero (euristico + scoring, italiano e inglese).

Esegue in meno di 1 ms senza chiamare alcun LLM secondario, preservando
il vantaggio prestazionale della selezione verso modelli rapidi.
"""

from __future__ import annotations

import re

from app.routing.base import InputMode, TaskCategory, TaskClassification

_CODE_FENCE_RE = re.compile(r"```[\s\S]*?```")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")

_CODE_KEYWORDS = re.compile(
    r"\b(python|typescript|javascript|rust|java|kotlin|swift|c\+\+|csharp|golang|sql|"
    r"html|css|react|vite|fastapi|pydantic|tauri|docker|kubernetes|git|regex|api|json|"
    r"function|def |class |import |export |const |async |await |struct |impl |select |where |"
    r"funzione|classe|script|codice|algoritmo|compila|compilazione|endpoint|repository|"
    r"scrivi un|implementa|crea un script|genera codice|sviluppa)\b",
    re.IGNORECASE,
)

_CODE_ANALYSIS_KEYWORDS = re.compile(
    r"\b(bug|errore|error|exception|traceback|stack\s*trace|debug|debugging|fix|risolvi|"
    r"refactor|refactoring|ottimizza|ottimizzazione|review|revisione|code\s*review|"
    r"analizza questo codice|spiega questo codice|perch[eé] non funziona|"
    r"crash|memory leak|typeerror|valueerror|syntaxerror|nullpointer|regression)\b",
    re.IGNORECASE,
)

_MATH_KEYWORDS = re.compile(
    r"\b(equazione|equazioni|derivata|integrale|matrice|matrici|vettore|vettori|"
    r"probabilit[àa]|statistica|teorema|dimostra|dimostrazione|logaritmo|polinomio|"
    r"calcola|calcolo|somma|prodotto|percentuale|media|varianza|deviazione standard|"
    r"solve|integral|derivative|matrix|theorem|proof|probability|equation|algebra|calculus)\b",
    re.IGNORECASE,
)

_MATH_SYMBOL_RE = re.compile(r"([=+\-*/^√∫∑π]|\d+\s*[xXyYzZ]\b)")

_SUMMARIZATION_KEYWORDS = re.compile(
    r"\b(riassumi|riassunto|sintetizza|sintesi|in breve|punti chiave|tldr|tl;dr|"
    r"estrai i punti|schematizza|summarize|summary|recap|key points|digest)\b",
    re.IGNORECASE,
)

_MEMORY_KEYWORDS = re.compile(
    r"\b(ti ricordi|ricordi|cosa sai di me|cosa ricordi|cosa ti ho detto|"
    r"qual [eè] il mio|qual [eè] la mia|quali sono i miei|quali sono le mie|"
    r"preferisco|il mio progetto|i miei obiettivi|mia memoria|nel mio profilo|"
    r"remember|what do you know about me|my preference|previously)\b",
    re.IGNORECASE,
)

_CREATIVE_KEYWORDS = re.compile(
    r"\b(scrivi una storia|racconto|poesia|romanzo|dialogo creativo|brainstorming|"
    r"slogan|copy|email formale|lettera|presentazione|discorso|post linkedin|"
    r"articolo|script video|trama|personaggio|inventa|crea una metafora|"
    r"story|poem|creative|essay|draft an email|write a post|pitch)\b",
    re.IGNORECASE,
)

_REASONING_KEYWORDS = re.compile(
    r"\b(analizza in profondit[àa]|confronta|pro e contro|compromessi|trade-?off|"
    r"strategia|valuta|ragiona|passo dopo passo|step by step|perch[eé]|causa|"
    r"conseguenze|implicazioni|scenario|ipotesi|decisione|giustifica|spiega nel dettaglio|"
    r"compare|evaluate|reason|analyze deeply|why would|pros and cons|architecture decision)\b",
    re.IGNORECASE,
)

_TECHNICAL_KEYWORDS = re.compile(
    r"\b(architettura|infrastruttura|rete|sicurezza|crittografia|database|indice|"
    r"latenza|throughput|scalabilit[àa]|pipeline|ci/cd|github actions|gpu|vram|cpu|ram|"
    r"ssd|nvme|windows 11|linux|processo|thread|concorrenza|protocollo|http|tls|oauth|"
    r"benchmark|profiling|sistema operativo|driver|firmware|hardware|kernel|virtualizzazione)\b",
    re.IGNORECASE,
)

_MULTISTEP_KEYWORDS = re.compile(
    r"\b(piano completo|pianifica|roadmap|fasi|prima .* poi|passo 1|step 1|"
    r"progetta e implementa|checklist|workflow|procedura completa|dall'inizio alla fine|"
    r"elenco numerato|guida completa|configura tutto|migra|migrazione|step-by-step|end-to-end|"
    r"passo dopo passo|inoltre.*poi|infine|e poi|dopo aver|recupera|riprova con|"
    r"alternativa|automatizza|organizza e|verifica che)\b",
    re.IGNORECASE,
)

_NUMBERED_STEPS_RE = re.compile(r"(?:^|\s)\d+[.)]\s+\S+")

_GREETING_RE = re.compile(
    r"^\s*(ciao|salve|hey|ehi|buongiorno|buonasera|buonanotte|come stai|tutto bene|"
    r"grazie|perfetto|ok|va bene|ottimo|grande|capito|hello|hi|thanks|good morning|"
    r"good evening|yes|no|s[ìi]|chi sei|come ti chiami|che ore sono)\s*[!?.]*\s*$",
    re.IGNORECASE,
)

_GENERAL_KNOWLEDGE_RE = re.compile(
    r"\b(cos'[eè]|cosa significa|chi [eè]|quando [eè]|dove si trova|definisci|"
    r"storia di|in che anno|capitale|quanti|quanto dista|differenza tra|"
    r"what is|who is|when did|where is|define|how many)\b",
    re.IGNORECASE,
)

# Riconoscimento semantico ampio per richieste visive naturali (IT/EN).
_VISION_INTENT_RE = re.compile(
    r"\b("
    r"cosa\s+(?:sto|stiamo|c'[eè]|vedi|appare|compare)\s+(?:guardando|vedendo|sullo?\s+schermo|qui|ora)|"
    r"(?:guarda|osserva|vedi|leggi|analizza|descrivi|descrivimi|controlla|verifica)\s+"
    r"(?:lo\s+schermo|la\s+schermata|questa\s+finestra|la\s+finestra|cosa\s+sta\s+succedendo|"
    r"cosa\s+c'[eè]|cosa\s+compare|cosa\s+appare|l'errore|questo\s+errore|questo\s+messaggio|"
    r"questo\s+pulsante|questo\s+bottone|questo\s+tasto|questo\s+elemento|questo\s+campo|"
    r"questa\s+icona|questo\s+popup|questo\s+avviso|questa\s+dialog|qui|a\s+schermo|il\s+desktop)|"
    r"(?:che|quale)\s+(?:errore|messaggio|finestra|schermata|popup|dialog|avviso)\s+"
    r"(?:[eè]\s+compars[oa]|compare|vedi|c'[eè]|appare|mi\s+[eè]\s+uscit[oa])|"
    r"dove\s+(?:devo|dovrei|posso)\s+cliccare|"
    r"cos'[eè]\s+(?:questo|questa)\s+(?:errore|finestra|schermata|pulsante|bottone|icona|avviso|popup)|"
    r"(?:cosa\s+vedi|dimmi\s+cosa\s+vedi|look\s+at\s+(?:the|my)\s+screen|what(?:'s| is)\s+on\s+(?:the|my)\s+screen|"
    r"describe\s+this\s+window|where\s+should\s+i\s+click|what\s+error\s+(?:is\s+this|appeared))"
    r")\b",
    re.IGNORECASE,
)


def detect_vision_intent(message: str) -> bool:
    """Riconosce se una richiesta naturale richiede osservazione visiva dello schermo."""
    text = (message or "").strip()
    if not text:
        return False
    return bool(_VISION_INTENT_RE.search(text))


def classify_task(
    message: str,
    *,
    history_chars: int = 0,
    memory_items_count: int = 0,
    is_memory_recall_query: bool = False,
    input_mode: InputMode = "text",
) -> TaskClassification:
    """Classifica la richiesta utente in una delle 11 categorie supportate."""
    text = (message or "").strip()
    total_context = history_chars + len(text)
    scores: dict[TaskCategory, float] = {
        "simple_conversation": 0.0,
        "general_knowledge": 0.0,
        "complex_reasoning": 0.0,
        "mathematics": 0.0,
        "programming": 0.0,
        "code_analysis": 0.0,
        "summarization": 0.0,
        "memory_recall": 0.0,
        "creative_writing": 0.0,
        "technical_analysis": 0.0,
        "multistep_tasks": 0.0,
    }
    signals: list[str] = []

    has_code_fence = bool(_CODE_FENCE_RE.search(text))
    has_inline_code = bool(_INLINE_CODE_RE.search(text))
    code_hits = len(_CODE_KEYWORDS.findall(text))
    code_analysis_hits = len(_CODE_ANALYSIS_KEYWORDS.findall(text))
    math_hits = len(_MATH_KEYWORDS.findall(text))
    math_sym_hits = len(_MATH_SYMBOL_RE.findall(text))
    sum_hits = len(_SUMMARIZATION_KEYWORDS.findall(text))
    mem_hits = len(_MEMORY_KEYWORDS.findall(text))
    creative_hits = len(_CREATIVE_KEYWORDS.findall(text))
    reason_hits = len(_REASONING_KEYWORDS.findall(text))
    tech_hits = len(_TECHNICAL_KEYWORDS.findall(text))
    multi_hits = len(_MULTISTEP_KEYWORDS.findall(text))
    general_hits = len(_GENERAL_KNOWLEDGE_RE.findall(text))
    line_breaks = text.count("\n")
    word_count = len(text.split())

    if _GREETING_RE.match(text) and not has_code_fence:
        scores["simple_conversation"] += 3.5
        signals.append("saluto_o_risposta_breve")

    if is_memory_recall_query or mem_hits > 0:
        scores["memory_recall"] += (2.4 if is_memory_recall_query else 0.0) + min(2.4, mem_hits * 1.3)
        signals.append("richiamo_memoria")

    if sum_hits > 0:
        scores["summarization"] += 2.2 + min(1.5, sum_hits * 0.6)
        if word_count > 60 or total_context > 1500:
            scores["summarization"] += 0.8
        signals.append("richiesta_riassunto")

    if code_analysis_hits > 0 and (has_code_fence or has_inline_code or code_hits > 0):
        # Analisi/debug di codice esistente ha priorità rispetto alla generazione generica.
        scores["code_analysis"] += 3.2 + min(2.0, code_analysis_hits * 0.8) + (1.2 if has_code_fence else 0.0)
        signals.append("analisi_o_debug_codice")
    elif code_analysis_hits > 0:
        scores["code_analysis"] += 1.1 + min(1.2, code_analysis_hits * 0.5)

    if code_hits > 0 or has_code_fence or has_inline_code:
        scores["programming"] += (
            (1.5 if has_code_fence else 0.0)
            + (0.7 if has_inline_code else 0.0)
            + min(2.6, code_hits * 0.9)
        )
        signals.append("programmazione")

    if math_hits > 0 or (math_sym_hits >= 2 and any(ch.isdigit() for ch in text)):
        scores["mathematics"] += min(3.2, math_hits * 1.3) + (1.2 if math_sym_hits >= 2 else 0.0)
        signals.append("matematica")

    if creative_hits > 0:
        scores["creative_writing"] += 2.1 + min(1.6, creative_hits * 0.7)
        signals.append("scrittura_creativa")

    if tech_hits > 0:
        scores["technical_analysis"] += 1.6 + min(2.2, tech_hits * 0.8)
        signals.append("analisi_tecnica")

    numbered_steps = len(_NUMBERED_STEPS_RE.findall(text))
    if multi_hits > 0 or numbered_steps >= 2 or line_breaks >= 4 or (text.count("?") >= 2 and word_count >= 25):
        scores["multistep_tasks"] += (
            min(3.0, multi_hits * 1.2)
            + (min(3.2, 1.4 + numbered_steps * 0.7) if numbered_steps >= 2 else 0.0)
            + (0.9 if line_breaks >= 4 else 0.0)
        )
        if text.count("?") >= 2 and word_count >= 25:
            scores["multistep_tasks"] += 0.9
        signals.append("attivita_multistep")

    if reason_hits > 0:
        scores["complex_reasoning"] += 1.5 + min(2.5, reason_hits * 0.9)
        signals.append("ragionamento_approfondito")

    if general_hits > 0 and max(scores["programming"], scores["mathematics"], scores["code_analysis"]) < 1.5:
        scores["general_knowledge"] += 1.4 + min(1.2, general_hits * 0.5)
        signals.append("conoscenza_generale")

    # Fallback se nessun pattern forte è emerso.
    top_category = max(scores, key=lambda cat: scores[cat])
    top_score = scores[top_category]
    if top_score < 0.8:
        if word_count <= 10:
            top_category = "simple_conversation"
            signals.append("messaggio_breve")
        else:
            top_category = "general_knowledge"
            signals.append("richiesta_generica")
        top_score = 0.8

    requires_code = top_category in {"programming", "code_analysis"} or (
        has_code_fence or scores["programming"] >= 1.8 or scores["code_analysis"] >= 1.8
    )
    requires_reasoning = (
        top_category
        in {"complex_reasoning", "mathematics", "technical_analysis", "multistep_tasks", "code_analysis"}
        or reason_hits >= 1
        or total_context >= 6000
    )

    # Calcolo complessità continua [0.0, 1.0].
    complexity = 0.15
    if top_category == "simple_conversation":
        complexity = 0.12
    elif top_category == "memory_recall":
        complexity = 0.35 + (0.15 if memory_items_count >= 4 else 0.0)
    elif top_category == "general_knowledge":
        complexity = 0.28 + min(0.22, word_count / 120.0)
    elif top_category == "summarization":
        complexity = 0.40 + min(0.30, total_context / 16000.0)
    elif top_category == "creative_writing":
        complexity = 0.48 + min(0.25, word_count / 140.0)
    elif top_category in {"programming", "technical_analysis"}:
        complexity = 0.62 + min(0.28, (code_hits + tech_hits + line_breaks) / 14.0)
    elif top_category in {"code_analysis", "mathematics"}:
        complexity = 0.72 + min(0.23, (code_analysis_hits + math_hits + line_breaks) / 12.0)
    elif top_category in {"complex_reasoning", "multistep_tasks"}:
        complexity = 0.78 + min(0.20, (reason_hits + multi_hits + word_count / 40.0) / 10.0)

    if total_context >= 12000:
        complexity += 0.12
        signals.append("contesto_lungo")
    elif total_context >= 4000:
        complexity += 0.06
    if input_mode == "voice":
        signals.append("input_vocale")
    if memory_items_count > 0:
        signals.append(f"memoria:{memory_items_count}")

    requires_vision = detect_vision_intent(text)
    if requires_vision:
        signals.append("richiesta_visiva")
    complexity = round(max(0.0, min(1.0, complexity)), 3)
    confidence = round(max(0.35, min(0.98, top_score / 3.8)), 3)

    return TaskClassification(
        category=top_category,
        complexity=complexity,
        requires_reasoning=requires_reasoning,
        requires_code=requires_code,
        context_chars=total_context,
        input_mode=input_mode,
        memory_items_count=memory_items_count,
        confidence=confidence,
        signals=tuple(signals[:6]),
        requires_vision=requires_vision,
    )
