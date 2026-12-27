"""Definizione dei 7 agenti specializzati di JARVIS v0.4.0 (F5).

Nota di sicurezza: ``allowed_tools`` e ``max_risk_ceiling`` sono limiti
**rigidi lato backend**. Nessun agente può invocare tool fuori dalla propria
allowlist né concedere permessi a se stesso o ad altri agenti.
"""

from __future__ import annotations

from app.agents.base import AgentSpec

SPECIALIST_AGENTS: tuple[AgentSpec, ...] = (
    AgentSpec(
        id="personal_assistant",
        name="Assistente Personale",
        role="Coordinamento & Dialogo",
        description="Gestisce richieste quotidiane, riepiloghi, contesto personale e delega verso gli altri specialisti.",
        allowed_tools=("memory.read", "memory.write", "system.read", "fs.list", "fs.read"),
        routing_hint="general",
        max_risk_ceiling="medium",
        capabilities=("riepiloghi", "coordinamento", "contesto_personale"),
    ),
    AgentSpec(
        id="research",
        name="Agente Ricerca",
        role="Ricerca Locale & Web",
        description="Raccoglie informazioni da file locali e sorgenti web controllate, mantenendo citazioni e taint tracking.",
        allowed_tools=("fs.search", "fs.read", "memory.read", "web.search", "web.fetch", "browser.navigate"),
        routing_hint="analysis",
        max_risk_ceiling="medium",
        handles_external_data=True,
        capabilities=("ricerca_documentale", "citazioni", "taint_tracking"),
    ),
    AgentSpec(
        id="coding",
        name="Agente Sviluppo",
        role="Codice, Build & Git",
        description="Analizza repository autorizzati, controlla diff/stato git, esegue test/build e prepara modifiche verificabili.",
        allowed_tools=("dev.inspect", "dev.git_status", "dev.git_diff", "dev.build", "dev.git_commit", "fs.list", "fs.read", "fs.search", "fs.write"),
        routing_hint="coding",
        max_risk_ceiling="medium",
        capabilities=("ispezione_repo", "test_build", "git_locale"),
    ),
    AgentSpec(
        id="system",
        name="Agente Sistema",
        role="OS, Processi & Filesystem",
        description="Monitora hardware/processi e gestisce operazioni filesystem o PowerShell sempre mediate da Permission Manager.",
        allowed_tools=(
            "system.read",
            "system.process_list",
            "system.process_kill",
            "fs.list",
            "fs.read",
            "fs.search",
            "fs.mkdir",
            "fs.write",
            "fs.copy",
            "fs.move",
            "fs.rename",
            "fs.delete",
            "os.open_app",
            "os.powershell",
            "os.ui_automation",
        ),
        routing_hint="fast",
        max_risk_ceiling="high",
        capabilities=("telemetria", "processi", "filesystem", "windows_ops"),
    ),
    AgentSpec(
        id="planning",
        name="Agente Pianificazione",
        role="Scomposizione & DAG",
        description="Trasforma obiettivi complessi in piani sequenziali/DAG con dipendenze, stime e criteri di verifica.",
        allowed_tools=("memory.read", "fs.list", "dev.inspect", "system.read"),
        routing_hint="reasoning",
        max_risk_ceiling="low",
        capabilities=("pianificazione", "dipendenze", "budgeting"),
    ),
    AgentSpec(
        id="memory",
        name="Agente Memoria",
        role="Archivio & Conoscenza Personale",
        description="Interroga e consolida la memoria personale locale rispettando sensibilità, stato epistemico e privacy.",
        allowed_tools=("memory.read", "memory.write", "memory.delete"),
        routing_hint="fast",
        max_risk_ceiling="medium",
        capabilities=("ricerca_semantica", "consolidamento", "privacy"),
    ),
    AgentSpec(
        id="verification",
        name="Agente Verifica",
        role="Controllo Qualità & Sicurezza",
        description="Verifica gli output degli altri agenti, controlla integrità, taint e assenza di passaggi falliti prima della chiusura.",
        allowed_tools=("system.read", "fs.read", "dev.git_status", "dev.git_diff", "memory.read"),
        routing_hint="reasoning",
        max_risk_ceiling="low",
        capabilities=("verifica_output", "controllo_taint", "qa_finale"),
    ),
)


def build_specialist_registry() -> dict[str, AgentSpec]:
    return {agent.id: agent for agent in SPECIALIST_AGENTS}
