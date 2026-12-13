import asyncio
import base64
import logging
import re
import time

from .base import STTProvider
from .utils import open_microphone, sleep_or_stop, teardown_microphone

logger = logging.getLogger("VerseViewSTT")


# Substrings that signal Sarvam credit/quota exhaustion (case-insensitive).
_QUOTA_ERROR_CODES = {
    "insufficient_quota_error",
    "seat_budget_exhausted_error",
}
_QUOTA_SIGNALS = (
    "insufficient_quota",
    "seat_budget_exhausted",
    "quota exhausted",
    "quota exceeded",
    "credit balance",
    "no credits available",
)


def _error_code(exc):
    """Return a structured Sarvam error code when an SDK exposes one."""
    for value in (
        getattr(exc, "code", None),
        getattr(exc, "error_code", None),
    ):
        if isinstance(value, str) and value.strip():
            return value.strip().lower()

    for container in (
        getattr(exc, "body", None),
        getattr(exc, "data", None),
        getattr(exc, "error", None),
        getattr(exc, "response", None),
    ):
        if isinstance(container, dict):
            nested = container.get("error", container)
            if isinstance(nested, dict):
                code = nested.get("code") or nested.get("error_code")
                if isinstance(code, str) and code.strip():
                    return code.strip().lower()
        else:
            code = getattr(container, "code", None)
            if isinstance(code, str) and code.strip():
                return code.strip().lower()
    return None


def _status_code(exc):
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if status is None:
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
    try:
        return int(status)
    except (TypeError, ValueError):
        return None


def _message_has_status(message: str, status: int) -> bool:
    return re.search(rf"\b{status}\b", message) is not None


def _is_quota_error(exc) -> bool:
    """True when an exception looks like a Sarvam credit/quota exhaustion signal.

    Detects HTTP 402 directly and recognizes quota details on HTTP 429. A plain
    429 can also mean transient rate limiting or model capacity, so it should
    reconnect with backoff instead of switching API keys.
    """
    msg = str(exc).lower()
    status = _status_code(exc)
    code = _error_code(exc)
    if status == 402 or _message_has_status(msg, 402):
        return True
    if code in _QUOTA_ERROR_CODES:
        return True
    has_quota_detail = any(signal in msg for signal in _QUOTA_SIGNALS)
    # Sarvam also uses 429 for transient rate limits and model capacity; only
    # treat that status as a key-quota failure when the response says so.
    return has_quota_detail and (
        status in (None, 429) or _message_has_status(msg, 429)
    )


def _is_auth_error(exc) -> bool:
    """Recognize permanent Sarvam credential/access failures without logging keys."""
    if _status_code(exc) in (401, 403):
        return True
    if _error_code(exc) in {"invalid_api_key_error", "invalid_subscription_key"}:
        return True
    message = str(exc).lower()
    return (
        _message_has_status(message, 401)
        or _message_has_status(message, 403)
        or any(signal in message for signal in (
            "forbidden", "unauthorized", "invalid_api_key_error",
            "invalid_subscription_key",
        ))
    )


