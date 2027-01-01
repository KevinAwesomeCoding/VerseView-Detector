import asyncio
import json
import logging
import ssl

import certifi

from .base import STTProvider
from .utils import open_microphone, teardown_microphone

logger = logging.getLogger("VerseViewSTT")


def gladia_live_url(region):
    if region not in ("eu1", "us1"):
        raise ValueError("Gladia region must be eu1 or us1.")
    return f"https://{region}.api.gladia.io/v2/live"


def gladia_init_payload(language, rate):
    if language not in ("en", "ml", "hi"):
        raise ValueError("Gladia requires a supported single language.")
    return {
        "model": "solaria-3",
        "encoding": "wav/pcm",
        "sample_rate": int(rate),
        "bit_depth": 16,
        "channels": 1,
        "language_config": {"languages": [language], "code_switching": False},
        "messages_config": {
            "receive_partial_transcripts": True,
            "receive_lifecycle_events": True,
        },
    }


def parse_gladia_message(raw, tag="[STT]"):
    """Return a transcript event from a Gladia Connect V2 JSON message."""
    try:
        message = json.loads(raw) if isinstance(raw, (str, bytes, bytearray)) else raw
    except (ValueError, TypeError, UnicodeDecodeError):
        return None
    if not isinstance(message, dict) or message.get("type") != "transcript":
        return None
    data = message.get("data")
    if not isinstance(data, dict):
        return None
    utterance = data.get("utterance")
    if not isinstance(utterance, dict):
        return None
    sentence = utterance.get("text")
    if not isinstance(sentence, str) or not sentence.strip():
        return None
    is_final = data.get("is_final") is True
    language = utterance.get("language")
    if not isinstance(language, str):
        language = data.get("language")
    metadata = {"engine": "gladia", "tag": tag, "language": language or "unknown"}
    confidence = utterance.get("confidence")
    if isinstance(confidence, (int, float)) and not isinstance(confidence, bool):
        metadata["confidence"] = confidence
    return sentence.strip(), is_final, metadata


class GladiaProvider(STTProvider):
    """Gladia Connect V2 live transcription with session creation and resume."""

    async def stream_audio(self, mic_index, stop_event, on_transcript):
        import aiohttp
        import websockets

        api_key = (self.config.get("api_key") or "").strip()
        language = (self.config.get("language") or "en").strip().lower()
        region = self.config.get("region") or "eu1"
        rate = int(self.config.get("rate") or 16000)
        chunk = int(self.config.get("chunk") or 4096)
        tag = self.config.get("tag") or "[PRI-GL]"
        if not api_key:
            logger.error("Gladia API key missing; configure it in private settings.")
            self.mark_failed(permanent=True)
            return
        try:
            api_url = gladia_live_url(region)
            payload = gladia_init_payload(language, rate)
        except ValueError as exc:
            logger.error("Gladia settings are invalid: %s", exc)
            return
        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
            self.mark_stream_ready()
        except RuntimeError as exc:
            logger.error(str(exc))
            return

        loop = asyncio.get_running_loop()
        ssl_context = ssl.create_default_context(cafile=certifi.where())

        def read_audio():
            data = stream.read(chunk, exception_on_overflow=False)
            self.report_audio_level(data)
            return data

        try:
            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as http:
                while not stop_event.is_set():
                    try:
                        self.mark_connecting()
                        async with http.post(api_url, headers={"x-gladia-key": api_key},
                                             json=payload, ssl=ssl_context) as response:
                            if response.status not in (200, 201):
                                status = response.status
                                logger.warning("Gladia V2 session initialization failed (HTTP %s).", status)
                                if status in (401, 403):
                                    self.mark_failed(permanent=True)
                                    return
                                if not await self.wait_before_retry(stop_event, response.headers.get('Retry-After')):
                                    return
                                continue
                            initialized = await response.json()
                        websocket_url = initialized.get("url") if isinstance(initialized, dict) else None
                        if not isinstance(websocket_url, str) or not websocket_url.startswith("wss://"):
                            logger.warning("Gladia V2 did not return a secure websocket URL.")
                            self.mark_failed(permanent=True)
                            return

                        try:
                            async with websockets.connect(websocket_url, ssl=ssl_context,
                                                          open_timeout=15, close_timeout=3) as ws:
                                self.mark_connected()
                                logger.info("Gladia V2 connected (%s, %s).", region.upper(), language.upper())

                                async def sender():
                                    while not stop_event.is_set():
                                        pcm = await loop.run_in_executor(None, read_audio)
                                        if stop_event.is_set():
                                            break
                                        await ws.send(pcm)

                                async def receiver():
                                    async for raw in ws:
                                        event = parse_gladia_message(raw, tag)
                                        if event:
                                            on_transcript(*event[:2], event[2])
                                        else:
                                            try:
                                                item = json.loads(raw) if isinstance(raw, str) else raw
                                            except (ValueError, TypeError, UnicodeDecodeError):
                                                continue
                                            if isinstance(item, dict) and item.get("type") == "error":
                                                logger.warning("Gladia V2 session reported an error.")
                                                return
                                            if isinstance(item, dict) and item.get("type") == "end_session":
                                                return

                                send_task = asyncio.create_task(sender())
                                receive_task = asyncio.create_task(receiver())
                                stop_task = asyncio.create_task(stop_event.wait())
                                try:
                                    done, _ = await asyncio.wait(
                                        {send_task, receive_task, stop_task},
                                        return_when=asyncio.FIRST_COMPLETED,
                                    )
                                    if stop_task in done and not receive_task.done():
                                        try:
                                            await ws.send(json.dumps({"type": "stop_recording"}))
                                            await asyncio.wait_for(receive_task, timeout=8)
                                        except Exception:
                                            pass
                                    elif receive_task in done and not stop_event.is_set():
                                        await receive_task
                                finally:
                                    for task in (send_task, receive_task, stop_task):
                                        if not task.done():
                                            task.cancel()
                                    await asyncio.gather(send_task, receive_task, stop_task,
                                                         return_exceptions=True)
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            if not stop_event.is_set():
                                logger.warning("Gladia V2 connection ended (%s).", type(exc).__name__)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if not stop_event.is_set():
                            logger.warning("Gladia V2 session failed (%s).", type(exc).__name__)
                    if not stop_event.is_set():
                        await self.wait_before_retry(stop_event)
        except asyncio.CancelledError:
            pass
        finally:
            teardown_microphone(audio, stream, chunk, rate)
