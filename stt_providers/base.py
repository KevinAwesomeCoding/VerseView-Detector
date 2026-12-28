import asyncio
import math
import struct
import time
from abc import ABC, abstractmethod
from typing import Callable, Dict, Any

class STTProvider(ABC):
    """
    Abstract Base Class for all STT providers.
    Isolates engine-specific connection, audio streaming, and transcription logic.
    """
    def __init__(self, config: Dict[str, Any]):
        """
        Initialize with a config dictionary containing engine-specific settings.
        e.g. {'api_key': '...', 'language': 'en', 'rate': 16000, 'chunk': 4096}
        """
        self.config = config
        self._stream_ready_callback = None
        self._audio_level_callback = None
        self._last_level_report = 0.0

    def mark_stream_ready(self):
        """Signal that this provider opened its selected input for capture."""
        callback = self._stream_ready_callback
        if callback:
            callback()

    def report_audio_level(self, pcm):
        """Report a throttled RMS sample from audio already read for recognition."""
        callback = self._audio_level_callback
        now = time.monotonic()
        if not callback or now - self._last_level_report < .5 or not pcm:
            return
        self._last_level_report = now
        count = min(len(pcm) // 2, 128)
        try:
            samples = (item[0] for item in struct.iter_unpack('<h', memoryview(pcm)[:count * 2]))
            squares = [sample * sample for sample in samples]
            if not squares:
                return
            rms = math.sqrt(sum(squares) / len(squares)) / 32768
            callback({'level_dbfs': round(max(-90.0, 20 * math.log10(max(rms, 1e-5))), 1),
                      'frames': len(pcm) // 2, 'sampled_at': time.time()})
        except (TypeError, ValueError, struct.error):
            return

    @abstractmethod
    async def stream_audio(
        self,
        mic_index: int,
        stop_event: asyncio.Event,
        on_transcript: Callable[[str, bool, dict], None]
    ):
        """
        Connects to the microphone and STT backend.
        
        Args:
            mic_index: The PyAudio device index to read from.
            stop_event: An asyncio.Event indicating when to stop the stream.
            on_transcript: Callback fired when a transcript is received.
                           Signature: (sentence: str, is_final: bool, metadata: dict)
        """
        pass
