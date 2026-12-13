import asyncio
import json
import logging
import ssl
from urllib.parse import urlsplit

import certifi
import requests

from .base import STTProvider
from .utils import connect_websocket, open_microphone, sleep_or_stop, teardown_microphone

logger = logging.getLogger("VerseViewSTT")

# Gladia v2 creates a session over HTTP and returns a short-lived WebSocket URL.
# Keep the host configurable because Gladia assigns workspaces to regions.
_DEFAULT_GLADIA_API_URL = "https://eu.api.gladia.io"
_GLADIA_MODEL_SOLARIA_1_LANGUAGES = {"ml"}


def _session_options(language: str) -> dict:
    """Build a Gladia v2 request for a supported VerseView language selection."""
    code = (language or "en").strip().lower().split("-")[0]
    if code in {"multi", "auto"}:
        return {
            "model": "solaria-1",
            # An empty language list preserves automatic detection across the
            # selected model's language set, matching the prior "multi" mode.
            "language_config": {"languages": [], "code_switching": True},
        }
    model = "solaria-1" if code in _GLADIA_MODEL_SOLARIA_1_LANGUAGES else "solaria-3"
    return {"model": model, "language_config": {"languages": [code]}}


def _http_error_details(response, api_key: str) -> str:
    """Return a bounded server error summary without echoing configured secrets."""
    try:
        payload = response.json()
    except (ValueError, requests.RequestException):
        payload = None
    if isinstance(payload, dict):
        detail = payload.get("message") or payload.get("error") or ""
        validation = payload.get("validation_errors")
        if isinstance(validation, list):
            detail = "; ".join(str(item) for item in validation[:3]) or detail
    else:
        detail = ""
    detail = str(detail or "").replace(api_key, "[redacted]")
    return " ".join(detail.split())[:240]


