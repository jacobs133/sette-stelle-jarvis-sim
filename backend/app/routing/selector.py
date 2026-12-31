"""Motore di scoring e selezione dinamica dei modelli locali."""

from __future__ import annotations

import time

from app.routing.base import (
    HardwareSnapshot,
    ModelCandidateScore,
    ModelProfile,
    RouterConfig,
    RoutingDecision,
    TASK_CATEGORY_LABELS,
    TaskClassification,
)


def _names_match(a: str, b: str) -> bool:
    left = a.strip()
    right = b.strip()
    if left == right:
        return True
    if ":" not in left and f"{left}:latest" == right:
        return True
    if ":" not in right and left == f"{right}:latest":
        return True
    return False


def _task_fit_score(model: ModelProfile, task: TaskClassification) -> float:
    caps = set(model.capabilities)
    cat = task.category

    if cat == "simple_conversation":
        return 0.55 + 0.45 * model.speed_tier
    if cat == "general_knowledge":
        return 0.35 + 0.40 * model.quality_tier + 0.25 * model.speed_tier
    if cat == "summarization":
        return 0.35 + 0.45 * model.quality_tier + 0.20 * model.speed_tier
    if cat == "memory_recall":
        return 0.35 + 0.45 * model.quality_tier + 0.20 * model.reasoning_tier
    if cat == "creative_writing":
        bonus = 0.12 if "writing" in caps else 0.0
        return min(1.0, 0.30 + 0.55 * model.quality_tier + 0.10 * model.reasoning_tier + bonus)
    if cat == "programming":
        return min(1.0, 0.80 * model.coding_tier + 0.12 * model.speed_tier + 0.08 * model.reasoning_tier)
    if cat == "code_analysis":
        return min(1.0, 0.58 * model.coding_tier + 0.34 * model.reasoning_tier + 0.08 * model.quality_tier)
    if cat == "mathematics":
        bonus = 0.12 if "math" in caps else 0.0
        return min(1.0, 0.15 + 0.60 * model.reasoning_tier + 0.20 * model.quality_tier + bonus)
    if cat in {"complex_reasoning", "multistep_tasks"}:
        bonus = 0.12 if "reasoning" in caps else 0.0
        return min(1.0, 0.15 + 0.60 * model.reasoning_tier + 0.25 * model.quality_tier + bonus)
    # technical_analysis
    bonus = 0.08 if "coding" in caps else 0.0
    return min(1.0, 0.20 + 0.45 * model.quality_tier + 0.30 * model.reasoning_tier + bonus)


def _context_fit_score(model: ModelProfile, context_chars: int) -> float:
    estimated_tokens = max(64, int(context_chars / 3.5))
    if estimated_tokens <= model.context_length * 0.7:
        return 1.0
    if estimated_tokens <= model.context_length:
        return 0.72
    ratio = model.context_length / max(1, estimated_tokens)
    return max(0.15, round(ratio * 0.6, 3))


def _hardware_fit_score(
    model: ModelProfile, hardware: HardwareSnapshot | None
) -> tuple[float, bool | None, bool | None, str]:
    """Valuta compatibilità VRAM/RAM senza escludere ciecamente modelli su sistemi non NVIDIA."""
    if hardware is None:
        return 0.75, None, None, ""

    fits_vram: bool | None = None
    fits_ram: bool | None = None
    notes: list[str] = []
    score = 0.85

    # Se il modello è già caricato in VRAM, è sicuramente utilizzabile senza swap.
    if model.loaded_in_vram:
        return 1.0, True, True if hardware.ram_available_gb is not None else None, "già in VRAM"

    if hardware.vram_total_gb is not None:
        # Se conosciamo sia totale sia libera, diamo priorità alla VRAM libera ma
        # teniamo conto della memoria recuperabile quando Ollama scarica un altro modello.
        vram_free = hardware.vram_available_gb if hardware.vram_available_gb is not None else hardware.vram_total_gb
        if model.estimated_vram_gb <= vram_free:
            fits_vram = True
            headroom = vram_free - model.estimated_vram_gb
            score = 0.95 if headroom >= 2.0 else 0.82
        elif model.estimated_vram_gb <= hardware.vram_total_gb * 0.95:
            fits_vram = True
            score = 0.66
            notes.append("richiede swap VRAM")
        else:
            fits_vram = False
            score = 0.25
            notes.append("supera la VRAM totale (offload CPU/RAM)")

    if hardware.ram_available_gb is not None:
        needed_ram = model.estimated_vram_gb * (1.15 if fits_vram is False else 0.35)
        if needed_ram <= hardware.ram_available_gb:
            fits_ram = True
        else:
            fits_ram = False
            score = min(score, 0.12)
            notes.append("RAM libera insufficiente")

    if hardware.gpu_percent is not None and hardware.gpu_percent >= 92.0:
        score = max(0.10, score - 0.12)
        notes.append("GPU sotto carico elevato")
    if hardware.cpu_percent is not None and hardware.cpu_percent >= 92.0 and fits_vram is False:
        score = max(0.08, score - 0.12)
        notes.append("CPU sotto carico elevato")

    return round(score, 3), fits_vram, fits_ram, ", ".join(notes)


