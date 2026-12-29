"""Motore deterministico di selezione automatica degli specialisti e verifica evidenze (JARVIS v0.4.3).

Principi:
- Seleziona il **numero minimo** di specialisti necessario per l'obiettivo dell'utente.
- Per richieste semplici evita di attivare inutilmente un team completo.
- Per richieste complesse individua i passaggi indipendenti eseguibili in parallelo.
- La verifica controlla sempre evidenze reali nei risultati degli step upstream:
  non dichiara mai ``verified`` un esito privo di evidenze o contenente errori.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from app.agents.base import StrategyDecision

_MEMORY_RE = re.compile(
    r"\b(?:ricordi|ricorda|memoria|memory|preferenz|decision[ei]\s+precedent|vincol[oi]|autopia|progetto\s+salvato|cosa\s+sai\s+di\s+me)\b",
    re.IGNORECASE,
)
_RESEARCH_RE = re.compile(
    r"\b(?:cerca|ricerca|confronta|documentazione|fonti|notizie|news|online|sul\s+web|google|internet|report|analizza\s+(?:aziende|prodotti|tecnologie|gpu))\b",
    re.IGNORECASE,
)
_CODING_RE = re.compile(
    r"\b(?:codice|repository|repo|bug|fix|correggi|sviluppa|funzionalità|funzionalita|implementa|test|build|compila|diff|git|refactor|debug|python|typescript|react)\b",
    re.IGNORECASE,
)
_SYSTEM_RE = re.compile(
    r"\b(?:apri|avvia|chiudi|windows|processi|ram|cpu|gpu|vram|pc|desktop|cartella|duplicati|organizza|finestre|app\s+installate|powershell|spotify|chrome|discord|steam|musica|pausa|volume|schermo)\b",
    re.IGNORECASE,
)
_PLANNING_RE = re.compile(
    r"\b(?:pianifica|piano|strategia|architettura|progetta|organizza\s+un|confronta.+prepara|sviluppa.+nuova|analizza.+correggi)\b",
    re.IGNORECASE,
)

# Tool che modificano lo stato condiviso e NON devono mai essere parallelizzati tra loro.
MUTATING_SERIAL_TOOLS: frozenset[str] = frozenset(
    {
        "fs.write",
        "fs.mkdir",
        "fs.copy",
        "fs.move",
        "fs.rename",
        "fs.organize",
        "fs.delete",
        "os.open_app",
        "os.app_action",
        "os.close_app",
        "os.powershell",
        "os.ui_automation",
        "os.input_control",
        "os.clipboard",
        "system.process_kill",
        "dev.build",
        "dev.git_commit",
        "memory.write",
        "memory.delete",
    }
)


def _step(
    *,
    seq: int,
    agent_id: str,
    description: str,
    tool_name: str | None = None,
    args: dict[str, Any] | None = None,
    depends_on: list[str] | None = None,
    idempotent: bool = True,
    max_retries: int = 1,
    reasoning_note: str = "",
) -> dict[str, Any]:
    return {
        "id": str(uuid.uuid4()),
        "seq": seq,
        "agent_id": agent_id,
        "description": description[:600],
        "tool_name": tool_name,
        "args": dict(args or {}),
        "depends_on": list(depends_on or []),
        "idempotent": idempotent,
        "max_retries": max_retries,
        "reasoning_note": reasoning_note[:500],
    }


def select_specialist_strategy(goal: str, *, origin: str = "user") -> StrategyDecision:
    """Seleziona autonomamente il team minimo e costruisce un DAG eseguibile."""
    clean_goal = goal.strip()
    low = clean_goal.lower()

    needs_memory = bool(_MEMORY_RE.search(clean_goal))
    needs_research = bool(_RESEARCH_RE.search(clean_goal))
    needs_coding = bool(_CODING_RE.search(clean_goal))
    needs_system = bool(_SYSTEM_RE.search(clean_goal))
    explicit_planning = bool(_PLANNING_RE.search(clean_goal))

    domain_count = sum([needs_memory, needs_research, needs_coding, needs_system])
    is_complex = explicit_planning or domain_count >= 2 or len(clean_goal) > 220

    # Caso 1: Richiesta semplice senza domini specialistici -> solo Personal Assistant (nessun team inutile).
    if domain_count == 0 and not explicit_planning:
        s1 = _step(
            seq=1,
            agent_id="personal_assistant",
            description=f"Gestione diretta richiesta utente: {clean_goal[:140]}",
            tool_name=None,
            reasoning_note="Richiesta semplice: nessun altro specialista necessario.",
        )
        return StrategyDecision(
            mode="direct",
            selected_agents=("personal_assistant",),
            reason="Richiesta semplice gestibile direttamente dal Personal Assistant Agent senza attivare team inutili.",
            parallel_groups=(),
            requires_verification=False,
            estimated_risk="low",
            steps=[s1],
        )

    # Caso 2: Solo memoria personale (Scenario A: «che cosa ricordi del progetto Autopia?»).
    if needs_memory and domain_count == 1 and not explicit_planning:
        s1 = _step(
            seq=1,
            agent_id="memory",
            description="Recupero ricordi e decisioni pertinenti dalla memoria personale locale",
            tool_name="memory.read",
            args={"query": clean_goal[:180], "limit": 8},
            reasoning_note="Richiesta personale focalizzata sul database di memoria locale.",
        )
        s2 = _step(
            seq=2,
            agent_id="personal_assistant",
            description="Sintesi risposta basata esclusivamente sui ricordi recuperati",
            tool_name=None,
            depends_on=[s1["id"]],
            reasoning_note="Consegna chiara all'utente distinguendo fatti da ipotesi.",
        )
        return StrategyDecision(
            mode="single_specialist",
            selected_agents=("memory", "personal_assistant"),
            reason="Attivato solo Memory Agent (+ Personal Assistant per sintesi) per recuperare il contesto personale.",
            parallel_groups=(),
            requires_verification=False,
            estimated_risk="low",
            steps=[s1, s2],
        )

    # Caso 3: Solo controllo Windows/OS semplice (Scenario D).
    if needs_system and domain_count == 1 and not explicit_planning:
        steps: list[dict[str, Any]] = []
        seq = 1
        if any(k in low for k in ("finestre", "applicazioni sono aperte", "app aperte", "esecuzione")):
            steps.append(
                _step(
                    seq=seq,
                    agent_id="system",
                    description="Controllo finestre e applicazioni attualmente aperte su Windows",
                    tool_name="os.list_windows",
                    args={"limit": 30},
                    reasoning_note="Lettura read-only LOW delle finestre attive.",
                )
            )
            seq += 1
        elif any(k in low for k in ("process", "ram", "cpu", "gpu", "vram", "hardware")):
            steps.append(
                _step(
                    seq=seq,
                    agent_id="system",
                    description="Lettura telemetria hardware reale (CPU, RAM, GPU/VRAM)",
                    tool_name="system.read",
                    args={},
                    reasoning_note="Diagnostica reale senza dati simulati.",
                )
            )
            seq += 1
        elif any(k in low for k in ("app installate", "quali app", "quali applicazioni")):
            steps.append(
                _step(
                    seq=seq,
                    agent_id="system",
                    description="Elenco applicazioni installate rilevate dal Windows App Launcher",
                    tool_name="os.list_apps",
                    args={"limit": 50},
                    reasoning_note="Discovery dinamico app locali.",
                )
            )
            seq += 1
        elif any(k in low for k in ("schermo", "finestra attiva")):
            steps.append(
                _step(
                    seq=seq,
                    agent_id="system",
                    description="Lettura finestra attiva e contesto schermo locale",
                    tool_name="os.screen_read",
                    args={},
                    reasoning_note="Screen understanding locale read-only LOW.",
                )
            )
            seq += 1
        else:
            steps.append(
                _step(
                    seq=seq,
                    agent_id="system",
                    description=f"Verifica stato sistema e preparazione azione Windows: {clean_goal[:120]}",
                    tool_name="system.read",
                    args={},
                    reasoning_note="Controllo stato OS prima dell'esecuzione autorizzata.",
                )
            )
            seq += 1
        steps.append(
            _step(
                seq=seq,
                agent_id="personal_assistant",
                description="Presentazione esito operativo reale all'utente",
                tool_name=None,
                depends_on=[s["id"] for s in steps],
                reasoning_note="Sintesi finale trasparente.",
            )
        )
        return StrategyDecision(
            mode="single_specialist",
            selected_agents=("system", "personal_assistant"),
            reason="Richiesta operativa Windows: attivato System Agent con controllo di sicurezza backend.",
            parallel_groups=(),
            requires_verification=False,
            estimated_risk="medium" if any(k in low for k in ("apri", "avvia", "organizza", "crea")) else "low",
            steps=steps,
        )

    # Caso 4+: Team multi-specialista o piano completo con esecuzione parallela dei rami indipendenti.
    steps = []
    selected: list[str] = []
    parallel_groups: list[tuple[str, ...]] = []
    seq = 1
    root_dep: list[str] = []

    if is_complex or needs_research or needs_coding:
        plan_step = _step(
            seq=seq,
            agent_id="planning",
            description=f"Scomposizione obiettivo e verifica risorse locali: {clean_goal[:140]}",
            tool_name="system.read",
            args={},
            reasoning_note="Planning Agent crea dipendenze, priorità e budget risorse.",
        )
        steps.append(plan_step)
        selected.append("planning")
        root_dep = [plan_step["id"]]
        seq += 1

    # Ramo parallelo di raccolta (tutti dipendono solo dal piano, nessuna mutazione condivisa!)
    parallel_ids: list[str] = []
    parallel_agents: list[str] = []

    if needs_memory:
        mem_step = _step(
            seq=seq,
            agent_id="memory",
            description="Recupero vincoli, preferenze e decisioni precedenti pertinenti",
            tool_name="memory.read",
            args={"query": clean_goal[:180], "limit": 8},
            depends_on=root_dep,
            reasoning_note="Contesto personale minimo per gli specialisti.",
        )
        steps.append(mem_step)
        parallel_ids.append(mem_step["id"])
        parallel_agents.append("memory")
        if "memory" not in selected:
            selected.append("memory")
        seq += 1

    if needs_research:
        res_step = _step(
            seq=seq,
            agent_id="research",
            description=f"Raccolta fonti e analisi informazioni (taint tracked): {clean_goal[:130]}",
            tool_name="web.search",
            args={"query": clean_goal[:180], "limit": 6},
            depends_on=root_dep,
            reasoning_note="Ricerca esterna controllata (Internet deve essere autorizzato).",
        )
        steps.append(res_step)
        parallel_ids.append(res_step["id"])
        parallel_agents.append("research")
        if "research" not in selected:
            selected.append("research")
        seq += 1

    if needs_coding:
        code_step = _step(
            seq=seq,
            agent_id="coding",
            description="Ispezione repository autorizzato e stato git locale",
            tool_name="dev.git_status",
            args={},
            depends_on=root_dep,
            reasoning_note="Analisi codice read-only prima di eventuali modifiche.",
        )
        steps.append(code_step)
        parallel_ids.append(code_step["id"])
        parallel_agents.append("coding")
        if "coding" not in selected:
            selected.append("coding")
        seq += 1

    if needs_system:
        sys_step = _step(
            seq=seq,
            agent_id="system",
            description="Raccolta stato operativo e processi Windows rilevanti",
            tool_name="system.process_list",
            args={"limit": 15},
            depends_on=root_dep,
            reasoning_note="Contesto OS reale parallelo alla ricerca/analisi.",
        )
        steps.append(sys_step)
        parallel_ids.append(sys_step["id"])
        parallel_agents.append("system")
        if "system" not in selected:
            selected.append("system")
        seq += 1

    if len(parallel_agents) >= 2:
        parallel_groups.append(tuple(parallel_agents))

    # Verification Agent controlla evidenze reali di tutti i rami paralleli.
    ver_step = _step(
        seq=seq,
        agent_id="verification",
        description="Verifica qualità, evidenze reali, errori e propagazione taint prima della sintesi",
        tool_name=None,
        depends_on=parallel_ids or root_dep,
        reasoning_note="Controllo qualitativo obbligatorio sui risultati multi-specialista.",
    )
    steps.append(ver_step)
    if "verification" not in selected:
        selected.append("verification")
    seq += 1

    # Personal Assistant sintetizza il risultato verificato per l'utente.
    final_step = _step(
        seq=seq,
        agent_id="personal_assistant",
        description="Sintesi finale verificata e trasparente per l'utente",
        tool_name=None,
        depends_on=[ver_step["id"]],
        reasoning_note="Unico interlocutore: integra solo esiti verificati.",
    )
    steps.append(final_step)
    if "personal_assistant" not in selected:
        selected.append("personal_assistant")

    mode = "full_plan" if (explicit_planning or domain_count >= 3) else "multi_specialist"
    risk = "medium" if (needs_coding or needs_research or needs_system) else "low"
    _ = origin
    return StrategyDecision(
        mode=mode,
        selected_agents=tuple(selected),
        reason=(
            f"Orchestrazione {mode}: coinvolti {len(selected)} specialisti "
            + (f"(gruppo parallelo: {', '.join(parallel_agents)}) " if len(parallel_agents) >= 2 else "")
            + "con verifica finale obbligatoria."
        ),
        parallel_groups=tuple(parallel_groups),
        requires_verification=True,
        estimated_risk=risk,  # type: ignore[arg-type]
        steps=steps,
    )


def verify_upstream_evidence(upstream_steps: list[dict[str, Any]]) -> dict[str, Any]:
    """Valuta oggettivamente gli esiti degli step upstream senza fidarsi di dichiarazioni vuote."""
    if not upstream_steps:
        return {
            "status": "unverified",
            "ok": False,
            "summary": "Nessuno step upstream con evidenze da verificare.",
            "issues": ["missing_upstream_evidence"],
            "correction_target": None,
        }

    issues: list[str] = []
    failed_targets: list[str] = []
    tainted_count = 0

    for st in upstream_steps:
        status = str(st.get("status") or "").lower()
        ver_status = str(st.get("verification_status") or "").lower()
        summary = str(st.get("output_summary") or "").strip()
        err = str(st.get("error") or "").strip()
        if st.get("tainted"):
            tainted_count += 1
        if status in {"failed", "stale_context", "partially_completed"}:
            issues.append(f"Step {st.get('seq')} ({st.get('agent_id')}) {status}: {err or summary or 'verifica non superata'}")
            failed_targets.append(str(st.get("id") or ""))
        elif ver_status in {"stale_context", "partially_completed", "failed"}:
            issues.append(f"Step {st.get('seq')} ({st.get('agent_id')}) verifica={ver_status}: {err or summary or 'non confermato'}")
            failed_targets.append(str(st.get("id") or ""))
        elif status == "completed" and st.get("tool_name") and not summary:
            issues.append(f"Step {st.get('seq')} ({st.get('agent_id')}) privo di evidenze/output verificabile.")
            failed_targets.append(str(st.get("id") or ""))

    if issues:
        return {
            "status": "needs_correction",
            "ok": False,
            "summary": f"Verifica ha rilevato {len(issues)} criticità: " + "; ".join(issues[:3]),
            "issues": issues,
            "correction_target": failed_targets[0] if failed_targets else None,
            "tainted_steps": tainted_count,
        }

    return {
        "status": "verified",
        "ok": True,
        "summary": (
            f"Verificati {len(upstream_steps)} step con evidenze reali"
            + (f" ({tainted_count} con dati esterni taint-tracked)." if tainted_count else ".")
        ),
        "issues": [],
        "correction_target": None,
        "tainted_steps": tainted_count,
    }
