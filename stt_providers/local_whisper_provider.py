import asyncio
import io
import logging
from urllib.parse import urlsplit
import wave

from .base import STTProvider
from .utils import open_microphone, sleep_or_stop, teardown_microphone

logger = logging.getLogger("VerseViewSTT")

# Each audio segment posted to the Whisper endpoint is this many seconds long.
# 4 s gives Whisper enough phonetic context without excessive latency.
_SEGMENT_SECS = 4
_MAX_POST_ATTEMPTS = 3
_POST_RETRY_BACKOFF_SECS = (0.5, 1.0)


def _safe_endpoint_label(url: str) -> str:
    """Return only the endpoint origin so logs cannot expose URL credentials."""
    try:
        parsed = urlsplit(url)
        if not parsed.scheme or not parsed.hostname:
            return "<configured endpoint>"
        host = parsed.hostname
        if ":" in host:
            host = f"[{host}]"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        return f"{parsed.scheme}://{host}"
    except (TypeError, ValueError):
        return "<configured endpoint>"


def _build_wav_bytes(pcm_frames: bytes, rate: int, channels: int = 1) -> bytes:
    """Wrap raw PCM16LE bytes in a minimal WAV container.

    Returns the WAV as an in-memory bytes object suitable for multipart upload.
    """
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)          # 16-bit = 2 bytes per sample
        wf.setframerate(rate)
        wf.writeframes(pcm_frames)
    return buf.getvalue()


