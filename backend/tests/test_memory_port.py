"""Test della porta astratta MemoryManager integrata in ChatService."""

from __future__ import annotations

from app.config import Settings
from app.main import create_app
from app.memory.base import (
    MemoryContext,
    MemoryManager,
    MemoryRecord,
    MemoryRetrievalRequest,
    MemoryTurnEvent,
    NoOpMemoryManager,
)
from fastapi.testclient import TestClient
from tests.conftest import StubModelProvider


class SpyMemoryManager(MemoryManager):
    """Spy usato SOLO nei test per verificare il contratto di integrazione."""

    def __init__(self, items: tuple[MemoryRecord, ...] = ()) -> None:
        self._items = items
        self.last_retrieval: MemoryRetrievalRequest | None = None
        self.recorded_turns: list[MemoryTurnEvent] = []

    @property
    def persistent(self) -> bool:
        return True

    async def retrieve_context(self, request: MemoryRetrievalRequest) -> MemoryContext:
        self.last_retrieval = request
        return MemoryContext(items=self._items)

    async def record_turn(self, event: MemoryTurnEvent) -> None:
        self.recorded_turns.append(event)


def test_noop_memory_manager_is_explicitly_non_persistent() -> None:
    manager = NoOpMemoryManager()
    assert manager.persistent is False


def test_chat_service_retrieves_and_records_via_memory_manager() -> None:
    record = MemoryRecord(
        id="mem-1",
        kind="preference",
        title="Stile di risposta",
        content="Preferisce risposte sintetiche e dirette.",
        source="user_statement",
        epistemic_status="stated_fact",
        confidence=1.0,
    )
    spy = SpyMemoryManager(items=(record,))
    provider = StubModelProvider(reply="Perfetto, sarò sintetico.")
    app = create_app(
        settings=Settings(host="127.0.0.1", port=8000),
        provider=provider,
        memory_manager=spy,
    )
    client = TestClient(app)

    response = client.post(
        "/api/v1/chat",
        json={
            "conversation_id": "conv-mem-1",
            "project_id": "jarvis-core",
            "message": "Spiegami FastAPI",
        },
    )

    assert response.status_code == 200
    assert spy.last_retrieval is not None
    assert spy.last_retrieval.conversation_id == "conv-mem-1"
    assert spy.last_retrieval.project_id == "jarvis-core"
    assert spy.last_retrieval.include_sensitive is False
    assert len(spy.recorded_turns) == 1
    assert spy.recorded_turns[0].assistant_content == "Perfetto, sarò sintetico."
    assert provider.last_request is not None
    system_texts = [m.content for m in provider.last_request.messages if m.role == "system"]
    assert any("stated_fact" in text and "Preferisce risposte sintetiche" in text for text in system_texts)
