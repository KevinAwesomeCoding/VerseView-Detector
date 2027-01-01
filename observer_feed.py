"""Opt-in, dashboard telemetry. No sockets or new dependencies.

Set VERSEVIEW_OBSERVER=1 before starting the detector. A background writer emits
bounded atomic snapshots in the user's VerseView/Observer directory. Observation
must never change detection decisions or raise into a provider callback.
"""
import atexit
import copy
import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import uuid


def observer_directory(platform=None, home=None, appdata=None):
    platform = platform or sys.platform
    home = Path(home or Path.home())
    if platform == "darwin":
        return home / "Library" / "Application Support" / "VerseView" / "Observer"
    if platform == "win32":
        return Path(appdata or os.getenv("APPDATA", str(home))) / "VerseView" / "Observer"
    return home / ".verseview" / "Observer"


def _text(value, limit=2000):
    return value[:limit] if isinstance(value, str) else ""


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


class ObserverPublisher:
    def __init__(self, enabled=False, directory=None):
        self.enabled = enabled
        self.directory = Path(directory) if directory else observer_directory()
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._data = None
        self._history_pending = []
        self._candidate_evidence = {}

    def begin(self, config, origin="engine"):
        if not self.enabled:
            return
        with self._lock:
            self._candidate_evidence.clear()
            streams = {}
            for role in ("primary", "secondary"):
                value = config.get("streams", {}).get(role, {})
                streams[role] = {"language": _text(value.get("language"), 24),
                                 "provider": _text(value.get("provider"), 64),
                                 "model": value.get("model") if value.get("model") in ("nova-3", "nova-2") else "",
                                 "enabled": bool(value.get("enabled"))}
            self._data = {"schema": 1, "session_id": uuid.uuid4().hex,
                          "pid": os.getpid(), "origin": "callback-replay" if origin == "callback-replay" else "engine",
                          "started_at": _now(), "updated_at": _now(), "revision": 0,
                          "engine_state": "configured", "config": {"streams": streams,
                          "bible_translation": _text(config.get("bible_translation"), 64)},
                          "streams": {role: {"state": "configured" if streams[role]["enabled"] else "disabled",
                                             "capture_state": "not_started" if streams[role]["enabled"] else "disabled",
                                             "connection_state": "not_started" if streams[role]["enabled"] else "disabled",
                                             "audio_state": "waiting" if streams[role]["enabled"] else "disabled",
                                             "failure_count": 0, "degraded": False,
                                             "retry_in": None, "retry_at": None, "permanent": False,
                                             "last_audio_at": None, "last_transcript_at": None} for role in streams},
                          "transcripts": [], "delivery_events": [], "history_available": True,
                          "remote_connection": None, "connection_events": []}
        if self._thread is None or not self._thread.is_alive():
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="VerseViewObserver", daemon=True)
            self._thread.start()
        self._wake.set()

    def emit(self, kind, **values):
        if not self.enabled:
            return
        result = None
        with self._lock:
            if self._data is None:
                return
            data = self._data
            role = values.get("stream")
            if kind == "config":
                incoming = values.get('value', {})
                incoming_streams = incoming.get('streams', {}) if isinstance(incoming, dict) else {}
                safe_streams = {}
                for stream_role in ('primary', 'secondary'):
                    item = incoming_streams.get(stream_role) if isinstance(incoming_streams, dict) else None
                    current = data['config']['streams'][stream_role]
                    if not isinstance(item, dict) or type(item.get('enabled')) is not bool:
                        safe_streams[stream_role] = dict(current)
                        continue
                    model = item.get('model') if item.get('model') in ('nova-3', 'nova-2') else ''
                    safe_streams[stream_role] = {
                        'language': _text(item.get('language'), 24),
                        'provider': _text(item.get('provider'), 64),
                        'model': model,
                        'enabled': item['enabled']}
                translation = incoming.get('bible_translation') if isinstance(incoming, dict) else None
                config = {'streams': safe_streams,
                          'bible_translation': _text(translation, 64)
                          if isinstance(translation, str) else data['config']['bible_translation']}
                if data['config'] == config:
                    return
                data['config'] = config
            elif kind == "transcript" and role in ("primary", "secondary"):
                stream = data["config"]["streams"][role]
                row = {"id": uuid.uuid4().hex, "stream": role, "timestamp": _now(),
                       "language": stream["language"], "provider": stream["provider"],
                       "text": _text(values.get("text")), "translation": _text(values.get("translation")),
                       "is_final": bool(values.get("is_final")),
                       "text_kind": "transliteration" if values.get('text_kind') == 'transliteration' else 'transcription'}
                if not row["text"]:
                    return
                # One replaceable partial per stream; finals are retained independently.
                data["transcripts"] = [item for item in data["transcripts"]
                                       if item["is_final"] or item["stream"] != role]
                data["transcripts"].append(row)
                if row['is_final']:
                    full = {**row, 'text': _text(values.get('text'), 32768)}
                    if len(values.get('text', '')) > 32768:
                        data['history_available'] = False
                    self._queue_history(data, full)
                data["transcripts"] = data["transcripts"][-48:]
                stream = data["streams"][role]
                if stream.get('state') not in ('failed', 'degraded', 'reconnecting', 'stopped'):
                    stream['state'] = 'transcript_received'
                stream["last_transcript_at"] = row["timestamp"]
                result = row["id"]
            elif kind == "translation":
                row = next((item for item in data["transcripts"] if item["id"] == values.get("transcript_id")), None)
                if row is None:
                    return
                row["translation"] = _text(values.get("translation"))
                if row['is_final']:
                    self._queue_history(data, {'id': row['id'], 'update': True,
                                               'translation': row['translation']})
            elif kind == "delivery":
                event = values.get("event", {})
                # Do not export arbitrary context, credentials, provider metadata or exceptions.
                limits = {"candidate_id": 128, "reference": 128, "source": 64, "stream": 24,
                          "language": 24, "timestamp": 64, "stage": 64, "outcome": 64, "reason": 400}
                row = {key: _text(event.get(key), limit) for key, limit in limits.items()}
                if row["stream"] not in ("primary", "secondary"):
                    row["stream"] = "unknown"
                candidate_id = row['candidate_id']
                transcript_id = _text(event.get('transcript_id'), 64)
                evidence = self._candidate_evidence.get(candidate_id)
                if transcript_id and not evidence:
                    transcript = next((item for item in data['transcripts']
                                       if item['id'] == transcript_id and item['is_final']
                                       and item['stream'] == row['stream']), None)
                    if transcript:
                        evidence = {'transcript_id': transcript_id,
                                    'trigger_text': transcript['text'],
                                    'trigger_translation': transcript['translation']}
                        self._candidate_evidence[candidate_id] = evidence
                        if len(self._candidate_evidence) > 300:
                            self._candidate_evidence.pop(next(iter(self._candidate_evidence)))
                if evidence:
                    row.update(evidence)
                data["delivery_events"].append(row)
                data["delivery_events"] = data["delivery_events"][-192:]
            elif kind == 'remote_connection':
                if values.get('status') not in ('connecting', 'retrying', 'connected', 'failed', 'cancelled'):
                    return
                attempt = values.get('attempt')
                if type(attempt) is not int or not 1 <= attempt <= 5:
                    return
                # Public status is categorical: never copy driver exceptions or URLs.
                row = {'status': values['status'], 'attempt': attempt, 'maximum': 5,
                       'timestamp': _now(), 'reason': values.get('reason') if values.get('reason') in ('browser', 'remote', 'controls') else '',
                       'retry_seconds': 5 if values['status'] == 'retrying' else 0}
                data['remote_connection'] = row
                data['connection_events'] = (data['connection_events'] + [row])[-16:]
            elif kind == "host":
                from desktop_warmup import public_status
                value = values.get("value", {})
                safe = {"managed": value.get("managed") is True, "verification": value.get("verification") is True,
                        "notice": _text(value.get("notice"), 500), "warmup": public_status(value.get("warmup"))}
                if data.get("host") == safe:
                    return
                data["host"] = safe
            elif kind == "control":
                value = copy.deepcopy(values.get("value"))
                if data.get("control") == value:
                    return
                data["control"] = value
            elif kind == "state":
                data["engine_state"] = _text(values.get("state"), 64)
            elif kind == "stream" and role in data["streams"]:
                state = values.get("state")
                if state not in ('configured', 'disabled', 'starting', 'capture_ready', 'connecting',
                                 'connected', 'receiving_audio', 'transcript_received', 'reconnecting',
                                 'degraded', 'failed', 'stopped', 'error'):
                    return
                stream = data["streams"][role]
                stream["state"] = state
                if state == 'capture_ready': stream["capture_state"] = 'ready'
                elif state == 'stopped': stream["capture_state"] = 'closed'
                if state in ('connecting', 'connected', 'reconnecting', 'degraded', 'failed', 'stopped'):
                    stream["connection_state"] = state
                if state == 'receiving_audio':
                    stream["audio_state"] = 'receiving'
                    stream["last_audio_at"] = _now()
                if type(values.get('failure_count')) is int:
                    stream['failure_count'] = max(0, min(values['failure_count'], 1000000))
                if type(values.get('retry_in')) in (int, float):
                    stream['retry_in'] = round(max(0.0, min(float(values['retry_in']), 300.0)), 1)
                elif state in ('connected', 'stopped', 'failed'):
                    stream['retry_in'] = None
                if type(values.get('retry_at')) in (int, float):
                    stream['retry_at'] = round(max(0.0, min(float(values['retry_at']), time.time() + 86400)), 3)
                elif state in ('connected', 'stopped', 'failed'):
                    stream['retry_at'] = None
                if type(values.get('degraded')) is bool:
                    stream['degraded'] = values['degraded']
                elif state in ('connected', 'stopped', 'failed'):
                    stream['degraded'] = False
                if state == 'connected': stream['failure_count'] = 0
                if type(values.get('permanent')) is bool:
                    stream['permanent'] = values['permanent']
            else:
                return
            data["revision"] += 1
        self._wake.set()
        return result

    def snapshot(self):
        with self._lock:
            return copy.deepcopy(self._data)

    def flush(self):
        """Atomic write, also usable by isolated integration tests."""
        with self._write_lock:
            with self._lock:
                if not self._data:
                    return
                data = copy.deepcopy(self._data)
                pending = list(self._history_pending)
            data["updated_at"] = _now()
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Final speech is journaled by the background writer, not STT callbacks.
            completed = 0
            try:
                for session_id, row in pending:
                    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
                    fd = os.open(self.directory / f'transcript-{session_id}.jsonl', flags, 0o600)
                    with os.fdopen(fd, 'a', encoding='utf-8', newline='\n') as handle:
                        handle.write(json.dumps(row, ensure_ascii=False) + '\n')
                    completed += 1
            except OSError:
                # History failure must not suppress the recent live snapshot.
                data['history_available'] = False
                with self._lock:
                    if self._data and self._data['session_id'] == data['session_id']:
                        self._data['history_available'] = False
            with self._lock:
                del self._history_pending[:completed]
            destination = self.directory / f"engine-{os.getpid()}.json"
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.directory,
                                                 prefix=".snapshot-", delete=False) as handle:
                    temporary = handle.name
                    json.dump(data, handle, ensure_ascii=False)
                os.replace(temporary, destination)
            finally:
                if temporary and os.path.exists(temporary):
                    os.unlink(temporary)

    def _queue_history(self, data, row):
        if len(self._history_pending) >= 10000:
            data['history_available'] = False
            return
        self._history_pending.append((data['session_id'], copy.deepcopy(row)))

    def _run(self):
        while not self._stop.is_set():
            self._wake.wait(1)
            self._wake.clear()
            try:
                self.flush()
            except Exception:
                # Read-only diagnostics must not disrupt the speech/delivery engine.
                pass
            # Coalesce bursts instead of writing once per provider partial/event.
            self._stop.wait(.2)

    def close(self):
        if self.enabled and self._data:
            self.emit("state", state="stopped")
            self._stop.set()
            self._wake.set()
            if self._thread:
                self._thread.join(timeout=1)
            try:
                self.flush()
            except Exception:
                pass


_publisher = ObserverPublisher(enabled=os.getenv("VERSEVIEW_OBSERVER") == "1",
                               directory=os.getenv("VERSEVIEW_OBSERVER_DIRECTORY"))
atexit.register(_publisher.close)


def begin(config, origin="engine"):
    try:
        _publisher.begin(config, origin)
    except Exception:
        pass


def emit(kind, **values):
    try:
        return _publisher.emit(kind, **values)
    except Exception:
        pass
