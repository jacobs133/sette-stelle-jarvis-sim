"""Test completi per l'Intelligent Model Router di JARVIS (v0.3.0).

Copre tutti gli scenari richiesti senza dipendere da Ollama reale né da GPU fisica:
- Discovery dinamica (/api/tags + /api/ps, esclusione embedding, aggiunta/rimozione modelli).
- Classificazione locale su tutte le 11 categorie.
- Motore di scoring e modalità AUTO, SPEED, QUALITY e MANUAL (disponibile / assente / fallback).
- Fallback automatico pre-risposta e pre-primo-chunk nello streaming.
- Gestione Ollama non raggiungibile, hardware non disponibile e risorse insufficienti.
- Stickiness VRAM e priorità latenza per input vocale.
- Integrazione Memory V4 (retrieval unico e registrazione turno unica col modello effettivo).
- Streaming, cancellazione e assenza di dati sensibili nei log del router.
- Endpoint REST /api/v1/router/* e persistenza config JSON.
- Retrocompatibilità quando model_router=None.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.errors import ModelNotFoundError, ProviderResponseError, ProviderUnavailableError
from app.main import create_app
from app.memory.base import (
    MemoryContext,
    MemoryItem,
    MemoryManager,
    MemoryRetrievalRequest,
    MemoryTurnEvent,
)
from app.providers.base import (
    GenerationRequest,
    GenerationResult,
    ModelProvider,
    ProviderHealth,
)
from app.routing.base import (
    DiscoverySnapshot,
    HardwareMonitor,
    HardwareSnapshot,
    ModelDiscoveryProvider,
    ModelProfile,
    RouterConfig,
    TASK_CATEGORY_LABELS,
)
from app.routing.classifier import classify_task
from app.routing.discovery import OllamaModelDiscovery
from app.routing.hardware import UnavailableHardwareMonitor
from app.routing.selector import ModelSelectionEngine
from app.routing.service import ModelRouterService, load_persisted_router_config
from app.schemas.chat import ChatRequest
from app.services.chat import ChatService


class _FakeDiscovery(ModelDiscoveryProvider):
    def __init__(self, snapshot: DiscoverySnapshot) -> None:
        self.snapshot = snapshot
        self.calls: list[bool] = []

    @property
    def provider_name(self) -> str:
        return "ollama"

    async def discover(self, *, force_refresh: bool = False) -> DiscoverySnapshot:
        self.calls.append(force_refresh)
        return self.snapshot


class _FakeHardware(HardwareMonitor):
    def __init__(self, hw: HardwareSnapshot) -> None:
        self.hw = hw

    def snapshot(self, *, force_refresh: bool = False) -> HardwareSnapshot:
        return self.hw


class _SpyMemory(MemoryManager):
    def __init__(self, *, items: tuple[MemoryItem, ...] = (), is_recall: bool = False) -> None:
        self.items = items
        self.is_recall = is_recall
        self.retrieve_calls = 0
        self.recorded_turns: list[MemoryTurnEvent] = []

    @property
    def persistent(self) -> bool:
        return True

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        self.retrieve_calls += 1
        return MemoryContext(items=self.items, is_recall_query=self.is_recall)

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        self.recorded_turns.append(event)


class _MultiModelProvider(ModelProvider):
    def __init__(
        self,
        *,
        failing_models: dict[str, Exception] | None = None,
        stream_chunks_by_model: dict[str, list[str]] | None = None,
        reply_prefix: str = "OK:",
    ) -> None:
        self.failing_models = failing_models or {}
        self.stream_chunks_by_model = stream_chunks_by_model or {}
        self.reply_prefix = reply_prefix
        self.requested_models: list[str | None] = []
        self.stream_closed_count = 0

    @property
    def name(self) -> str:
        return "ollama"

    @property
    def default_model(self) -> str:
        return "llama3.2:3b"

    async def check_health(self) -> ProviderHealth:
        return ProviderHealth(
            provider="ollama",
            status="model_ready",
            available=True,
            model_available=True,
            configured_model=self.default_model,
            installed_models=["llama3.2:3b", "qwen2.5-coder:14b", "qwen3:30b"],
            message="Pronto",
        )

    async def list_models(self) -> list[str]:
        return ["llama3.2:3b", "qwen2.5-coder:14b", "qwen3:30b"]

    async def generate(self, request: GenerationRequest) -> GenerationResult:
        self.requested_models.append(request.model)
        model = request.model or self.default_model
        if model in self.failing_models:
            raise self.failing_models[model]
        return GenerationResult(
            text=f"{self.reply_prefix}{model}",
            provider="ollama",
            model=model,
            duration_ms=25,
        )

    def stream(self, request: GenerationRequest) -> AsyncIterator[str]:
        self.requested_models.append(request.model)
        model = request.model or self.default_model
        err = self.failing_models.get(model)
        chunks = self.stream_chunks_by_model.get(model, ["Parte 1 ", f"da {model}"])

        async def _iter() -> AsyncIterator[str]:
            try:
                if err is not None:
                    raise err
                for ch in chunks:
                    yield ch
            finally:
                self.stream_closed_count += 1

        return _iter()


def _sample_models(*, loaded: set[str] | None = None) -> list[ModelProfile]:
    loaded_set = loaded or set()
    return [
        ModelProfile(
            name="llama3.2:3b",
            family="llama",
            parameter_billions=3.0,
            quantization="Q4_K_M",
            estimated_vram_gb=2.8,
            context_length=8192,
            loaded_in_vram="llama3.2:3b" in loaded_set,
            capabilities=("general", "fast", "summarization"),
            quality_tier=0.45,
            speed_tier=0.96,
            reasoning_tier=0.40,
            coding_tier=0.42,
        ),
        ModelProfile(
            name="qwen2.5-coder:14b",
            family="qwen2",
            parameter_billions=14.0,
            quantization="Q4_K_M",
            estimated_vram_gb=10.5,
            context_length=32768,
            loaded_in_vram="qwen2.5-coder:14b" in loaded_set,
            capabilities=("general", "coding", "writing", "math", "summarization"),
            quality_tier=0.80,
            speed_tier=0.67,
            reasoning_tier=0.76,
            coding_tier=0.96,
        ),
        ModelProfile(
            name="qwen3:30b",
            family="qwen3",
            parameter_billions=30.0,
            quantization="Q4_K_M",
            estimated_vram_gb=20.0,
            context_length=32768,
            loaded_in_vram="qwen3:30b" in loaded_set,
            capabilities=("general", "reasoning", "coding", "math", "writing", "summarization"),
            quality_tier=0.96,
            speed_tier=0.42,
            reasoning_tier=0.97,
            coding_tier=0.90,
        ),
    ]


def _rtx4090_hw() -> HardwareSnapshot:
    return HardwareSnapshot(
        ram_total_gb=128.0,
        ram_used_gb=24.0,
        ram_available_gb=104.0,
        cpu_percent=12.0,
        gpu_name="NVIDIA GeForce RTX 4090",
        gpu_vendor="nvidia",
        gpu_percent=8.0,
        vram_total_gb=24.0,
        vram_used_gb=2.0,
        vram_available_gb=22.0,
        detection_source="nvidia-smi+proc",
    )


async def test_discovery_tags_ps_embedding_exclusion_and_dynamic_changes() -> None:
    state: dict[str, Any] = {
        "tags": [
            {
                "name": "qwen3:30b",
                "size": 17 * 1024**3,
                "digest": "abcdef1234567890",
                "details": {
                    "family": "qwen3",
                    "parameter_size": "30B",
                    "quantization_level": "Q4_K_M",
                },
            },
            {
                "name": "nomic-embed-text:latest",
                "size": 300 * 1024**2,
                "details": {"family": "nomic-bert", "parameter_size": "137M"},
            },
            {
                "name": "llama3.2:3b",
                "size": 2 * 1024**3,
                "details": {"family": "llama", "parameter_size": "3B"},
            },
        ],
        "ps": [{"name": "qwen3:30b"}],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": state["tags"]})
        if request.url.path == "/api/ps":
            return httpx.Response(200, json={"models": state["ps"]})
        return httpx.Response(404)

    discovery = OllamaModelDiscovery(
        base_url="http://127.0.0.1:11434",
        cache_ttl_seconds=60.0,
        transport=httpx.MockTransport(handler),
    )

    snap1 = await discovery.discover()
    assert snap1.ollama_available is True
    names1 = [m.name for m in snap1.models]
    assert "qwen3:30b" in names1
    assert "llama3.2:3b" in names1
    assert "nomic-embed-text:latest" not in names1
    qwen = next(m for m in snap1.models if m.name == "qwen3:30b")
    assert qwen.loaded_in_vram is True
    assert qwen.quantization == "Q4_K_M"
    assert qwen.parameter_billions == 30.0
    assert "reasoning" in qwen.capabilities

    # Simula aggiunta e rimozione di un modello + force_refresh.
    state["tags"] = [
        {
            "name": "deepseek-coder:6.7b",
            "size": 4 * 1024**3,
            "details": {"family": "deepseek", "parameter_size": "6.7B"},
        }
    ]
    state["ps"] = []
    snap2 = await discovery.discover(force_refresh=True)
    assert [m.name for m in snap2.models] == ["deepseek-coder:6.7b"]
    assert "coding" in snap2.models[0].capabilities


async def test_discovery_handles_ollama_unreachable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Connection refused", request=request)

    discovery = OllamaModelDiscovery(
        base_url="http://127.0.0.1:11434",
        transport=httpx.MockTransport(handler),
    )
    snap = await discovery.discover()
    assert snap.ollama_available is False
    assert snap.models == []
    assert snap.error is not None


def test_classifier_covers_all_eleven_categories() -> None:
    samples = {
        "simple_conversation": "Ciao! Come stai?",
        "general_knowledge": "Cos'è il fotosintesi clorofilliana e chi l'ha scoperta?",
        "complex_reasoning": "Valuta i pro e contro di un'architettura a microservizi rispetto a un monolite modulare e dimostra quale conviene.",
        "mathematics": "Risolvi l'integrale di x^2 * sin(x) dx e verifica la derivata del risultato.",
        "programming": "Scrivi una funzione Python async con FastAPI per gestire il retry con backoff esponenziale.",
        "code_analysis": "Analizza questo stack trace e trova il bug nel codice:\n```python\ndef f(x):\n    return x[0]\n```",
        "summarization": "Riassumi brevemente in punti chiave i concetti principali del testo seguente.",
        "memory_recall": "Ti ricordi qual è il mio editor preferito?",
        "creative_writing": "Scrivi un racconto breve di fantascienza ambientato su Europa.",
        "technical_analysis": "Spiega i colli di bottiglia della latenza su NVMe PCIe 4.0 e VRAM durante l'inferenza LLM.",
        "multistep_tasks": "1. Progetta lo schema del database. 2. Definisci gli endpoint REST. 3. Scrivi il piano di migrazione passo dopo passo.",
    }
    assert set(samples.keys()) == set(TASK_CATEGORY_LABELS.keys())
    for expected_cat, prompt in samples.items():
        result = classify_task(
            prompt,
            is_memory_recall_query=(expected_cat == "memory_recall"),
            memory_items_count=2 if expected_cat == "memory_recall" else 0,
        )
        assert result.category == expected_cat, f"Atteso {expected_cat}, ottenuto {result.category} per: {prompt}"
        assert 0.0 <= result.complexity <= 1.0
        assert 0.0 <= result.confidence <= 1.0


def test_selector_modes_auto_speed_quality_and_manual() -> None:
    engine = ModelSelectionEngine()
    models = _sample_models()
    hw = _rtx4090_hw()

    simple_task = classify_task("Ciao!", input_mode="text")
    coding_task = classify_task("Scrivi una funzione Python per ordinare una lista con merge sort.")
    reasoning_task = classify_task(
        "Dimostra perché l'algoritmo ha complessità O(n log n) e analizza pro e contro."
    )

    # AUTO: semplice -> modello veloce; coding -> coder; ragionamento complesso -> 30b.
    auto_cfg = RouterConfig(enabled=True, mode="auto")
    assert engine.select(task=simple_task, models=models, config=auto_cfg, default_model="llama3.2:3b", hardware=hw).selected_model == "llama3.2:3b"
    assert engine.select(task=coding_task, models=models, config=auto_cfg, default_model="llama3.2:3b", hardware=hw).selected_model == "qwen2.5-coder:14b"
    assert engine.select(task=reasoning_task, models=models, config=auto_cfg, default_model="llama3.2:3b", hardware=hw).selected_model == "qwen3:30b"

    # SPEED: privilegia il modello più rapido anche su task più articolati.
    speed_cfg = RouterConfig(enabled=True, mode="speed")
    assert engine.select(task=coding_task, models=models, config=speed_cfg, default_model="llama3.2:3b", hardware=hw).selected_model == "llama3.2:3b"

    # QUALITY: privilegia qualità/ragionamento anche su conversazione semplice.
    quality_cfg = RouterConfig(enabled=True, mode="quality")
    assert engine.select(task=simple_task, models=models, config=quality_cfg, default_model="llama3.2:3b", hardware=hw).selected_model == "qwen3:30b"

    # MANUAL disponibile: precedenza assoluta.
    manual_ok = RouterConfig(enabled=True, mode="manual", manual_model="llama3.2:3b")
    dec_manual = engine.select(task=reasoning_task, models=models, config=manual_ok, default_model="qwen3:30b", hardware=hw)
    assert dec_manual.selected_model == "llama3.2:3b"
    assert dec_manual.mode == "manual"
    assert dec_manual.manual_model_unavailable is False

    # MANUAL non disponibile con fallback disattivato -> errore esplicito segnalato.
    manual_strict = RouterConfig(
        enabled=True, mode="manual", manual_model="modello-inesistente:7b", allow_manual_fallback=False
    )
    dec_strict = engine.select(task=simple_task, models=models, config=manual_strict, default_model="llama3.2:3b", hardware=hw)
    assert dec_strict.manual_model_unavailable is True
    assert dec_strict.fallback_used is False
    assert dec_strict.selected_model == "modello-inesistente:7b"

    # MANUAL non disponibile con fallback attivo -> ripiega esplicitamente su un modello valido.
    manual_fb = RouterConfig(
        enabled=True, mode="manual", manual_model="modello-inesistente:7b", allow_manual_fallback=True
    )
    dec_fb = engine.select(task=simple_task, models=models, config=manual_fb, default_model="llama3.2:3b", hardware=hw)
    assert dec_fb.manual_model_unavailable is True
    assert dec_fb.fallback_used is True
    assert dec_fb.selected_model in {"llama3.2:3b", "qwen2.5-coder:14b", "qwen3:30b"}


def test_selector_hardware_unavailable_and_insufficient_ram_and_stickiness() -> None:
    engine = ModelSelectionEngine()
    models = _sample_models()
    task = classify_task("Scrivi uno script Python per analizzare CSV.")

    # Hardware non disponibile: deve comunque selezionare senza eccezioni.
    hw_none = UnavailableHardwareMonitor().snapshot()
    dec_none = engine.select(
        task=task,
        models=models,
        config=RouterConfig(mode="auto"),
        default_model="llama3.2:3b",
        hardware=hw_none,
    )
    assert dec_none.selected_model in {m.name for m in models}

    # Risorse insufficienti: solo il modello piccolo entra in RAM/VRAM.
    tiny_hw = HardwareSnapshot(
        ram_total_gb=8.0,
        ram_available_gb=3.5,
        vram_total_gb=4.0,
        vram_available_gb=3.2,
        gpu_name="GPU ridotta",
        detection_source="mock",
    )
    dec_low = engine.select(
        task=task,
        models=models,
        config=RouterConfig(mode="quality"),
        default_model="llama3.2:3b",
        hardware=tiny_hw,
    )
    assert dec_low.selected_model == "llama3.2:3b"
    big_cand = next(c for c in dec_low.candidates if c.model == "qwen3:30b")
    assert big_cand.disqualified is True
    assert big_cand.fits_ram is False

    # Stickiness: tra due modelli simili, preferisce quello già caricato in VRAM.
    pair = [
        ModelProfile(
            name="model-a:8b",
            estimated_vram_gb=6.0,
            loaded_in_vram=True,
            quality_tier=0.70,
            speed_tier=0.80,
            reasoning_tier=0.65,
            coding_tier=0.65,
        ),
        ModelProfile(
            name="model-b:8b",
            estimated_vram_gb=6.0,
            loaded_in_vram=False,
            quality_tier=0.71,
            speed_tier=0.80,
            reasoning_tier=0.66,
            coding_tier=0.66,
        ),
    ]
    dec_sticky = engine.select(
        task=classify_task("Spiegami cos'è un indice B-tree"),
        models=pair,
        config=RouterConfig(mode="auto", keep_loaded_preference=True, stickiness_margin=0.08),
        default_model="model-a:8b",
        hardware=hw_none,
    )
    assert dec_sticky.selected_model == "model-a:8b"
    assert next(c for c in dec_sticky.candidates if c.model == "model-a:8b").stickiness_bonus > 0


async def test_chat_service_runtime_fallback_and_memory_single_retrieval() -> None:
    discovery = _FakeDiscovery(DiscoverySnapshot(ollama_available=True, models=_sample_models()))
    router = ModelRouterService(
        discovery=discovery,
        default_model="llama3.2:3b",
        hardware_monitor=_FakeHardware(_rtx4090_hw()),
        initial_config=RouterConfig(enabled=True, mode="auto"),
    )
    memory = _SpyMemory(
        items=(
            MemoryItem(
                memory_id="m1",
                content="L'utente preferisce Python 3.12",
                category="preferences",
            ),
        ),
        is_recall=True,
    )
    provider = _MultiModelProvider(
        failing_models={"qwen3:30b": ModelNotFoundError("qwen3:30b rimosso")},
    )
    service = ChatService(
        provider=provider,
        settings=Settings(allow_model_override=False),
        memory_manager=memory,
        model_router=router,
    )

    resp = await service.send_message(
        ChatRequest(
            conversation_id="conv-fb",
            message="Dimostra passo dopo passo pro e contro di due algoritmi di consenso distribuito.",
        )
    )
    assert memory.retrieve_calls == 1
    assert len(memory.recorded_turns) == 1
    assert resp.routing is not None
    assert resp.routing.fallback_used is True
    assert resp.model != "qwen3:30b"
    assert memory.recorded_turns[0].model == resp.model
    assert provider.requested_models[0] == "qwen3:30b"
    assert provider.requested_models[1] == resp.model


async def test_chat_service_stream_prechunk_fallback_and_cancel() -> None:
    discovery = _FakeDiscovery(DiscoverySnapshot(ollama_available=True, models=_sample_models()))
    router = ModelRouterService(
        discovery=discovery,
        default_model="llama3.2:3b",
        hardware_monitor=_FakeHardware(_rtx4090_hw()),
        initial_config=RouterConfig(enabled=True, mode="auto"),
    )
    provider = _MultiModelProvider(
        failing_models={
            "qwen2.5-coder:14b": ProviderResponseError("Errore temporaneo", code="boom")
        },
        stream_chunks_by_model={"qwen3:30b": ["def ", "ok():\n", "    return True"]},
    )
    memory = _SpyMemory()
    service = ChatService(
        provider=provider,
        settings=Settings(),
        memory_manager=memory,
        model_router=router,
    )

    chat_stream = await service.stream_message(
        ChatRequest(
            conversation_id="conv-stream-fb",
            message="Scrivi una funzione Python async per chiamare una API REST.",
            input_mode="text",
        )
    )
    assert chat_stream.fallback_used is True
    assert chat_stream.model == "qwen3:30b"
    full = "".join([c async for c in chat_stream.stream])
    assert full == "def ok():\n    return True"
    assert len(memory.recorded_turns) == 1
    assert memory.recorded_turns[0].model == "qwen3:30b"

    # Cancellazione pulita in streaming.
    cancel = asyncio.Event()
    stream2 = await service.stream_message(
        ChatRequest(conversation_id="conv-stream-cancel", message="Ciao!", input_mode="voice"),
        cancel_event=cancel,
    )
    got: list[str] = []
    async for ch in stream2.stream:
        got.append(ch)
        cancel.set()
    assert len(got) == 1
    assert len(memory.recorded_turns) == 1  # Il turno annullato non viene salvato.


async def test_manual_strict_mode_raises_without_silent_fallback() -> None:
    discovery = _FakeDiscovery(DiscoverySnapshot(ollama_available=True, models=_sample_models()))
    router = ModelRouterService(
        discovery=discovery,
        default_model="llama3.2:3b",
        hardware_monitor=_FakeHardware(_rtx4090_hw()),
        initial_config=RouterConfig(
            enabled=True,
            mode="manual",
            manual_model="inesistente:9b",
            allow_manual_fallback=False,
        ),
    )
    provider = _MultiModelProvider()
    service = ChatService(provider=provider, settings=Settings(), model_router=router)

    with pytest.raises(ModelNotFoundError) as exc_info:
        await service.send_message(ChatRequest(message="Ciao"))
    assert exc_info.value.code == "manual_model_unavailable"
    assert provider.requested_models == []


def test_router_api_endpoints_persistence_voice_and_privacy_logs(tmp_path: Path, caplog) -> None:
    cfg_path = tmp_path / "settings" / "router.json"
    discovery = _FakeDiscovery(DiscoverySnapshot(ollama_available=True, models=_sample_models(loaded={"llama3.2:3b"})))
    router = ModelRouterService(
        discovery=discovery,
        default_model="llama3.2:3b",
        hardware_monitor=_FakeHardware(_rtx4090_hw()),
        config_path=cfg_path,
        initial_config=RouterConfig(enabled=True, mode="auto"),
    )
    provider = _MultiModelProvider()
    app = create_app(
        settings=Settings(data_dir=str(tmp_path)),
        provider=provider,
        model_router=router,
    )
    client = TestClient(app)

    # Status iniziale
    r_status = client.get("/api/v1/router/status")
    assert r_status.status_code == 200
    status_data = r_status.json()
    assert status_data["ollama_available"] is True
    assert len(status_data["models"]) == 3
    assert status_data["hardware"]["gpu_name"] == "NVIDIA GeForce RTX 4090"

    # Update config + persistenza su file JSON
    r_cfg = client.post(
        "/api/v1/router/config",
        json={"mode": "quality", "speed_quality_bias": 0.9, "voice_prefer_speed": True},
    )
    assert r_cfg.status_code == 200
    assert r_cfg.json()["mode"] == "quality"
    assert r_cfg.json()["persisted"] is True
    assert cfg_path.is_file()
    reloaded = load_persisted_router_config(cfg_path)
    assert reloaded.mode == "quality"
    assert reloaded.speed_quality_bias == 0.9

    # Preview non registra log
    r_preview = client.post(
        "/api/v1/router/preview",
        json={"message": "Scrivi un algoritmo Python", "input_mode": "text"},
    )
    assert r_preview.status_code == 200
    assert client.get("/api/v1/router/logs").json()["total"] == 0

    # Chat vocale e privacy log: nessun segreto deve finire nei log del router né nei log applicativi.
    secret_text = "SEGRETO_ASSOLUTO_PROMPT_778899"
    with caplog.at_level(logging.INFO, logger="jarvis"):
        r_stream = client.post(
            "/api/v1/chat/stream",
            json={"message": secret_text, "input_mode": "voice"},
        )
    assert r_stream.status_code == 200
    assert r_stream.headers["x-jarvis-router-mode"] == "quality"
    assert r_stream.headers["x-jarvis-model"] == "qwen3:30b"
    assert r_stream.headers["x-jarvis-router-task"]

    logs_resp = client.get("/api/v1/router/logs")
    assert logs_resp.status_code == 200
    logs_json = logs_resp.json()
    assert logs_json["total"] == 1
    assert logs_json["entries"][0]["input_mode"] == "voice"
    assert secret_text not in json.dumps(logs_json)
    assert secret_text not in " ".join(rec.getMessage() for rec in caplog.records)

    # Clear logs
    assert client.delete("/api/v1/router/logs").status_code == 200
    assert client.get("/api/v1/router/logs").json()["total"] == 0

    # Refresh forza discovery
    r_refresh = client.post("/api/v1/router/refresh")
    assert r_refresh.status_code == 200
    assert True in discovery.calls


async def test_backward_compatibility_without_router() -> None:
    provider = _MultiModelProvider()
    service = ChatService(provider=provider, settings=Settings(), model_router=None)
    resp = await service.send_message(ChatRequest(message="Ciao senza router"))
    assert resp.routing is None
    assert resp.model == "llama3.2:3b"
    assert resp.reply == "OK:llama3.2:3b"


async def test_ollama_unreachable_during_chat_returns_clean_503() -> None:
    discovery = _FakeDiscovery(
        DiscoverySnapshot(ollama_available=False, models=[], error="Ollama spento")
    )
    router = ModelRouterService(
        discovery=discovery,
        default_model="llama3.2:3b",
        hardware_monitor=UnavailableHardwareMonitor(),
    )
    app = create_app(
        settings=Settings(),
        provider=_MultiModelProvider(
            failing_models={"llama3.2:3b": ProviderUnavailableError("Ollama non raggiungibile")}
        ),
        model_router=router,
    )
    client = TestClient(app)
    res = client.post("/api/v1/chat", json={"message": "Ciao"})
    assert res.status_code == 503
    assert res.json()["code"] == "ollama_unreachable"
