"""Gestore deterministico delle 3 modalità vocali e turn-taking continuo (JARVIS v0.4.0 F6).

Garanzie:
- Tre modalità selezionabili in qualsiasi momento:
  1. ``push_to_talk`` — manuale, **sempre disponibile** anche se wake word è off o assente.
  2. ``wake_word`` — ascolto locale «Jarvis» → apre finestra conversazionale continua
     in cui i turni successivi NON richiedono di ripetere «Jarvis» finché non scade il timeout.
  3. ``continuous`` — conversazione continua multi-turno con VAD e barge-in.
- Rispetta in modo ferreo privacy, microfono e Kill Switch globale.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Literal

from app.voice.base import VoiceMode

ConversationState = Literal["idle", "wake_listening", "active_listening", "processing", "speaking", "muted"]


class VoiceTurnManager:
    """Macchina a stati thread-safe per modalità vocale, wake word e turni continui."""

    def __init__(
        self,
        *,
        mode: VoiceMode = "push_to_talk",
        voice_enabled: bool = True,
        mic_enabled: bool = True,
        push_to_talk_enabled: bool = True,
        wake_word_enabled: bool = False,
        follow_up_window_s: float = 18.0,
        silence_end_ms: int = 900,
    ) -> None:
        self._lock = threading.RLock()
        self._mode: VoiceMode = mode
        self._voice_enabled = voice_enabled
        self._mic_enabled = mic_enabled
        self._push_to_talk_enabled = bool(push_to_talk_enabled)
        self._wake_word_enabled = wake_word_enabled
        self._follow_up_window_s = max(5.0, min(120.0, float(follow_up_window_s)))
        self._silence_end_ms = max(300, min(5000, int(silence_end_ms)))
        self._state: ConversationState = "idle"
        self._active_until_ts: float = 0.0
        self._turn_count: int = 0
        self._last_trigger: str | None = None
        self._recompute_idle_state_locked()

    def _privacy_allows_listening_locked(self) -> bool:
        return self._voice_enabled and self._mic_enabled

    def _recompute_idle_state_locked(self) -> None:
        if not self._privacy_allows_listening_locked():
            self._state = "muted"
            self._active_until_ts = 0.0
            return
        if self._mode == "push_to_talk":
            # PTT e Wake Word restano indipendenti: se la Wake Word è attiva, lo stato riflette l'ascolto.
            self._state = "wake_listening" if self._wake_word_enabled else "idle"
            self._active_until_ts = 0.0
        elif self._mode == "wake_word":
            self._state = "wake_listening" if self._wake_word_enabled else "idle"
            self._active_until_ts = 0.0
        else:  # continuous
            self._state = "active_listening"
            self._active_until_ts = 0.0

    def configure(
        self,
        *,
        mode: VoiceMode | None = None,
        voice_enabled: bool | None = None,
        mic_enabled: bool | None = None,
        push_to_talk_enabled: bool | None = None,
        wake_word_enabled: bool | None = None,
        follow_up_window_s: float | None = None,
        silence_end_ms: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if mode is not None:
                if mode not in {"push_to_talk", "wake_word", "continuous"}:
                    raise ValueError(f"Modalità vocale non valida: {mode}")
                self._mode = mode
            if voice_enabled is not None:
                self._voice_enabled = bool(voice_enabled)
            if mic_enabled is not None:
                self._mic_enabled = bool(mic_enabled)
            if push_to_talk_enabled is not None:
                self._push_to_talk_enabled = bool(push_to_talk_enabled)
            if wake_word_enabled is not None:
                self._wake_word_enabled = bool(wake_word_enabled)
            if follow_up_window_s is not None:
                self._follow_up_window_s = max(5.0, min(120.0, float(follow_up_window_s)))
            if silence_end_ms is not None:
                self._silence_end_ms = max(300, min(5000, int(silence_end_ms)))
            self._recompute_idle_state_locked()
            return self.snapshot_locked()

    def mute_emergency(self, reason: str = "kill_switch") -> dict[str, Any]:
        """Arresto immediato di ascolto/wake-word per Kill Switch o revoca privacy."""
        with self._lock:
            self._state = "muted"
            self._active_until_ts = 0.0
            self._wake_word_enabled = False
            self._last_trigger = reason
            return self.snapshot_locked()

    def on_wake_word_detected(self) -> dict[str, Any]:
        """Attiva la finestra conversazionale continua senza richiedere ripetizione della wake word."""
        with self._lock:
            if not self._privacy_allows_listening_locked() or not self._wake_word_enabled:
                return self.snapshot_locked()
            self._state = "active_listening"
            self._active_until_ts = time.monotonic() + self._follow_up_window_s
            self._last_trigger = "wake_word"
            return self.snapshot_locked()

    def handle_event(self, event: str) -> dict[str, Any]:
        """Gestisce transizioni del turno vocale garantendo PTT sempre disponibile."""
        ev = event.strip().lower()
        with self._lock:
            if not self._privacy_allows_listening_locked():
                self._state = "muted"
                return self.snapshot_locked()

            if ev == "ptt_start":
                # Push-to-Talk funziona SEMPRE in qualsiasi modalità (se mic/voce consentiti).
                self._state = "active_listening"
                self._last_trigger = "push_to_talk"
            elif ev == "ptt_end":
                self._state = "processing"
                self._turn_count += 1
            elif ev == "speech_end":
                self._state = "processing"
                self._turn_count += 1
            elif ev == "start_speaking":
                self._state = "speaking"
            elif ev == "barge_in":
                # Interruzione utente mentre JARVIS sta parlando -> torna subito in ascolto.
                self._state = "active_listening"
                if self._mode == "wake_word" or self._wake_word_enabled:
                    self._active_until_ts = time.monotonic() + self._follow_up_window_s
                self._last_trigger = "barge_in"
            elif ev == "finish_speaking":
                if self._mode == "continuous":
                    self._state = "active_listening"
                    self._active_until_ts = 0.0
                elif self._mode == "wake_word":
                    # Continuità multi-turno: NON serve ripetere «Jarvis» finché la finestra è attiva.
                    self._state = "active_listening"
                    self._active_until_ts = time.monotonic() + self._follow_up_window_s
                elif self._wake_word_enabled:
                    # Coesistenza PTT + Wake Word: dopo la risposta torna in ascolto wake word.
                    self._state = "wake_listening"
                    self._active_until_ts = 0.0
                else:
                    self._state = "idle"
                    self._active_until_ts = 0.0
            elif ev == "idle_tick":
                if (self._mode == "wake_word" or self._wake_word_enabled) and self._state == "active_listening":
                    if self._active_until_ts > 0 and time.monotonic() >= self._active_until_ts:
                        self._state = "wake_listening" if self._wake_word_enabled else "idle"
                        self._active_until_ts = 0.0
            elif ev == "reset":
                self._recompute_idle_state_locked()
            return self.snapshot_locked()

    def requires_wake_word_now(self) -> bool:
        with self._lock:
            if not (self._mode == "wake_word" or self._wake_word_enabled):
                return False
            if self._state == "active_listening":
                if self._active_until_ts == 0.0 or time.monotonic() < self._active_until_ts:
                    return False
            return True

    def snapshot_locked(self) -> dict[str, Any]:
        remaining = 0.0
        if (self._mode == "wake_word" or self._wake_word_enabled) and self._state == "active_listening" and self._active_until_ts > 0:
            remaining = max(0.0, self._active_until_ts - time.monotonic())
        return {
            "mode": self._mode,
            "state": self._state,
            "voice_enabled": self._voice_enabled,
            "mic_enabled": self._mic_enabled,
            "push_to_talk_enabled": self._push_to_talk_enabled,
            "wake_word_enabled": self._wake_word_enabled,
            "ptt_always_available": bool(
                self._voice_enabled and self._mic_enabled and self._push_to_talk_enabled
            ),
            "requires_wake_word_now": (self._mode == "wake_word" or self._wake_word_enabled) and not (self._state == "active_listening" and remaining > 0),
            "follow_up_window_s": self._follow_up_window_s,
            "follow_up_remaining_s": round(remaining, 1),
            "silence_end_ms": self._silence_end_ms,
            "turn_count": self._turn_count,
            "last_trigger": self._last_trigger,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self.snapshot_locked()
