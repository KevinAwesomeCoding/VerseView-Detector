import json
import os
import queue
import subprocess
import sys
import tempfile
import threading


def main():
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    profile = os.path.join(tempfile.gettempdir(), "VerseView-Tauri-Phase10", "QA", "Backend")
    os.makedirs(profile, exist_ok=True)
    environment = os.environ.copy()
    environment["VV_PREVIEW_TEST_PROFILE"] = "1"
    environment["VERSEVIEW_PROFILE_DIRECTORY"] = profile
    for name in ("VV_RUN_BOT", "PYTHONHOME", "PYTHONPATH"):
        environment.pop(name, None)
    process = subprocess.Popen(
        [sys.executable, os.path.join(repo, "desktop_backend.py"), "--profile", profile, "--verify-isolated"],
        cwd=repo,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
    try:
        line = lines.get(timeout=20)
        ready = json.loads(line)
        assert ready.get("ready") is True
        assert ready.get("pid") == process.pid
        assert ready.get("verification") is True
        assert ready.get("guiImported") is False
        assert ready.get("frozen") is False
        process.stdin.write('{"action":"shutdown"}\n')
        process.stdin.flush()
        assert process.wait(timeout=30) == 0
        print("isolated source companion ready protocol and graceful shutdown passed")
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait()
        raise


if __name__ == "__main__":
    main()
