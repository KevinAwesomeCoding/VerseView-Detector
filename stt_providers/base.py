import asyncio
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import random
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
        self._stream_state_callback = None
        self._audio_level_callback = None
        self._last_level_report = 0.0
        self._retry_failures = 0
        self._connected_at = None
        self._permanent_failure = False

    def mark_stream_ready(self):
        """Signal selected-input capture readiness (not remote STT readiness)."""
        callback = self._stream_ready_callback
        if callback:
            callback()
        self.mark_stream_state("capture_ready")

    def mark_stream_state(self, state, **details):
        """Publish a bounded lifecycle transition without transcript or error text."""
        callback = self._stream_state_callback
        if callback:
            callback(state, details)

    def mark_connected(self):
        """Signal that the provider session/endpoint accepted this stream."""
        self._connected_at = time.monotonic()
        self.mark_stream_state("connected")

    def mark_connecting(self):
        self.mark_stream_state("connecting")

    def retry_delay(self, retry_after=None):
        """Return capped exponential backoff with small jitter and Retry-After floor."""
        if self._connected_at is not None and time.monotonic() - self._connected_at >= 30:
            self._retry_failures = 0
        self._connected_at = None
        self._retry_failures += 1
        base = min(30.0, 2.0 ** min(self._retry_failures, 5))
        jittered = base * random.uniform(.9, 1.1)
        server_delay = 0.0
        if retry_after is not None:
            try:
                server_delay = max(0.0, float(retry_after))
            except (TypeError, ValueError):
                try:
                    when = parsedate_to_datetime(str(retry_after))
                    if when.tzinfo is None: when = when.replace(tzinfo=timezone.utc)
                    server_delay = max(0.0, (when - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    server_delay = 0.0
        return max(jittered, min(server_delay, 86400.0))

    async def wait_before_retry(self, stop_event, retry_after=None):
        """Publish retry state and wait interruptibly; one provider loop owns retries."""
        delay = self.retry_delay(retry_after)
        self.mark_reconnecting(failure_count=self._retry_failures, retry_in=round(delay, 1),
                               retry_at=time.time() + delay,
                               degraded=self._retry_failures >= 5)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
            return False
        except asyncio.TimeoutError:
            return not stop_event.is_set()

    def mark_reconnecting(self, *, failure_count=0, retry_in=None, retry_at=None, degraded=False):
        self.mark_stream_state("reconnecting", failure_count=failure_count,
                               retry_in=retry_in, retry_at=retry_at, degraded=degraded)

    def mark_failed(self, *, permanent=False):
        self._permanent_failure = bool(permanent)
        self.mark_stream_state("failed", permanent=permanent)

    @staticmethod
    def is_permanent_error(error):
        """Recognize only well-known terminal auth/config/quota indicators."""
        text = str(error).lower()
        return any(token in text for token in (
            'unauthenticated', 'permission_denied', 'permission denied',
            'invalid_api_key', 'invalid api key', 'unauthorized',
            'http 401', 'http 403', 'invalid_argument', 'invalid argument',
            'resource_exhausted', 'hard quota', 'quota exceeded',
        ))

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
            # Any captured frame counts as input activity, including digital silence.
            self.mark_stream_state("receiving_audio")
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
