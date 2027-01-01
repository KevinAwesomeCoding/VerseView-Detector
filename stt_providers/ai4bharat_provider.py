"""Offline Malayalam recognition using a user-installed AI4Bharat NeMo model."""
import asyncio
import logging
import os
import tempfile
import wave
from pathlib import Path

from .base import STTProvider
from .utils import open_microphone, teardown_microphone

logger = logging.getLogger("VerseViewSTT")
_SEGMENT_SECONDS = 4


def load_local_model(model_path):
    path = Path(model_path).expanduser()
    if path.is_symlink() or not path.is_file() or path.suffix.lower() != ".nemo":
        raise ValueError("Choose an existing local AI4Bharat .nemo model file.")
    try:
        from nemo.collections.asr.models import EncDecHybridRNNTCTCBPEModel
    except ImportError as exc:
        raise RuntimeError("NeMo ASR is not installed in this Python environment.") from exc
    # restore_from loads the selected local artifact. It does not resolve a
    # Hugging Face name, sign in, download weights, or open a remote model API.
    model = EncDecHybridRNNTCTCBPEModel.restore_from(restore_path=str(path), map_location="cpu")
    model.freeze()
    model.cur_decoder = "rnnt"
    return model


def _write_wav(path, pcm, rate):
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm)


class AI4BharatProvider(STTProvider):
    """Local-only, Malayalam-only streaming adapter for the IndicConformer model."""

    async def stream_audio(self, mic_index, stop_event, on_transcript):
        if self.config.get("language") != "ml":
            logger.error("AI4Bharat IndicConformer is configured only for Malayalam.")
            self.mark_failed(permanent=True)
            return
        path = self.config.get("model_path") or ""
        rate, chunk = int(self.config.get("rate") or 16000), int(self.config.get("chunk") or 4096)
        tag = self.config.get("tag") or "[STT-I4B]"
        try:
            model = await asyncio.to_thread(load_local_model, path)
        except Exception as exc:
            logger.error("%s AI4Bharat local model is not ready (%s).", tag, type(exc).__name__)
            self.mark_failed(permanent=True)
            return
        try:
            audio, stream = open_microphone(mic_index, rate, chunk)
        except RuntimeError as exc:
            logger.error("%s", exc)
            return
        self.mark_stream_ready()
        self.mark_connected()
        loop = asyncio.get_running_loop()
        reads = max(1, int(rate * _SEGMENT_SECONDS / chunk))

        def read_chunk():
            pcm = stream.read(chunk, exception_on_overflow=False)
            self.report_audio_level(pcm)
            return pcm

        try:
            while not stop_event.is_set():
                frames = []
                for _ in range(reads):
                    if stop_event.is_set():
                        break
                    try:
                        frames.append(await loop.run_in_executor(None, read_chunk))
                    except Exception as exc:
                        logger.warning("%s local microphone read failed (%s).", tag, type(exc).__name__)
                        break
                if len(frames) != reads or stop_event.is_set():
                    break
                temp_path = None
                keep_until_inference_finishes = False
                try:
                    with tempfile.NamedTemporaryFile(prefix="verseview-audio-", suffix=".wav", delete=False) as tmp:
                        temp_path = tmp.name
                    await asyncio.to_thread(_write_wav, temp_path, b"".join(frames), rate)
                    inference = loop.run_in_executor(None, lambda target=temp_path: model.transcribe([target], batch_size=1, language_id="ml"))
                    try:
                        result = await asyncio.shield(inference)
                    except asyncio.CancelledError:
                        keep_until_inference_finishes = True
                        inference.add_done_callback(lambda _done, target=temp_path: Path(target).unlink(missing_ok=True))
                        raise
                    if result:
                        item = result[0]
                        text = (getattr(item, "text", None) or str(item)).strip()
                        if text and not stop_event.is_set():
                            on_transcript(text, True, {"tag": tag, "language": "ml"})
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("%s local AI4Bharat inference failed (%s).", tag, type(exc).__name__)
                finally:
                    if temp_path and not keep_until_inference_finishes:
                        try:
                            os.unlink(temp_path)
                        except OSError:
                            pass
        except asyncio.CancelledError:
            pass
        finally:
            teardown_microphone(audio, stream, chunk, rate)
