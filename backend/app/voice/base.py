"""Contratti astratti del sottosistema vocale locale di JARVIS.

Tutte le strutture audio sono progettate esclusivamente in memoria (``bytes``):
nessun percorso filesystem e nessuna scrittura automatica di audio su disco.
Le future implementazioni V3/V4 (STT, TTS, VAD, session manager) dovranno
implementare queste interfacce senza modificare ``ChatService`` o gli endpoint
conversazionali già esistenti.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

VoiceMode = Literal["push_to_talk", "wake_word", "continuous"]
VoiceComponentKind = Literal["stt", "tts", "vad"]
VoiceComponentStatus = Literal[
    "disabled",
    "unconfigured",
    "unavailable",
    "initializing",
    "ready",
    "error",
]
VoiceSystemStatus = Literal["disabled", "unconfigured", "degraded", "ready", "error"]


@dataclass(frozen=True, slots=True)
class AudioFormat:
    """Descrizione esplicita del formato PCM mantenuto in memoria."""

    sample_rate: int = 16000
    channels: int = 1
    sample_width_bytes: int = 2
    encoding: Literal["pcm_s16le", "pcm_f32le"] = "pcm_s16le"


@dataclass(frozen=True, slots=True)
class AudioBuffer:
    """Frame o clip audio in memoria (nessun file su disco)."""

    data: bytes
    format: AudioFormat = field(default_factory=AudioFormat)

    @property
    def duration_seconds(self) -> float:
        bytes_per_second = (
            self.format.sample_rate
            * self.format.channels
            * self.format.sample_width_bytes
        )
        if bytes_per_second <= 0:
            return 0.0
        return len(self.data) / bytes_per_second


@dataclass(frozen=True, slots=True)
class VoiceComponentHealth:
    """Stato reale di un singolo componente vocale (STT, TTS o VAD)."""

    kind: VoiceComponentKind
    provider: str
    status: VoiceComponentStatus
    configured: bool
    initialized: bool
    available: bool
    capabilities: tuple[str, ...] = field(default_factory=tuple)
    message: str = ""
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class TranscriptionRequest:
    """Richiesta di trascrizione Speech-to-Text da audio in memoria."""

    audio: AudioBuffer
    language: str | None = None


@dataclass(frozen=True, slots=True)
class TranscriptionResult:
    """Risultato testuale della trascrizione locale."""

    text: str
    provider: str
    language: str | None = None
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class SpeechSynthesisRequest:
    """Richiesta di sintesi Text-to-Speech destinata a output in memoria."""

    text: str
    language: str | None = None
    voice: str | None = None
    speed: float = 1.0


@dataclass(frozen=True, slots=True)
class SpeechSynthesisResult:
    """Risultato audio in memoria della sintesi vocale."""

    audio: AudioBuffer
    provider: str
    voice: str | None = None
    duration_ms: int = 0


@dataclass(frozen=True, slots=True)
class VadFrameResult:
    """Esito dell'analisi Voice Activity Detection su un frame in memoria."""

    is_speech: bool
    probability: float
    provider: str


@dataclass(frozen=True, slots=True)
class VoiceSessionInfo:
    """Metadati tecnici di una sessione vocale attiva (senza dati audio)."""

    session_id: str
    mode: VoiceMode
    conversation_id: str | None
    started_at: datetime
    active: bool = True


class VoiceComponent(ABC):
    """Contratto comune per inizializzazione, stato e rilascio risorse."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Identificativo stabile del provider (es. 'disabled', 'faster_whisper')."""

    @property
    @abstractmethod
    def kind(self) -> VoiceComponentKind:
        """Categoria del componente vocale ('stt', 'tts' o 'vad')."""

    @property
    @abstractmethod
    def initialized(self) -> bool:
        """Indica se il componente è stato realmente inizializzato."""

    @abstractmethod
    async def initialize(self) -> None:
        """Inizializza risorse locali in modo esplicito."""

    @abstractmethod
    async def check_health(self) -> VoiceComponentHealth:
        """Restituisce lo stato reale e non simulato del componente."""

    @abstractmethod
    async def aclose(self) -> None:
        """Rilascia in modo pulito le risorse allocate."""


class SpeechToTextProvider(VoiceComponent, ABC):
    """Interfaccia astratta per provider Speech-to-Text locali (es. faster-whisper)."""

    @property
    def kind(self) -> VoiceComponentKind:
        return "stt"

    @abstractmethod
    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        """Trascrive un buffer audio in memoria senza scriverlo su disco."""


class TextToSpeechProvider(VoiceComponent, ABC):
    """Interfaccia astratta per provider Text-to-Speech locali (es. Piper)."""

    @property
    def kind(self) -> VoiceComponentKind:
        return "tts"

    @abstractmethod
    async def synthesize(self, request: SpeechSynthesisRequest) -> SpeechSynthesisResult:
        """Sintetizza testo in un buffer audio in memoria."""

    @abstractmethod
    def synthesize_stream(self, request: SpeechSynthesisRequest) -> AsyncIterator[AudioBuffer]:
        """Restituisce chunk audio in memoria per futura riproduzione a bassa latenza."""


class VoiceActivityDetector(VoiceComponent, ABC):
    """Interfaccia astratta per rilevamento attività vocale (es. Silero VAD ONNX)."""

    @property
    def kind(self) -> VoiceComponentKind:
        return "vad"

    @abstractmethod
    async def detect(self, audio: AudioBuffer) -> VadFrameResult:
        """Stima la presenza di parlato in un frame audio in memoria."""

    @abstractmethod
    async def reset(self) -> None:
        """Azzera lo stato interno del detector tra turni vocali."""


class VoiceSessionManager(ABC):
    """Interfaccia astratta per coordinare future sessioni Push-to-Talk o continue."""

    @property
    @abstractmethod
    def active_session(self) -> VoiceSessionInfo | None:
        """Restituisce i metadati della sessione attiva, oppure ``None``."""

    @abstractmethod
    async def start_session(
        self,
        *,
        mode: VoiceMode,
        conversation_id: str | None = None,
    ) -> VoiceSessionInfo:
        """Avvia una sessione vocale senza registrare audio su disco."""

    @abstractmethod
    async def stop_session(self, session_id: str) -> None:
        """Termina una sessione vocale attiva e rilascia le risorse correlate."""

    @abstractmethod
    async def aclose(self) -> None:
        """Chiude eventuali sessioni residue alla terminazione del backend."""
