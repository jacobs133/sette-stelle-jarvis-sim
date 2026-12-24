"""Infrastruttura vocale modulare di JARVIS (Fase V2).

Fornisce contratti astratti, provider disabilitati espliciti, registro centrale
senza singleton globali, schemi Pydantic e ``VoiceService``. Non avvia alcuna
registrazione microfono, sintesi vocale, WebSocket o scrittura audio su disco.
"""

from app.voice.base import (
    AudioBuffer,
    AudioFormat,
    SpeechSynthesisRequest,
    SpeechSynthesisResult,
    SpeechToTextProvider,
    TextToSpeechProvider,
    TranscriptionRequest,
    TranscriptionResult,
    VadFrameResult,
    VoiceActivityDetector,
    VoiceComponent,
    VoiceComponentHealth,
    VoiceComponentKind,
    VoiceComponentStatus,
    VoiceMode,
    VoiceSessionInfo,
    VoiceSessionManager,
    VoiceSystemStatus,
)
from app.voice.disabled import (
    DisabledSpeechToTextProvider,
    DisabledTextToSpeechProvider,
    DisabledVoiceActivityDetector,
    DisabledVoiceSessionManager,
)
from app.voice.registry import VoiceRegistry, build_default_voice_registry
from app.voice.schemas import VoiceComponentHealthResponse, VoiceHealthResponse
from app.voice.service import VoiceService

__all__ = [
    "AudioBuffer",
    "AudioFormat",
    "DisabledSpeechToTextProvider",
    "DisabledTextToSpeechProvider",
    "DisabledVoiceActivityDetector",
    "DisabledVoiceSessionManager",
    "SpeechSynthesisRequest",
    "SpeechSynthesisResult",
    "SpeechToTextProvider",
    "TextToSpeechProvider",
    "TranscriptionRequest",
    "TranscriptionResult",
    "VadFrameResult",
    "VoiceActivityDetector",
    "VoiceComponent",
    "VoiceComponentHealth",
    "VoiceComponentHealthResponse",
    "VoiceComponentKind",
    "VoiceComponentStatus",
    "VoiceHealthResponse",
    "VoiceMode",
    "VoiceRegistry",
    "VoiceService",
    "VoiceSessionInfo",
    "VoiceSessionManager",
    "VoiceSystemStatus",
    "build_default_voice_registry",
]
