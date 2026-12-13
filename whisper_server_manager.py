import subprocess
import sys
import time
import os
import threading
import logging
import requests

logger = logging.getLogger("VerseViewSTT")


def _get_python_executable() -> str:
    """
    Return a real Python interpreter path for spawning child processes.

    When running as a PyInstaller frozen bundle, sys.executable points to the
    app bundle itself (the .app on macOS / the .exe on Windows) — NOT a Python
    interpreter. Spawning [sys.executable, ...] from a frozen build therefore
    re-launches the whole app instead of running the intended module. This
    locates a real interpreter to spawn instead. From source, sys.executable is
    already correct.
    """
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", "")
        candidates = [
            os.path.join(meipass, "python"),
            os.path.join(meipass, "python3"),
            "/usr/bin/python3",
            "/usr/local/bin/python3",
            "/opt/homebrew/bin/python3",
        ]
        for c in candidates:
            if c and os.path.isfile(c) and os.access(c, os.X_OK):
                return c
        # Last resort: resolve a real interpreter from PATH.
        import shutil
        for name in ("python3", "python"):
            found = shutil.which(name)
            if found:
                return found
        return "python3"
    return sys.executable


WHISPER_PORT = 8000   # faster-whisper-server default
WHISPER_ENDPOINT_BASE = f"http://127.0.0.1:{WHISPER_PORT}"
WHISPER_HEALTH_URL = f"{WHISPER_ENDPOINT_BASE}/health"
WHISPER_TRANSCRIBE_URL = f"{WHISPER_ENDPOINT_BASE}/v1/audio/transcriptions"

_server_process = None
_server_lock = threading.Lock()
_current_model = None


def _get_model_for_language(language: str) -> str:
    """
    Map session language to the appropriate faster-whisper model.
    
    Args:
        language: Two-letter or region-qualified language code (e.g., "en", "ml", "ml-IN")
    
    Returns:
        Model name: "base.en" for English, "base" for multilingual languages, default "base"
    """
    # Normalize: extract language code from region-qualified codes (e.g., "ml-IN" → "ml")
    lang_code = (language or "en").lower().split("-")[0].strip()
    
    # English gets the optimized English model
    if lang_code == "en":
        return "base.en"
    
    # Multilingual languages get the base (multilingual) model
    multilingual_langs = {"ml", "hi", "ta", "te", "kn", "mr", "multi"}
    if lang_code in multilingual_langs:
        return "base"
    
    # Safe fallback for unknown languages
    return "base"


def _is_server_running() -> bool:
    """Check if the Whisper server is responding to health checks."""
    try:
        r = requests.get(WHISPER_HEALTH_URL, timeout=2)
        return r.status_code == 200
    except Exception:
        return False


def _install_whisper_server(stop_event=None) -> bool:
    """Install the server package, returning False if the operator cancels."""
    logger.info("📦 Installing faster-whisper-server (first time setup)...")
    cmd = [
        _get_python_executable(), "-m", "pip", "install", "-q",
        "faster-whisper-server",
    ]
    process = None
    try:
        process_kwargs = {}
        if sys.platform.startswith("win"):
            process_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **process_kwargs,
        )
        while process.poll() is None:
            if stop_event is not None and stop_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                return False
            time.sleep(0.25)
        if process.returncode != 0:
            raise subprocess.CalledProcessError(process.returncode, cmd)
        logger.info("✅ faster-whisper-server installed.")
        return True
    except subprocess.CalledProcessError as e:
        logger.error(f"❌ Failed to install faster-whisper-server: {e}")
        raise
    except FileNotFoundError:
        logger.error(
            "❌ Managed Local Whisper needs Python 3.10 or newer on PATH. "
            "Install Python or configure a custom compatible Whisper endpoint."
        )
        raise
    except Exception:
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        raise