class LocalWhisperProvider(STTProvider):
    """Local Whisper STT provider — chunked audio buffer + HTTP POST.

    Buffers mic audio into fixed _SEGMENT_SECS-second WAV blobs and POSTs each
    one to a locally hosted Whisper endpoint (e.g. faster-whisper-server,
    whisper.cpp server, or any OpenAI-compatible /audio/transcriptions endpoint).

    All results are emitted as is_final=True because each POST covers a
    completed, non-overlapping audio segment.

    Buffer strategy
    ---------------
    For each segment:
      1.  Accumulate frames_per_segment = rate * _SEGMENT_SECS raw PCM reads.
      2.  Each read is `chunk` frames via run_in_executor so the event loop
          stays unblocked.
      3.  stop_event is checked between every read and between every segment.
      4.  When stop_event fires mid-segment, the partial buffer is discarded
          (a partial segment is too short for reliable Whisper transcription).
      5.  Transient POST and HTTP failures retry the same completed segment up
          to twice. Timeouts, permanent HTTP errors, and exhausted retries are
          logged and skipped without extra retry delay.

    Endpoint contract
    -----------------
    POST {endpoint}          if the configured URL already ends with a path
    POST {endpoint}/transcribe  as a fallback if no path is present

    Request:  multipart/form-data with field "file" = WAV bytes (filename audio.wav)
    Response: JSON with at least a "text" field, e.g.:
                {"text": "John chapter three verse sixteen"}
              Also accepts OpenAI-compatible {"choices": [{"text": "..."}]} shape.

    Config keys
    -----------
    endpoint  – base URL of the local Whisper server (required)
    rate      – PCM sample rate (default 16000)
    chunk     – PyAudio frames_per_buffer (default 4096)
    tag       – log-prefix string (default "[PRI-WH]")
    language  – language hint passed to the endpoint if supported (default "en");
                omitted for "multi" so the server can auto-detect
    model     – optional OpenAI-compatible model identifier (default "whisper-1")
    """

    async def stream_audio(
        self,
        mic_index: int,
        stop_event: asyncio.Event,
        on_transcript,
    ) -> None:
        # ── Lazy import — aiohttp is not guaranteed in every build target ───────
        try:
            import aiohttp
        except ImportError as _err:
            logger.error(
                f"❌ aiohttp not installed. "
                f"Run: pip install aiohttp  (detail: {_err})"
            )
            return

        # ── Config ──────────────────────────────────────────────────────────────
        endpoint = (self.config.get("endpoint") or "").strip()
        rate     = int(self.config.get("rate") or 16000)
        chunk    = int(self.config.get("chunk") or 4096)
        tag      = (self.config.get("tag") or "[PRI-WH]")
        language = (self.config.get("language") or "en").strip()
        model    = (self.config.get("model") or "whisper-1").strip()

        if not endpoint:
            logger.error(
                "❌ Local Whisper endpoint missing — cannot start stream. "
                "Set local_whisper_endpoint in Advanced Settings."
            )
            return

        # Validate and resolve the POST URL before opening the microphone.
        # If the caller already specified a full path (for example,
        # http://127.0.0.1:8080/transcribe), use it as-is; otherwise append
        # /transcribe to the base URL.
        try:
            _parsed = urlsplit(endpoint)
            _valid_endpoint = (
                _parsed.scheme.lower() in {"http", "https"}
                and bool(_parsed.hostname)
                and (_parsed.port is None or 0 < _parsed.port <= 65535)
            )
        except ValueError:
            _valid_endpoint = False
        if not _valid_endpoint:
            logger.error(
                f"❌ {tag} Local Whisper endpoint must be a valid HTTP or HTTPS URL."
            )
            return
        _path = _parsed.path.rstrip("/")
        if _path:
            post_url = _parsed._replace(path=_path).geturl()
        else:
            post_url = _parsed._replace(path="/transcribe").geturl()

        # ── Microphone ──────────────────────────────────────────────────────────
        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
        except RuntimeError as exc:
            logger.error(str(exc))
            return

        loop = asyncio.get_event_loop()

        # Number of PyAudio reads needed to fill one _SEGMENT_SECS window.
        reads_per_segment = max(1, int(rate * _SEGMENT_SECS / chunk))
        actual_segment_secs = (reads_per_segment * chunk) / rate

        def _read_audio():
            return stream.read(chunk, exception_on_overflow=False)

        logger.info(
            f"🎤 {tag} Local Whisper started — endpoint: "
            f"{_safe_endpoint_label(post_url)} | "
            f"segment: {actual_segment_secs:.1f}s | language: {language}"
        )

        # Single persistent aiohttp session for the duration of the run.
        connector = None
        session = None

        try:
            connector = aiohttp.TCPConnector(limit=2)
            session = aiohttp.ClientSession(connector=connector)

            while not stop_event.is_set():
                # ── Accumulate one audio segment ────────────────────────────────
                raw_frames: list[bytes] = []
                segment_complete = True

                for _ in range(reads_per_segment):
                    if stop_event.is_set():
                        segment_complete = False
                        break
                    try:
                        pcm = await loop.run_in_executor(None, _read_audio)
                        raw_frames.append(pcm)
                    except Exception as exc:
                        logger.warning(f"⚠️ {tag} mic read error: {exc}")
                        segment_complete = False
                        break

                if not segment_complete or not raw_frames:
                    break

                # ── Build WAV blob ───────────────────────────────────────────────
                pcm_bytes = b"".join(raw_frames)
                wav_bytes  = _build_wav_bytes(pcm_bytes, rate)

                # ── POST to Whisper endpoint ─────────────────────────────────────
                logger.debug(
                    f"⬆️ {tag} POSTing {len(wav_bytes) // 1024} KB "
                    f"({actual_segment_secs:.1f}s) to "
                    f"{_safe_endpoint_label(post_url)}"
                )

                raw_json = None
                for attempt in range(_MAX_POST_ATTEMPTS):
                    response_status = None
                    try:
                        form = aiohttp.FormData()
                        form.add_field(
                            "file",
                            wav_bytes,
                            filename="audio.wav",
                            content_type="audio/wav",
                        )
                        form.add_field("model", model)
                        # A multilingual session has no single reliable hint;
                        # omit it so compatible servers can detect the language.
                        if language.lower() != "multi":
                            form.add_field("language", language)

                        async with session.post(
                            post_url,
                            data=form,
                            timeout=aiohttp.ClientTimeout(total=30),
                        ) as resp:
                            if resp.status != 200:
                                response_status = resp.status
                            else:
                                raw_json = await resp.json(content_type=None)

                        if response_status is not None:
                            retryable = response_status in (408, 429) or response_status >= 500
                            if retryable and attempt + 1 < _MAX_POST_ATTEMPTS:
                                delay = _POST_RETRY_BACKOFF_SECS[attempt]
                                logger.warning(
                                    f"⚠️ {tag} Whisper endpoint returned HTTP "
                                    f"{response_status}; retrying segment in {delay:.1f}s"
                                )
                                await sleep_or_stop(stop_event, delay)
                                if stop_event.is_set():
                                    break
                                continue
                            logger.warning(
                                f"⚠️ {tag} Whisper endpoint returned HTTP "
                                f"{response_status}; skipping this segment."
                            )
                            break
                        break

                    except asyncio.CancelledError:
                        raise
                    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                        if isinstance(exc, asyncio.TimeoutError):
                            logger.warning(
                                f"⚠️ {tag} Whisper request timed out; "
                                "skipping this audio segment."
                            )
                            break
                        if attempt + 1 < _MAX_POST_ATTEMPTS and not stop_event.is_set():
                            delay = _POST_RETRY_BACKOFF_SECS[attempt]
                            logger.warning(
                                f"⚠️ {tag} Whisper request failed "
                                f"({type(exc).__name__}); "
                                f"retrying segment in {delay:.1f}s"
                            )
                            await sleep_or_stop(stop_event, delay)
                            if stop_event.is_set():
                                break
                            continue
                        logger.error(
                            f"❌ {tag} Cannot reach Whisper endpoint "
                            f"{_safe_endpoint_label(post_url)} "
                            f"({type(exc).__name__}). "
                            "Check that your local server is running."
                        )
                        break
                    except Exception as exc:
                        logger.error(
                            f"⚠️ {tag} Whisper POST error "
                            f"({type(exc).__name__}); skipping this segment."
                        )
                        break

                if raw_json is None:
                    continue
                if stop_event.is_set():
                    break

                # ── Extract transcript text ──────────────────────────────────────
                # Accept both the simple {"text": "..."} shape and the
                # OpenAI-compatible {"choices": [{"text": "..."}]} shape.
                sentence = ""
                if isinstance(raw_json, dict):
                    candidate = raw_json.get("text")
                    if not isinstance(candidate, str):
                        choices = raw_json.get("choices")
                        candidate = (
                            choices[0].get("text")
                            if isinstance(choices, list)
                            and choices
                            and isinstance(choices[0], dict)
                            else ""
                        )
                    if isinstance(candidate, str):
                        sentence = candidate.strip()

                if not sentence:
                    logger.debug(f"… {tag} empty segment (silence or noise)")
                    continue

                metadata = {
                    "engine":            "local_whisper",
                    "tag":               tag,
                    "chunk_duration_sec": actual_segment_secs,
                    "raw":               raw_json,
                }

                # extra marks this as transcript text so the GUI routes it to
                # the matching transcript pane.
                logger.info(f"📝 {tag} {sentence}", extra={"vv_transcript": True})
                on_transcript(sentence, True, metadata)

        except asyncio.CancelledError:
            pass

        finally:
            logger.info(f"🛑 {tag} Local Whisper provider stopped.")
            if session is not None:
                try:
                    await session.close()
                except Exception:
                    pass
            elif connector is not None:
                try:
                    await connector.close()
                except Exception:
                    pass
            teardown_microphone(audio, stream, chunk, rate)