class GladiaProvider(STTProvider):
    """Gladia Connect live transcription provider.

    Creates a v2 live session with the configured key, streams raw PCM frames
    over the returned WebSocket URL, and emits the provider's partial/final
    transcript events through the existing VerseView callback interface.
    """

    async def stream_audio(
        self,
        mic_index: int,
        stop_event: asyncio.Event,
        on_transcript,
    ) -> None:
        import websockets  # lazy — not present in every build target

        api_key = (self.config.get("api_key") or "").strip()
        api_url = (self.config.get("api_url") or _DEFAULT_GLADIA_API_URL).strip().rstrip("/")
        language = (self.config.get("language") or "en").strip()
        rate = int(self.config.get("rate") or 16000)
        chunk = int(self.config.get("chunk") or 4096)
        tag = self.config.get("tag") or "[PRI-GL]"
        session_options = _session_options(language)

        if not api_key:
            logger.error("❌ Gladia API key missing — cannot start stream.")
            return
        try:
            parsed_api_url = urlsplit(api_url)
            valid_api_url = (
                parsed_api_url.scheme == "https"
                and bool(parsed_api_url.hostname)
                and not parsed_api_url.username
                and not parsed_api_url.password
                and not parsed_api_url.query
                and not parsed_api_url.fragment
                and (parsed_api_url.port is None or 0 < parsed_api_url.port <= 65535)
            )
        except ValueError:
            valid_api_url = False
        if not valid_api_url:
            logger.error("❌ Gladia API URL must be an HTTPS base URL without credentials or query data.")
            return
        if rate not in {8000, 16000, 32000, 44100, 48000}:
            logger.error(
                f"❌ Gladia does not accept the configured sample rate ({rate} Hz). "
                "Choose 8000, 16000, 32000, 44100, or 48000 Hz in Advanced Settings."
            )
            return

        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
        except RuntimeError as exc:
            logger.error(str(exc))
            return

        loop = asyncio.get_running_loop()
        session_url = None
        microphone_read_failed = False

        try:
            ssl_context = ssl.create_default_context(cafile=certifi.where())
        except Exception as exc:
            logger.error(
                f"Gladia TLS setup failed {tag} ({type(exc).__name__}); provider will not start"
            )
            teardown_microphone(audio, stream, chunk, rate)
            return

        def _read_audio():
            return stream.read(chunk, exception_on_overflow=False)

        async def _create_session():
            payload = {
                "encoding": "wav/pcm",
                "sample_rate": rate,
                "bit_depth": 16,
                "channels": 1,
                **session_options,
                "messages_config": {
                    "receive_partial_transcripts": True,
                    "receive_final_transcripts": True,
                    "receive_errors": True,
                },
            }

            def request_session():
                return requests.post(
                    f"{api_url}/v2/live",
                    headers={"x-gladia-key": api_key},
                    json=payload,
                    timeout=10,
                    verify=certifi.where(),
                )

            response = await loop.run_in_executor(None, request_session)
            if response.status_code >= 400:
                details = _http_error_details(response, api_key)
                retry_header = response.headers.get("Retry-After")
                try:
                    retry_after = (
                        min(60.0, max(1.0, float(retry_header)))
                        if retry_header is not None else None
                    )
                except (TypeError, ValueError):
                    retry_after = None
                response.close()
                raise _GladiaHTTPError(response.status_code, details, retry_after)
            try:
                data = response.json()
            except ValueError as exc:
                raise RuntimeError("Gladia returned an invalid session response.") from exc
            finally:
                response.close()
            url = data.get("url") if isinstance(data, dict) else None
            if not isinstance(url, str) or not url.startswith("wss://"):
                raise RuntimeError("Gladia did not return a secure WebSocket URL.")
            return url

        logger.info(
            f"🎤 {tag} Gladia v2 starting — language: {language.upper()} | "
            f"model: {session_options['model']} | sample rate: {rate} Hz"
        )
        try:
            while not stop_event.is_set():
                if session_url is None:
                    try:
                        session_url = await _create_session()
                    except asyncio.CancelledError:
                        raise
                    except _GladiaHTTPError as exc:
                        if exc.status in (401, 403):
                            logger.error(
                                "❌ Gladia rejected the API key or denied live access "
                                "(HTTP %s). Check the key and workspace region in Advanced Settings.",
                                exc.status,
                            )
                            break
                        if exc.status in (400, 402):
                            suffix = f" Detail: {exc.detail}" if exc.detail else ""
                            logger.error(
                                f"❌ Gladia could not create the live session "
                                f"(HTTP {exc.status}).{suffix}"
                            )
                            break
                        retry_delay = exc.retry_after or (30 if exc.status == 429 else 5)
                        logger.warning(
                            f"⚠️ Gladia session request failed (HTTP {exc.status}); "
                            f"retrying in {retry_delay:g}s."
                        )
                        await sleep_or_stop(stop_event, retry_delay)
                        continue
                    except requests.RequestException as exc:
                        logger.warning(
                            f"⚠️ Gladia session request failed ({type(exc).__name__}); "
                            "retrying in 5s."
                        )
                        await sleep_or_stop(stop_event, 5)
                        continue
                    except Exception as exc:
                        logger.error(
                            f"❌ Gladia session setup failed ({type(exc).__name__})."
                        )
                        break

                if stop_event.is_set():
                    break
                reconnect_delay = 3
                try:
                    async with connect_websocket(
                        websockets, session_url, {}, ssl=ssl_context
                    ) as ws:
                        logger.info(f"🎤 {tag} Gladia live session connected — {language.upper()}")
                        mic_failed = asyncio.Event()

                        async def send_audio():
                            try:
                                while not stop_event.is_set():
                                    try:
                                        raw = await loop.run_in_executor(None, _read_audio)
                                    except asyncio.CancelledError:
                                        raise
                                    except Exception as exc:
                                        mic_failed.set()
                                        logger.error(
                                            f"Gladia microphone read failed {tag} "
                                            f"({type(exc).__name__})"
                                        )
                                        return
                                    # V2 accepts raw little-endian PCM as a binary frame.
                                    await ws.send(raw)
                            except asyncio.CancelledError:
                                pass
                            except Exception as exc:
                                if not stop_event.is_set():
                                    logger.warning(
                                        f"Gladia audio stream ended {tag} "
                                        f"({type(exc).__name__})"
                                    )

                        async def receive_messages():
                            try:
                                async for message in ws:
                                    if not isinstance(message, str):
                                        continue
                                    try:
                                        data = json.loads(message)
                                    except (TypeError, ValueError):
                                        continue
                                    if not isinstance(data, dict):
                                        continue
                                    event_type = data.get("type")
                                    if event_type == "error":
                                        event_data = data.get("data")
                                        logger.warning(
                                            f"Gladia live event reported an error {tag} "
                                            f"({type(event_data).__name__})"
                                        )
                                        continue
                                    if event_type != "transcript":
                                        continue
                                    event = data.get("data")
                                    if not isinstance(event, dict):
                                        continue
                                    utterance = event.get("utterance")
                                    if not isinstance(utterance, dict):
                                        continue
                                    sentence = utterance.get("text")
                                    if not isinstance(sentence, str) or not sentence.strip():
                                        continue
                                    is_final = bool(event.get("is_final"))
                                    metadata = {
                                        "engine": "gladia",
                                        "tag": tag,
                                        "confidence": utterance.get("confidence"),
                                        "language": utterance.get("language", language),
                                        "time_begin": utterance.get("start"),
                                        "time_end": utterance.get("end"),
                                        "raw": data,
                                    }
                                    try:
                                        on_transcript(sentence.strip(), is_final, metadata)
                                    except Exception as exc:
                                        logger.debug(
                                            f"Gladia transcript callback failed {tag} "
                                            f"({type(exc).__name__})"
                                        )
                            except asyncio.CancelledError:
                                pass
                            except Exception as exc:
                                if not stop_event.is_set():
                                    logger.warning(
                                        f"Gladia receive stream ended {tag} "
                                        f"({type(exc).__name__})"
                                    )

                        sender = asyncio.create_task(send_audio())
                        receiver = asyncio.create_task(receive_messages())
                        stop_future = asyncio.create_task(stop_event.wait())
                        try:
                            await asyncio.wait(
                                {stop_future, sender, receiver},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if stop_event.is_set():
                                # Stop sending first, then keep receiving while
                                # Gladia flushes its final transcript events.
                                sender.cancel()
                                await asyncio.gather(sender, return_exceptions=True)
                                try:
                                    await asyncio.wait_for(
                                        ws.send(json.dumps({"type": "stop_recording"})),
                                        timeout=2,
                                    )
                                except Exception:
                                    pass
                                try:
                                    await asyncio.wait_for(receiver, timeout=5)
                                except asyncio.TimeoutError:
                                    receiver.cancel()
                        finally:
                            stop_future.cancel()
                            if not sender.done():
                                sender.cancel()
                            if not receiver.done():
                                receiver.cancel()
                            await asyncio.gather(
                                stop_future, sender, receiver, return_exceptions=True
                            )
                        if mic_failed.is_set():
                            microphone_read_failed = True
                            break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if stop_event.is_set():
                        break
                    response = getattr(exc, "response", None)
                    status = (
                        getattr(exc, "status_code", None)
                        or getattr(exc, "code", None)
                        or getattr(response, "status_code", None)
                    )
                    if status in (401, 4401):
                        # The session URL can expire or become unusable; create a
                        # fresh session on the next attempt.
                        session_url = None
                    elif status in (400, 403, 1008):
                        logger.error(
                            f"❌ Gladia refused this live session {tag} "
                            f"(code {status}); check the selected language, model, "
                            "and workspace region."
                        )
                        break
                    reconnect_delay = 30 if status == 4429 else 3
                    logger.warning(
                        f"Gladia WebSocket ended {tag} ({type(exc).__name__}); "
                        f"reconnecting in {reconnect_delay:g}s."
                    )
                if stop_event.is_set() or microphone_read_failed:
                    break
                await sleep_or_stop(stop_event, reconnect_delay)
        except asyncio.CancelledError:
            pass
        finally:
            logger.info(f"🛑 {tag} Gladia provider stopped.")
            teardown_microphone(audio, stream, chunk, rate)


class _GladiaHTTPError(RuntimeError):
    def __init__(self, status: int, detail: str = "", retry_after=None):
        self.status = status
        self.detail = detail
        self.retry_after = retry_after
        super().__init__(f"Gladia HTTP {status}")
