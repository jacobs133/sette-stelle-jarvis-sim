"""Provider vocali locali reali (Fase V3): STT, TTS, VAD, sessioni e catalog."""

from app.voice.providers.faster_whisper_stt import FasterWhisperSttProvider
from app.voice.providers.piper_tts import PiperTtsProvider
from app.voice.providers.session_manager import LocalVoiceSessionManager
from app.voice.providers.silero_vad import SileroVadProvider

__all__ = [
    "FasterWhisperSttProvider",
    "LocalVoiceSessionManager",
    "PiperTtsProvider",
    "SileroVadProvider",
]
