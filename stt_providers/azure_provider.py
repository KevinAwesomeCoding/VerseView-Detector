"""Azure Speech real-time recognition for English and Malayalam."""
import asyncio
import logging

from .base import STTProvider
from .utils import open_microphone, teardown_microphone

logger = logging.getLogger("VerseViewSTT")


class AzureSpeechProvider(STTProvider):
    async def stream_audio(self, mic_index, stop_event, on_transcript):
        try:
            import azure.cognitiveservices.speech as speechsdk
        except ImportError:
            logger.error("Azure Speech SDK is not installed. Install azure-cognitiveservices-speech to use this provider.")
            self.mark_failed(permanent=True)
            return

        key = (self.config.get("api_key") or "").strip()
        region = (self.config.get("region") or "").strip()
        language = (self.config.get("language") or "en").strip().lower()
        locale = {"en": "en-US", "ml": "ml-IN"}.get(language)
        if not key or not region or not locale:
            logger.error("Azure Speech requires a key, region, and supported English or Malayalam selection.")
            self.mark_failed(permanent=True)
            return
        rate = int(self.config.get("rate") or 16000)
        chunk = int(self.config.get("chunk") or 4096)
        tag = self.config.get("tag") or "[STT-AZ]"
        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
        except RuntimeError as exc:
            logger.error("%s", exc)
            return
        self.mark_stream_ready()

        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        push_stream = None
        recognizer = None
        reader = None
        try:
            speech_config = speechsdk.SpeechConfig(subscription=key, region=region)
            speech_config.speech_recognition_language = locale
            fmt = speechsdk.audio.AudioStreamFormat(samples_per_second=rate, bits_per_sample=16, channels=1)
            push_stream = speechsdk.audio.PushAudioInputStream(stream_format=fmt)
            audio_config = speechsdk.audio.AudioConfig(stream=push_stream)
            recognizer = speechsdk.SpeechRecognizer(speech_config=speech_config, audio_config=audio_config)

            def recognized(_sender, event):
                result = event.result
                text = (getattr(result, "text", "") or "").strip()
                if text:
                    loop.call_soon_threadsafe(queue.put_nowait, (text, {"tag": tag, "language": language}))

            recognizer.recognized.connect(recognized)
            self.mark_connecting()
            recognizer.start_continuous_recognition_async().get()
            self.mark_connected()

            def read_and_push():
                while not stop_event.is_set():
                    try:
                        pcm = stream.read(chunk, exception_on_overflow=False)
                    except Exception:
                        return
                    self.report_audio_level(pcm)
                    if stop_event.is_set():
                        return
                    push_stream.write(pcm)

            reader = asyncio.create_task(asyncio.to_thread(read_and_push))
            while not stop_event.is_set():
                try:
                    text, metadata = await asyncio.wait_for(queue.get(), timeout=.5)
                except asyncio.TimeoutError:
                    continue
                on_transcript(text, True, metadata)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            if self.is_permanent_error(exc):
                self.mark_failed(permanent=True)
            logger.error("%s Azure Speech session failed (%s).", tag, type(exc).__name__)
        finally:
            if reader and not reader.done():
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            if recognizer:
                try:
                    await asyncio.to_thread(lambda: recognizer.stop_continuous_recognition_async().get())
                except Exception:
                    pass
            if push_stream:
                try:
                    push_stream.close()
                except Exception:
                    pass
            teardown_microphone(audio, stream, chunk, rate)