def _weights_for_mode(config: RouterConfig, task: TaskClassification) -> dict[str, float]:
    bias = max(0.0, min(1.0, config.speed_quality_bias))
    mode = config.mode

    if mode == "speed":
        return {
            "task_fit": 0.14,
            "quality": 0.06,
            "reasoning": 0.06,
            "context": 0.08,
            "hardware": 0.16,
            "latency": 0.50,
        }
    if mode == "quality":
        return {
            "task_fit": 0.28,
            "quality": 0.26,
            "reasoning": 0.22,
            "context": 0.08,
            "hardware": 0.11,
            "latency": 0.05,
        }

    # Modalità AUTO adattiva: bilancia complessità del task + preferenza utente + modalità vocale.
    eff_bias = bias
    if task.complexity >= 0.7:
        eff_bias = min(1.0, eff_bias + 0.22)
    elif task.complexity <= 0.25:
        eff_bias = max(0.0, eff_bias - 0.25)
    if task.input_mode == "voice" and config.voice_prefer_speed and task.complexity < 0.65:
        eff_bias = max(0.0, eff_bias - 0.18)

    if task.category == "programming":
        return {
            "task_fit": 0.42,
            "quality": round(0.08 + 0.10 * eff_bias, 3),
            "reasoning": round(0.05 + 0.07 * eff_bias, 3),
            "context": 0.08,
            "hardware": 0.16,
            "latency": round(0.21 - 0.10 * eff_bias, 3),
        }

    return {
        "task_fit": 0.28,
        "quality": round(0.12 + 0.16 * eff_bias, 3),
        "reasoning": round(0.08 + 0.14 * eff_bias, 3),
        "context": 0.09,
        "hardware": 0.15,
        "latency": round(0.28 - 0.20 * eff_bias, 3),
    }


def _build_reason(
    *,
    decision_model: ModelProfile,
    task: TaskClassification,
    config: RouterConfig,
    candidate: ModelCandidateScore,
    manual_unavailable: bool,
    fallback_note: str | None,
) -> str:
    label = TASK_CATEGORY_LABELS.get(task.category, task.category)
    if manual_unavailable and fallback_note:
        return fallback_note
    if config.mode == "manual" and not manual_unavailable:
        return f"Selezione manuale attiva: {decision_model.name} (task: {label})."

    parts: list[str] = [f"{label} (complessità {int(round(task.complexity * 100))}%)"]
    if config.mode == "speed":
        parts.append("modalità SPEED")
    elif config.mode == "quality":
        parts.append("modalità QUALITY")
    else:
        parts.append("modalità AUTO")

    if task.input_mode == "voice":
        parts.append("risposta vocale")
    if candidate.loaded_in_vram:
        parts.append("già caricato in VRAM")
    elif candidate.stickiness_bonus > 0:
        parts.append("mantenuto attivo per evitare reload VRAM")
    if task.requires_code and "coding" in decision_model.capabilities:
        parts.append("specializzato per codice")
    elif task.requires_reasoning and "reasoning" in decision_model.capabilities:
        parts.append("elevata capacità di ragionamento")
    if candidate.note:
        parts.append(candidate.note)

    return f"Scelto {decision_model.name}: {', '.join(parts)}."