def _predownload_model(model: str, stop_event=None) -> bool:
    """Pre-download the Whisper model so the server starts instantly."""
    logger.info(f"📥 Pre-downloading Whisper model '{model}' (this may take a minute)...")
    process = None
    try:
        process_kwargs = {}
        if sys.platform.startswith("win"):
            process_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        process = subprocess.Popen(
            [
                _get_python_executable(), "-c",
                "import sys; from faster_whisper import WhisperModel; "
                "WhisperModel(sys.argv[1], device='cpu', compute_type='int8')",
                model,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **process_kwargs,
        )
        while process.poll() is None:
            if stop_event is not None and stop_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                return False
            time.sleep(0.25)
        if process.returncode != 0:
            logger.warning(
                f"⚠️ Model pre-download process exited with code {process.returncode}; "
                "server will download on first request"
            )
            return False
        logger.info(f"✅ Model '{model}' ready.")
        return True
    except Exception as e:
        logger.warning(f"⚠️ Model pre-download failed: {e} — server will download on first request")
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                    process.wait(timeout=3)
                except Exception:
                    pass
            except Exception:
                try:
                    process.kill()
                    process.wait(timeout=3)
                except Exception:
                    pass
        return False


def _start_server(model: str, stop_event=None) -> bool:
    """
    Start the faster-whisper-server as a background subprocess.
    
    Args:
        model: Whisper model name (e.g., "base.en", "base")
    
    Returns:
        True if server started and is responding; False if startup failed.
    """
    global _server_process, _current_model
    
    if stop_event is not None and stop_event.is_set():
        return False
    _predownload_model(model, stop_event)
    if stop_event is not None and stop_event.is_set():
        return False
    
    logger.info(f"🚀 Starting local Whisper server (model={model}) on port {WHISPER_PORT}...")
    
    cmd = [
        _get_python_executable(), "-m", "faster_whisper_server",
        model,               # e.g. "base.en" or "base"
    ]
    
    # Windows: suppress console window
    kwargs = {}
    if sys.platform.startswith("win"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    # The server defaults to 0.0.0.0. VerseView uses only its loopback API,
    # and the server does not require an API key by default, so keep this
    # managed child process off the local network.
    server_env = os.environ.copy()
    server_env["UVICORN_HOST"] = "127.0.0.1"
    
    try:
        _server_process = subprocess.Popen(
            cmd,
            stdout=None,
            stderr=None,
            env=server_env,
            **kwargs,
        )
    except Exception as e:
        logger.error(f"❌ Failed to start Whisper server subprocess: {e}")
        return False
    
    # Wait up to 60 seconds for the server to come online (model download on first run)
    for attempt in range(60):
        if stop_event is not None and stop_event.is_set():
            stop_whisper_server()
            return False
        if _server_process.poll() is not None:
            logger.error("❌ Local Whisper server process exited during startup.")
            _server_process = None
            _current_model = None
            return False
        time.sleep(1.0)
        if _is_server_running():
            _current_model = model
            logger.info(f"✅ Local Whisper server ready at {WHISPER_TRANSCRIBE_URL}")
            return True
    
    logger.error("❌ Local Whisper server did not start in time.")
    stop_whisper_server()
    return False


def ensure_whisper_server(language: str = "en", stop_event=None) -> str:
    """
    Ensure the faster-whisper-server is running with the appropriate model for the given language.
    
    This function:
    1. Checks if the server is already running with the correct model
    2. If not running, installs faster-whisper-server if needed
    3. Starts the server with the language-appropriate model
    4. Waits for the server to become ready
    
    Args:
        language: Session language code (e.g., "en", "ml", "hi", "multi")
        stop_event: Optional event used to cancel model preparation or startup.
    
    Returns:
        The transcribe endpoint URL if successful.
    
    Raises:
        RuntimeError: If the server fails to start or becomes unavailable.
    
    Usage:
        build_stt_provider() calls this only when no custom Local Whisper
        endpoint is configured, passing the stream's canonical language:

        endpoint = ensure_whisper_server(language=PRIMARY_LANGUAGE)
        return LocalWhisperProvider({
            "endpoint": endpoint,
            "language": PRIMARY_LANGUAGE,
            ...,
        })
    """
    global _server_process, _current_model
    
    with _server_lock:
        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Local Whisper startup cancelled.")
        target_model = _get_model_for_language(language)
        
        # Server is already running with the correct model — reuse it
        if _is_server_running() and _current_model == target_model:
            logger.info(f"✅ Local Whisper server already running (model={target_model}) at {WHISPER_TRANSCRIBE_URL}")
            return WHISPER_TRANSCRIBE_URL
        
        # Server is running but with a different model — stop it and restart
        if _is_server_running() and _current_model != target_model:
            logger.info(f"🔄 Model mismatch: running={_current_model}, needed={target_model}. Restarting...")
            stop_whisper_server()
        
        # Try to install if not already present
        try:
            import faster_whisper_server  # noqa: F401
        except ImportError:
            _install_whisper_server(stop_event=stop_event)

        if stop_event is not None and stop_event.is_set():
            raise RuntimeError("Local Whisper startup cancelled.")
        
        # Start the server with the correct model
        if not _start_server(target_model, stop_event=stop_event):
            if stop_event is not None and stop_event.is_set():
                raise RuntimeError("Local Whisper startup cancelled.")
            raise RuntimeError(
                f"Local Whisper server failed to start with model '{target_model}'. "
                f"Check logs and ensure port {WHISPER_PORT} is available."
            )
        
        return WHISPER_TRANSCRIBE_URL


def stop_whisper_server():
    """
    Stop the faster-whisper-server subprocess and clean up resources.
    
    Safe to call even if the server is not running.
    """
    global _server_process, _current_model
    
    if _server_process and _server_process.poll() is None:
        logger.info("🛑 Stopping local Whisper server...")
        try:
            _server_process.terminate()
            _server_process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            logger.warning("⚠️ Whisper server did not stop gracefully; forcing kill...")
            _server_process.kill()
            try:
                _server_process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                logger.error("❌ Whisper server process did not exit after kill.")
        except Exception as e:
            logger.warning(f"⚠️ Error stopping Whisper server: {e}")
        finally:
            _server_process = None
            _current_model = None