class SarvamProvider(STTProvider):
    """Sarvam AI (saaras:v3) real-time streaming provider for Malayalam.

    Handles WebSocket connect/reconnect, PCM audio delivery, keepalive,
    post-reconnect cooldown, degenerate-chunk filtering, and primary→backup
    API-key fallback on credit/quota exhaustion.

    Malayalam-specific pipeline steps (translation, logging, verse detection)
    are intentionally left to the transcript handler in the main file so that
    verse-detection logic stays co-located with all other engine handlers.

    Config keys:
        api_key           – primary Sarvam API subscription key
        api_key_backup    – backup/personal key used for the rest of the session
                             once the primary key hits a credit/quota error
        on_key_switch     – optional callable() invoked once when the provider
                             switches from the primary key to the backup key
                             (lets the main module flag which key is active)
        language_code     – BCP-47 code, e.g. "ml-IN" (default)
        transliteration   – bool; True → "translit" mode (Manglish output),
                             False → "transcribe" mode (native Malayalam)
        rate              – PCM sample rate (e.g. 16000)
        chunk             – PyAudio frames_per_buffer
        tag               – log-prefix string, e.g. "[PRI-ML]"
        drop_fn           – optional callable(text, tag) → bool;
                             if it returns True the raw sentence is discarded
                             before the handler is invoked (avoids a translation
                             API call on degenerate/repetition garbage)

    Fallback behaviour:
        The primary key is used first. On the first credit/quota error it swaps
        to the backup key and reconnects immediately, logging a warning. It never
        switches back during the same session. If the backup key also hits a
        quota error (or no backup key is configured), it logs an error and stops
        the stream gracefully without crashing. No other engine is affected.
    """

    async def stream_audio(
        self,
        mic_index: int,
        stop_event: asyncio.Event,
        on_transcript,
    ) -> None:
        import base64  # noqa: F811 (already at module level, re-import is harmless)
        try:
            from sarvamai import AsyncSarvamAI
        except ImportError as _err:
            logger.error(
                f"❌ sarvamai SDK not installed. "
                f"Run: pip install sarvamai  (detail: {_err})"
            )
            return

        api_key_primary = (self.config.get("api_key") or "").strip()
        api_key_backup  = (self.config.get("api_key_backup") or "").strip()
        on_key_switch   = self.config.get("on_key_switch")  # optional callable()
        language_code   = (self.config.get("language_code") or "ml-IN").strip()
        transliteration = bool(self.config.get("transliteration"))
        rate            = int(self.config.get("rate") or 16000)
        chunk           = int(self.config.get("chunk") or 4096)
        tag             = (self.config.get("tag") or "[PRI-ML]")
        drop_fn         = self.config.get("drop_fn")    # optional callable(text, tag) -> bool

        if not api_key_primary:
            logger.error("❌ Sarvam API key missing — cannot start stream.")
            return

        # Open microphone — bail early if the device is unavailable.
        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
        except RuntimeError as exc:
            logger.error(str(exc))
            return

        # Sarvam expects half-second PCM bursts; we batch CHUNK-sized reads.
        _chunks_per_burst = max(1, int(rate * 0.5 / chunk))

        def _read_burst_blocking():
            frames = []
            for _ in range(_chunks_per_burst):
                frames.append(stream.read(chunk, exception_on_overflow=False))
            return b"".join(frames)

        loop = asyncio.get_event_loop()

        # ── Active-key state ───────────────────────────────────────────────────
        # Starts on the primary key. Switches to backup exactly once, on the first
        # credit/quota error, and never switches back for the rest of the session.
        using_backup = False
        active_key   = api_key_primary
        try:
            client = AsyncSarvamAI(api_subscription_key=active_key)
        except Exception as exc:
            logger.error(
                f"Sarvam client setup failed {tag} ({type(exc).__name__}); "
                "provider will not start"
            )
            teardown_microphone(audio, stream, chunk, rate)
            return

        def _activate_backup(reason):
            nonlocal using_backup, active_key, client
            try:
                backup_client = AsyncSarvamAI(api_subscription_key=api_key_backup)
            except Exception as switch_exc:
                logger.error(
                    f"Sarvam backup client setup failed {tag} "
                    f"({type(switch_exc).__name__}); stopping provider"
                )
                return False
            logger.warning(f"⚠️ Sarvam {reason} — switching to backup key")
            using_backup = True
            active_key = api_key_backup
            client = backup_client
            if callable(on_key_switch):
                try:
                    on_key_switch()
                except Exception:
                    pass
            return True

        # Per-session reconnect cooldown — stored as a one-element list so inner
        # coroutine closures can mutate it without a global declaration.
        _ignore_until = [0.0]
        transient_attempt = 0

        mode_label = "translit/Manglish" if transliteration else "transcribe/Malayalam"
        mode_param = "translit" if transliteration else "transcribe"

        try:
            while not stop_event.is_set():
                # Holder for a quota error flagged by a child task this iteration.
                _quota_err = [None]

                logger.info(
                    f"Connecting to Sarvam AI "
                    f"({'backup' if using_backup else 'primary'} key)..."
                )
                try:
                    async with client.speech_to_text_streaming.connect(
                        model="saaras:v3",
                        # mode controls output format:
                        #   "transcribe" → native Malayalam text (default for sermons)
                        #   "translit"   → Roman/Manglish script
                        mode=mode_param,
                        language_code=language_code,
                        sample_rate=rate,
                        # high_vad_sensitivity=True: ~0.5s silence commits a segment;
                        # appropriate for sermon pacing (natural breath pause > 0.5s).
                        high_vad_sensitivity=True,
                        vad_signals=False,
                        input_audio_codec="pcm_s16le",
                    ) as ws:
                        logger.info(
                            f"Sarvam AI connected — {language_code} saaras:v3 "
                            f"({mode_label}, {'backup' if using_backup else 'primary'} key)"
                        )
                        transient_attempt = 0
                        # Discard 3 s of audio after every (re)connect to avoid
                        # the model transcribing mid-sentence noise at the boundary.
                        _ignore_until[0] = time.time() + 3.0
                        logger.info("⏳ Ignoring post-reconnect audio (3s cooldown)")
                        microphone_read_failed = asyncio.Event()

                        # ── send_audio ─────────────────────────────────────────
                        async def send_audio():
                            try:
                                while not stop_event.is_set():
                                    try:
                                        burst = await loop.run_in_executor(
                                            None, _read_burst_blocking
                                        )
                                    except asyncio.CancelledError:
                                        raise
                                    except Exception as read_exc:
                                        microphone_read_failed.set()
                                        logger.error(
                                            f"Sarvam microphone read failed {tag} "
                                            f"({type(read_exc).__name__})"
                                        )
                                        return
                                    try:
                                        await ws.transcribe(
                                            audio=base64.b64encode(burst).decode("utf-8")
                                        )
                                    except Exception as _send_exc:
                                        if _is_quota_error(_send_exc):
                                            _quota_err[0] = _send_exc
                                            logger.warning(
                                                f"⚠️ {tag} Sarvam quota error on send "
                                                f"— flagging key fallback"
                                            )
                                            break
                                        logger.warning(
                                            f"⚠️ {tag} send error "
                                            f"({type(_send_exc).__name__}) — "
                                            f"stopping sender; outer loop reconnects"
                                        )
                                        break
                            except asyncio.CancelledError:
                                pass
                            except Exception as exc:
                                if _is_quota_error(exc):
                                    _quota_err[0] = exc
                                else:
                                    logger.error(
                                        f"Sarvam send error {tag} "
                                        f"({type(exc).__name__})"
                                    )

                        # ── keepalive ──────────────────────────────────────────
                        # Sarvam's WebSocket drops idle connections after ~30 s.
                        # Sending a silent burst every 25 s keeps the session alive
                        # without producing false transcript events.
                        async def keepalive():
                            _silence = b"\x00" * chunk * 2
                            try:
                                while not stop_event.is_set():
                                    try:
                                        await asyncio.wait_for(
                                            stop_event.wait(), timeout=25
                                        )
                                        break  # stop_event fired
                                    except asyncio.TimeoutError:
                                        pass
                                    if stop_event.is_set():
                                        break
                                    try:
                                        await ws.transcribe(
                                            audio=base64.b64encode(_silence).decode("utf-8")
                                        )
                                    except Exception:
                                        pass
                            except asyncio.CancelledError:
                                pass
                            except Exception:
                                pass

                        # ── recv_transcripts ───────────────────────────────────
                        async def recv_transcripts():
                            try:
                                async for message in ws:
                                    try:
                                        # Bug 7: SDK returns SpeechToTextStreamingResponse
                                        # objects, not plain dicts.
                                        if isinstance(message, dict):
                                            raw = message.get(
                                                "transcript", message.get("text", "")
                                            )
                                        else:
                                            raw = (
                                                getattr(message.data, "transcript", "")
                                                if hasattr(message, "data")
                                                else getattr(
                                                    message,
                                                    "transcript",
                                                    getattr(message, "text", ""),
                                                )
                                            )

                                        raw = str(raw).strip()
                                        if not raw or raw == "None":
                                            continue

                                        # Post-reconnect cooldown: discard boundary noise.
                                        if time.time() < _ignore_until[0]:
                                            continue

                                        # Degenerate-chunk guard — applied before calling
                                        # the handler so a translation API call is not
                                        # wasted on hallucination garbage.
                                        if drop_fn and drop_fn(raw, tag):
                                            continue

                                        on_transcript(
                                            raw,
                                            True,   # Sarvam fires per utterance — always final
                                            {
                                                "mode":        mode_param,
                                                "language":    language_code,
                                                "tag":         tag,
                                            },
                                        )

                                    except Exception as exc:
                                        logger.error(
                                            f"Sarvam message error {tag} "
                                            f"({type(exc).__name__})"
                                        )

                            except asyncio.CancelledError:
                                pass
                            except Exception as exc:
                                if _is_quota_error(exc):
                                    _quota_err[0] = exc
                                elif not stop_event.is_set():
                                    logger.warning(
                                        f"Sarvam session ended {tag}, "
                                        f"reconnecting ({type(exc).__name__})"
                                    )

                        # ── run until stop, session drop, or quota error ───────
                        sender   = asyncio.create_task(send_audio())
                        pinger   = asyncio.create_task(keepalive())
                        receiver = asyncio.create_task(recv_transcripts())
                        stop_future = asyncio.create_task(stop_event.wait())

                        # Wake on stop, on the receiver ending, OR on the sender
                        # ending (a send-side quota error must reconnect/fall back
                        # promptly even while the receiver is still idle-waiting).
                        try:
                            await asyncio.wait(
                                {stop_future, receiver, sender},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                        finally:
                            stop_future.cancel()
                            sender.cancel()
                            pinger.cancel()
                            receiver.cancel()
                            await asyncio.gather(
                                stop_future, sender, pinger, receiver,
                                return_exceptions=True,
                            )

                        if stop_event.is_set():
                            break
                        if microphone_read_failed.is_set():
                            logger.error(
                                f"Sarvam microphone read failed {tag}; stopping provider"
                            )
                            break

                        # A child task flagged credit/quota exhaustion — route it
                        # through the unified handler below to swap keys or stop.
                        if _quota_err[0] is not None:
                            raise _quota_err[0]

                        logger.info("🔄 Sarvam session ended. Reconnecting in 2s...")
                        await sleep_or_stop(stop_event, 2)

                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    if stop_event.is_set():
                        break

                    # Invalid/missing keys are permanent on this connection.
                    # Try the configured backup once, then stop instead of
                    # reconnecting forever with credentials the service rejects.
                    if _is_auth_error(exc):
                        if not using_backup and api_key_backup:
                            if _activate_backup("primary key was rejected"):
                                continue
                            break
                        logger.error(
                            "❌ Sarvam rejected the configured API key or denied "
                            "streaming access (HTTP 403). Check Advanced Settings."
                        )
                        break

                    # ── Credit / quota exhaustion → key fallback ───────────────
                    if _is_quota_error(exc):
                        if not using_backup:
                            if not api_key_backup:
                                logger.error(
                                    "❌ Sarvam primary key exhausted and no backup "
                                    "key configured — stopping Sarvam stream."
                                )
                                break
                            if not _activate_backup("primary key exhausted"):
                                break
                            # Reconnect immediately with the backup key (no retry wait).
                            continue
                        else:
                            logger.error(
                                "❌ Sarvam backup key also failed — stopping Sarvam stream"
                            )
                            break

                    # ── Non-quota error — generic transient retry ──────────────
                    retry_delay = min(5 * (2 ** transient_attempt), 60)
                    transient_attempt = min(transient_attempt + 1, 5)
                    logger.error(
                        f"Sarvam error ({type(exc).__name__}); "
                        f"retrying in {retry_delay}s..."
                    )
                    await sleep_or_stop(stop_event, retry_delay)

        finally:
            teardown_microphone(audio, stream, chunk, rate)