class ModelSelectionEngine:
    """Calcola il ranking trasparente dei modelli disponibili e la catena di fallback."""

    def select(
        self,
        *,
        task: TaskClassification,
        models: list[ModelProfile],
        config: RouterConfig,
        default_model: str,
        hardware: HardwareSnapshot | None = None,
        last_used_model: str | None = None,
    ) -> RoutingDecision:
        started = time.perf_counter()
        usable = [m for m in models if m.available]

        # Se nessun modello è stato rilevato da Ollama, ritorna il default configurato
        # segnalando esplicitamente che la discovery non ha fornito candidati.
        if not usable:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            manual_target = config.manual_model.strip() if config.manual_model else None
            selected = manual_target if config.mode == "manual" and manual_target else default_model
            return RoutingDecision(
                selected_model=selected,
                provider="ollama",
                mode=config.mode,
                classification=task,
                reason=(
                    f"Nessun modello rilevato su Ollama: utilizzo provvisorio di {selected} "
                    "(verifica che Ollama sia avviato)."
                ),
                selection_time_ms=elapsed_ms,
                fallback_models=(),
                candidates=(),
                manual_model_unavailable=(config.mode == "manual" and bool(manual_target)),
                hardware=hardware,
            )

        weights = _weights_for_mode(config, task)
        scored_pairs: list[tuple[ModelProfile, ModelCandidateScore]] = []

        for model in usable:
            t_fit = _task_fit_score(model, task)
            c_fit = _context_fit_score(model, task.context_chars)
            h_fit, fits_vram, fits_ram, h_note = _hardware_fit_score(model, hardware)
            latency = model.speed_tier
            reasoning = model.reasoning_tier if task.requires_reasoning else (0.5 * model.reasoning_tier + 0.5 * model.quality_tier)

            base_total = (
                weights["task_fit"] * t_fit
                + weights["quality"] * model.quality_tier
                + weights["reasoning"] * reasoning
                + weights["context"] * c_fit
                + weights["hardware"] * h_fit
                + weights["latency"] * latency
            )

            stickiness = 0.0
            if config.keep_loaded_preference and config.mode != "manual":
                if model.loaded_in_vram:
                    stickiness = max(stickiness, config.stickiness_margin)
                elif last_used_model and _names_match(model.name, last_used_model):
                    stickiness = max(stickiness, round(config.stickiness_margin * 0.75, 4))

            disqualified = fits_ram is False and len(usable) > 1
            vision_bonus = 0.0
            if task.requires_vision:
                if model.multimodal:
                    vision_bonus = 0.45
                else:
                    vision_bonus = -0.35
                    if not h_note:
                        h_note = "senza supporto vision"
            total = round(base_total + stickiness + vision_bonus - (0.5 if disqualified else 0.0), 4)

            scored_pairs.append(
                (
                    model,
                    ModelCandidateScore(
                        model=model.name,
                        total_score=total,
                        task_fit=round(t_fit, 3),
                        quality_score=round(model.quality_tier, 3),
                        reasoning_score=round(reasoning, 3),
                        context_fit=round(c_fit, 3),
                        hardware_fit=round(h_fit, 3),
                        latency_score=round(latency, 3),
                        stickiness_bonus=round(stickiness, 4),
                        loaded_in_vram=model.loaded_in_vram,
                        estimated_vram_gb=model.estimated_vram_gb,
                        fits_vram=fits_vram,
                        fits_ram=fits_ram,
                        disqualified=disqualified,
                        note=h_note,
                    ),
                )
            )

        scored_pairs.sort(key=lambda pair: pair[1].total_score, reverse=True)
        candidates = tuple(pair[1] for pair in scored_pairs)

        manual_unavailable = False
        fallback_used = False
        fallback_reason: str | None = None

        # Gestione esplicita modalità MANUAL (ha precedenza assoluta finché attiva).
        if config.mode == "manual" and config.manual_model and config.manual_model.strip():
            requested = config.manual_model.strip()
            matched_pair = next(
                (pair for pair in scored_pairs if _names_match(pair[0].name, requested)),
                None,
            )
            if matched_pair is not None:
                chosen_model, chosen_score = matched_pair
                fallbacks = tuple(
                    pair[0].name for pair in scored_pairs if pair[0].name != chosen_model.name
                )
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                return RoutingDecision(
                    selected_model=chosen_model.name,
                    provider=chosen_model.provider,
                    mode="manual",
                    classification=task,
                    reason=_build_reason(
                        decision_model=chosen_model,
                        task=task,
                        config=config,
                        candidate=chosen_score,
                        manual_unavailable=False,
                        fallback_note=None,
                    ),
                    selection_time_ms=elapsed_ms,
                    fallback_models=fallbacks,
                    candidates=candidates,
                    hardware=hardware,
                )

            manual_unavailable = True
            if not config.allow_manual_fallback:
                elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
                return RoutingDecision(
                    selected_model=requested,
                    provider="ollama",
                    mode="manual",
                    classification=task,
                    reason=(
                        f"Il modello selezionato manualmente '{requested}' non è disponibile su Ollama "
                        "e il fallback automatico è disattivato."
                    ),
                    selection_time_ms=elapsed_ms,
                    fallback_models=tuple(pair[0].name for pair in scored_pairs),
                    candidates=candidates,
                    manual_model_unavailable=True,
                    hardware=hardware,
                )

            chosen_model, chosen_score = scored_pairs[0]
            fallback_used = True
            fallback_reason = (
                f"Modello manuale '{requested}' non disponibile: fallback esplicito su '{chosen_model.name}'."
            )
            fallbacks = tuple(
                pair[0].name for pair in scored_pairs if pair[0].name != chosen_model.name
            )
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return RoutingDecision(
                selected_model=chosen_model.name,
                provider=chosen_model.provider,
                mode="manual",
                classification=task,
                reason=fallback_reason,
                selection_time_ms=elapsed_ms,
                fallback_models=fallbacks,
                candidates=candidates,
                fallback_used=True,
                fallback_reason=fallback_reason,
                manual_model_unavailable=True,
                hardware=hardware,
            )

        # Selezione dinamica AUTO / SPEED / QUALITY.
        chosen_model, chosen_score = scored_pairs[0]
        fallbacks = tuple(
            pair[0].name for pair in scored_pairs if pair[0].name != chosen_model.name
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)

        return RoutingDecision(
            selected_model=chosen_model.name,
            provider=chosen_model.provider,
            mode=config.mode,
            classification=task,
            reason=_build_reason(
                decision_model=chosen_model,
                task=task,
                config=config,
                candidate=chosen_score,
                manual_unavailable=False,
                fallback_note=None,
            ),
            selection_time_ms=elapsed_ms,
            fallback_models=fallbacks,
            candidates=candidates,
            fallback_used=fallback_used,
            fallback_reason=fallback_reason,
            manual_model_unavailable=manual_unavailable,
            hardware=hardware,
        )
