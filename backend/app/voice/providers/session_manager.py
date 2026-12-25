"""Gestore sessioni e cancellazione turni per Push-to-Talk interrompibile (V3)."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from app.voice.base import VoiceMode, VoiceSessionInfo, VoiceSessionManager


@dataclass(slots=True)
class TurnHandle:
    """Token di cancellazione associato a un singolo turno vocale."""

    turn_id: str
    conversation_id: str | None
    cancel_event: asyncio.Event
    started_at: datetime

    @property
    def cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def cancel(self) -> None:
        self.cancel_event.set()


class LocalVoiceSessionManager(VoiceSessionManager):
    """Coordina sessioni vocali in memoria con invalidazione rigorosa dei turni obsoleti."""

    def __init__(self) -> None:
        self._active: VoiceSessionInfo | None = None
        self._active_turn: TurnHandle | None = None
        self._cancelled_turns: dict[str, None] = {}
        self._lock = asyncio.Lock()

    @property
    def active_session(self) -> VoiceSessionInfo | None:
        return self._active

    @property
    def active_turn(self) -> TurnHandle | None:
        return self._active_turn

    def is_turn_cancelled(self, turn_id: str | None) -> bool:
        if not turn_id:
            return False
        if turn_id in self._cancelled_turns:
            return True
        if self._active_turn is not None and self._active_turn.turn_id == turn_id:
            return self._active_turn.cancelled
        return False

    def _remember_cancelled(self, turn_id: str) -> None:
        self._cancelled_turns[turn_id] = None
        # Mantiene limitata la memoria dei turni cancellati recenti.
        if len(self._cancelled_turns) > 128:
            oldest = next(iter(self._cancelled_turns))
            self._cancelled_turns.pop(oldest, None)

    async def start_session(
        self,
        *,
        mode: VoiceMode,
        conversation_id: str | None = None,
    ) -> VoiceSessionInfo:
        async with self._lock:
            if self._active_turn is not None:
                self._active_turn.cancel()
                self._remember_cancelled(self._active_turn.turn_id)
            session = VoiceSessionInfo(
                session_id=str(uuid.uuid4()),
                mode=mode,
                conversation_id=conversation_id,
                started_at=datetime.now(timezone.utc),
                active=True,
            )
            self._active = session
            self._active_turn = TurnHandle(
                turn_id=session.session_id,
                conversation_id=conversation_id,
                cancel_event=asyncio.Event(),
                started_at=session.started_at,
            )
            return session

    async def begin_turn(
        self,
        *,
        turn_id: str | None = None,
        conversation_id: str | None = None,
        mode: VoiceMode = "push_to_talk",
    ) -> TurnHandle:
        """Avvia un nuovo turno vocale cancellando subito quello precedente."""
        resolved_id = (turn_id or "").strip() or str(uuid.uuid4())
        async with self._lock:
            if self._active_turn is not None and self._active_turn.turn_id != resolved_id:
                self._active_turn.cancel()
                self._remember_cancelled(self._active_turn.turn_id)

            # Un turno già marcato cancellato non deve mai ripartire.
            if resolved_id in self._cancelled_turns:
                event = asyncio.Event()
                event.set()
                return TurnHandle(
                    turn_id=resolved_id,
                    conversation_id=conversation_id,
                    cancel_event=event,
                    started_at=datetime.now(timezone.utc),
                )

            now = datetime.now(timezone.utc)
            handle = TurnHandle(
                turn_id=resolved_id,
                conversation_id=conversation_id,
                cancel_event=asyncio.Event(),
                started_at=now,
            )
            self._active_turn = handle
            self._active = VoiceSessionInfo(
                session_id=resolved_id,
                mode=mode,
                conversation_id=conversation_id,
                started_at=now,
                active=True,
            )
            return handle

    async def cancel_turn(self, turn_id: str | None = None) -> str | None:
        """Annulla immediatamente il turno specificato o quello attualmente attivo."""
        async with self._lock:
            cancelled_id: str | None = None
            target = (turn_id or "").strip() or None

            if target is not None:
                self._remember_cancelled(target)
                cancelled_id = target

            if self._active_turn is not None and (
                target is None or self._active_turn.turn_id == target
            ):
                self._active_turn.cancel()
                self._remember_cancelled(self._active_turn.turn_id)
                cancelled_id = self._active_turn.turn_id
                self._active_turn = None
                self._active = None
            return cancelled_id

    async def stop_session(self, session_id: str) -> None:
        await self.cancel_turn(session_id)

    async def aclose(self) -> None:
        await self.cancel_turn(None)
