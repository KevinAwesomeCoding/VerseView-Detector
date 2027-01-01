import json
import os
import pathlib
import time
import uuid
import queue
import subprocess
import sys
import tempfile
import threading


def main():
    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
    profile = os.path.join(tempfile.gettempdir(), "VerseView-Tauri-Phase11", "QA",
                           f"Backend-{os.getpid()}-{uuid.uuid4().hex[:10]}")
    os.makedirs(profile, exist_ok=True)
    # This non-secret sentinel passes the ordinary configured-provider check;
    # backend_verification replaces stream launch and forbids all HTTP.
    with open(os.path.join(profile, "settings.json"), "w", encoding="utf-8") as handle:
        json.dump({"deepgram_api_key": "SYNTHETIC-ONLY-NOT-A-CREDENTIAL",
                   "sarvam_api_key": "SYNTHETIC-ONLY-NOT-A-CREDENTIAL"}, handle)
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
        observer_dir = pathlib.Path(profile) / "Observer"

        def snapshot():
            path = observer_dir / f"engine-{process.pid}.json"
            return json.loads(path.read_text(encoding="utf-8"))

        def wait_for(predicate, timeout=18):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                try:
                    value = snapshot()
                    if predicate(value):
                        return value
                except (FileNotFoundError, PermissionError, json.JSONDecodeError):
                    pass
                time.sleep(0.1)
            raise AssertionError("isolated QA companion did not reach the expected state")

        initial = wait_for(lambda value: value.get("control", {}).get("actions"))
        assert initial["host"]["verification"] is True
        assert initial["engine_state"] in ("configured", "stopped")
        assert "start" in initial["control"]["actions"]
        assert "save_settings" in initial["control"]["actions"]
        assert len(initial["control"]["settings"]["devices"]) == 1
        synthetic_device = initial["control"]["settings"]["devices"][0]["stable_id"]

        def submit(value, action, **fields):
            command_id = uuid.uuid4().hex
            control_id = value["control"]["id"]
            inbox = observer_dir / f"control-{process.pid}-{control_id}"
            command = {"id": command_id, "control_id": control_id, "session_id": value["session_id"],
                       "action": action, "created_at": time.time(), **fields}
            temporary = inbox / f".command-{command_id}.tmp"
            target = inbox / f"command-{command_id}.json"
            temporary.write_text(json.dumps(command), encoding="utf-8")
            os.replace(temporary, target)

        submit(initial, "save_settings", settings_revision=initial["control"]["settings"]["revision"],
               changes={"confidence": 0.72, "mic_device_key": synthetic_device})
        scalar = wait_for(lambda value: (value.get("control", {}).get("results") or [{}])[0].get("outcome") == "saved"
                          and value.get("control", {}).get("settings", {}).get("revision") != initial["control"]["settings"]["revision"])
        saved = json.loads(pathlib.Path(profile, "settings.json").read_text(encoding="utf-8"))
        assert saved["confidence"] == 0.72
        assert saved["mic_device_key"] == synthetic_device
        assert saved["deepgram_api_key"] == "SYNTHETIC-ONLY-NOT-A-CREDENTIAL"
        assert saved["sarvam_api_key"] == "SYNTHETIC-ONLY-NOT-A-CREDENTIAL"

        submit(scalar, "save_settings", settings_revision=scalar["control"]["settings"]["revision"],
               changes={"dual_stt_enabled": True, "secondary_language": "ml",
                        "secondary_stt_engine": "sarvam", "mic_device_key": synthetic_device})
        wait_for(lambda value: value.get("control", {}).get("settings", {}).get("values", {}).get("dual_stt_enabled") is True
                 and (value.get("control", {}).get("results") or [{}])[0].get("outcome") == "saved")
        saved = json.loads(pathlib.Path(profile, "settings.json").read_text(encoding="utf-8"))
        assert saved["dual_stt_enabled"] is True
        assert saved["secondary_language"] == "ml"
        assert saved["secondary_stt_engine"] == "sarvam"
        assert saved["mic_device_key"] == synthetic_device
        assert saved["deepgram_api_key"] == "SYNTHETIC-ONLY-NOT-A-CREDENTIAL"
        assert saved["sarvam_api_key"] == "SYNTHETIC-ONLY-NOT-A-CREDENTIAL"
        dual = snapshot()

        submit(dual, "start")
        running = wait_for(lambda value: value.get("engine_state") == "running"
                           and value.get("host", {}).get("verification") is True
                           and "stop" in value.get("control", {}).get("actions", [])
                           and value.get("config", {}).get("streams", {}).get("secondary", {}).get("enabled") is True
                           and value.get("config", {}).get("streams", {}).get("secondary", {}).get("provider") == "sarvam"
                           and {row.get("stream") for row in value.get("transcripts", [])} == {"primary", "secondary"})
        assert running["session_id"] != dual["session_id"]
        assert running["host"]["verification"] is True
        assert all(row.get("stream") in ("primary", "secondary") for row in running.get("transcripts", []))

        if "edit_outline" in running["control"]["actions"]:
            outline_revision = running["control"]["outline"]["revision"]
            submit(running, "edit_outline", outline_revision=outline_revision,
                   outline_text="Synthetic QA outline only.")
            wait_for(lambda value: value.get("control", {}).get("outline", {}).get("text") == "Synthetic QA outline only.")
        if "generate_notes" in running["control"]["actions"]:
            note_revision = running["control"]["notes"]["revision"]
            submit(running, "generate_notes", revision=note_revision)
            rejected = wait_for(lambda value: any(row.get("action") == "generate_notes"
                                                 and row.get("outcome") in ("rejected", "failed")
                                                 for row in value.get("control", {}).get("results", [])))
            note_result = next(row for row in rejected["control"]["results"] if row.get("action") == "generate_notes")
            assert note_result["outcome"] == "rejected" and "100 characters" in note_result["reason"]

        current = snapshot()
        assert "save_settings" in current["control"]["actions"]
        submit(current, "save_settings", settings_revision=current["control"]["settings"]["revision"],
               changes={"confidence": 0.8})
        updated = wait_for(lambda value: value.get("control", {}).get("settings", {}).get("values", {}).get("confidence") == 0.8)
        submit(updated, "stop")
        stopped = wait_for(lambda value: value.get("engine_state") == "stopped")
        assert stopped["session_id"] == updated["session_id"]
        if "save_session" in stopped["control"]["actions"]:
            submit(stopped, "save_session")
            saved_session = wait_for(lambda value: bool(value.get("control", {}).get("operator", {}).get("library", {}).get("rows")))
            assert saved_session["control"]["operator"]["library"]["rows"][0]["id"]
        stopped = snapshot()
        assert "list_sessions" in stopped["control"]["actions"]
        submit(stopped, "list_sessions", page=0)
        wait_for(lambda value: any(row.get("action") == "list_sessions"
                                   for row in value.get("control", {}).get("results", [])))

        process.stdin.write('{"action":"shutdown"}\n')
        process.stdin.flush()
        assert process.wait(timeout=30) == 0
        print("isolated source companion ready, dual-stream settings, guarded Start/Stop, session rollover and graceful shutdown passed; mock speech only, no audio or external delivery")
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait()
        raise


if __name__ == "__main__":
    main()
