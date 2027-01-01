"""Managed headless companion. Launching the host never starts recognition.

The explicit --verify-isolated mode uses the real engine with mocked services;
its snapshots are labelled callback-replay and it requires a private QA profile.
"""
import argparse
import atexit
import asyncio
import datetime as dt
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import queue
import re
import signal
import sys
import threading
import time
import uuid
from service_schedule import effective_start_settings
from desktop_recovery import SessionRecovery, RecoveryError
from desktop_warmup import SessionWarmup

logger = logging.getLogger(__name__)
from desktop_suggestions import WatcherInbox
from desktop_outline import SessionOutline


class BackendError(ValueError):
    pass


def enumerate_input_devices():
    """Return bounded input inventory with a name-independent session key."""
    import pyaudio
    audio = pyaudio.PyAudio()
    found, hosts = [], {}
    try:
        try: default_index = int(audio.get_default_input_device_info().get('index', -1))
        except Exception: default_index = -1
        for index in range(audio.get_device_count()):
            info = audio.get_device_info_by_index(index)
            if info.get('maxInputChannels', 0) <= 0:
                continue
            host_index = int(info.get('hostApi', -1))
            if host_index not in hosts:
                try: hosts[host_index] = str(audio.get_host_api_info_by_index(host_index).get('name', 'Audio'))[:80]
                except Exception: hosts[host_index] = 'Audio'
            name = str(info.get('name', 'Input device'))[:120]
            host = hosts[host_index]
            signature = (host.casefold(), name.casefold(), str(int(info.get('maxInputChannels', 0))),
                         str(info.get('defaultSampleRate', '')))
            found.append((index, name, host, signature, index == default_index))
    finally:
        audio.terminate()
    totals, ordinals = {}, {}
    for _, _, _, signature, _ in found: totals[signature] = totals.get(signature, 0) + 1
    rows = []
    for index, name, host, signature, is_default in found[:256]:
        ordinal = ordinals.get(signature, 0) + 1
        ordinals[signature] = ordinal
        identity = '\0'.join((*signature, str(totals[signature]), str(ordinal)))
        stable_id = hashlib.sha256(identity.encode('utf-8', 'replace')).hexdigest()[:32]
        suffix = f' · {host}' + (f' · device {ordinal} of {totals[signature]}' if totals[signature] > 1 else '')
        rows.append({'id': index, 'stable_id': stable_id, 'label': (name + suffix)[:160],
                     'is_default': is_default})
    return rows


class DeviceInventory:
    """Coalesced background PyAudio scans; failures keep the last known list."""
    def __init__(self, enumerate_devices, initial=None, on_change=None):
        self.enumerate_devices = enumerate_devices
        self.on_change = on_change
        self.lock = threading.RLock()
        self.devices = self._checked(initial or [], allow_missing_keys=True)
        self.revision = uuid.uuid4().hex
        self.status = 'ready' if initial is not None else 'checking'
        self.message = ''
        self.worker = None
        self.test = {'status': 'idle', 'message': ''}
        self.test_worker = None
        self.test_cancel = threading.Event()
        if initial is None:
            self.refresh()

    @property
    def busy(self):
        with self.lock: return bool(self.worker and self.worker.is_alive())

    def snapshot(self):
        with self.lock:
            return {'revision': self.revision, 'status': self.status,
                    'message': self.message, 'devices': [dict(row) for row in self.devices],
                    'test': dict(self.test)}

    @property
    def test_busy(self):
        with self.lock: return bool(self.test_worker and self.test_worker.is_alive())

    def test_microphone(self, device_id, stable_key, rate=16000, chunk=4096):
        with self.lock:
            device = next((row for row in self.devices if row['id'] == device_id and
                           (row['stable_id'] == stable_key or stable_key == 'system-default' and row.get('is_default'))), None)
            if not device: raise BackendError('Microphone changed or disconnected. Refresh and select it again.')
            if self.worker and self.worker.is_alive(): raise BackendError('Wait for microphone discovery to finish.')
            if self.test_worker and self.test_worker.is_alive(): raise BackendError('A microphone check is already running.')
            self.test = {'status': 'checking', 'message': 'Checking the selected input locally; audio is not saved or sent.'}
            self.test_cancel.clear()
            def run():
                audio = stream = None
                status, message = 'failed', 'No audio frames were received. Check the selected device and microphone permission.'
                try:
                    from stt_providers.utils import open_microphone, teardown_microphone
                    audio, stream = open_microphone(device_id, rate, chunk)
                    samples = []
                    for _ in range(max(1, min(5, int(rate / chunk)))):
                        if self.test_cancel.is_set(): break
                        samples.append(stream.read(chunk, exception_on_overflow=False))
                    if self.test_cancel.is_set():
                        status, message = 'cancelled', 'Microphone check cancelled; audio was discarded.'
                    else:
                        import math, struct
                        raw = b''.join(samples); count = len(raw) // 2
                        if count == 0:
                            status, message = 'failed', 'No audio frames were received. Check the selected device and microphone permission.'
                            raise RuntimeError('No audio frames')
                        values = (item[0] for item in struct.iter_unpack('<h', raw[:count * 2]))
                        squares = [sample * sample for sample in values]
                        level = math.sqrt(sum(squares) / max(1, len(squares))) / 32768
                        status = 'signal' if level > .001 else 'quiet'
                        message = ('Input signal detected; test audio was discarded.' if level > .001 else
                                   'Audio frames arrived but the input was quiet. Check the microphone and its gain.')
                except Exception:
                    status = 'cancelled' if self.test_cancel.is_set() else 'failed'
                    message = ('Microphone check cancelled; audio was discarded.' if status == 'cancelled' else
                               'No audio frames were received. Check the selected device and microphone permission.')
                finally:
                    if audio is not None: teardown_microphone(audio, stream, chunk, rate)
                    with self.lock:
                        self.test = {'status': status, 'message': message}
                        self.test_worker = None
            self.test_worker = threading.Thread(target=run, name='VerseViewMicTest', daemon=True)
            self.test_worker.start()
            return True

    def cancel_microphone_test(self):
        self.test_cancel.set()
        with self.lock: worker = self.test_worker
        if worker and worker is not threading.current_thread(): worker.join(timeout=2)
        return not worker or not worker.is_alive()

    @staticmethod
    def _checked(rows, allow_missing_keys=False):
        checked, ids, duplicate_counts = [], set(), {}
        for row in rows[:256]:
            device_id = row.get('id')
            if type(device_id) is not int or device_id < 0: continue
            label = str(row.get('label', 'Input device'))[:160]
            stable_id = row.get('stable_id')
            if stable_id is None and allow_missing_keys:
                identity = hashlib.sha256(label.casefold().encode('utf-8', 'replace')).hexdigest()[:24]
                duplicate_counts[identity] = duplicate_counts.get(identity, 0) + 1
                stable_id = hashlib.sha256(f'{identity}:{duplicate_counts[identity]}'.encode()).hexdigest()[:32]
            if not isinstance(stable_id, str) or not re.fullmatch(r'[a-f0-9]{32}', stable_id) or stable_id in ids: continue
            ids.add(stable_id)
            checked.append({'id': device_id, 'stable_id': stable_id, 'label': label,
                            'is_default': row.get('is_default') is True})
        return checked

    def refresh(self):
        with self.lock:
            if self.test_worker and self.test_worker.is_alive(): return False
            if self.worker and self.worker.is_alive(): return False
            self.status, self.message = 'checking', 'Checking connected input devices.'
            def scan():
                changed = False
                try:
                    rows = self.enumerate_devices()
                    checked = self._checked(rows)
                    with self.lock:
                        if checked != self.devices:
                            self.devices = checked
                            self.revision = uuid.uuid4().hex
                            changed = True
                        self.status = 'ready' if checked else 'empty'
                        self.message = ('No input devices are available. Check device connection and microphone permission.' if not checked else
                                        'No system-default microphone is available. Pinned inputs remain selectable.'
                                        if not any(row.get('is_default') for row in checked) else 'Input devices refreshed.')
                except Exception:
                    logging.getLogger(__name__).warning('Input device discovery failed; driver details were omitted.')
                    with self.lock:
                        self.status = 'failed'
                        self.message = ('Device refresh failed; the previous list is retained.'
                                        if self.devices else 'Device refresh failed. Check microphone permission and audio services.')
                finally:
                    with self.lock: self.worker = None
                    callback = self.on_change
                    if callback:
                        try: callback(changed)
                        except Exception: logging.getLogger(__name__).exception('Device inventory change handler failed')
            self.worker = threading.Thread(target=scan, name='VerseViewDeviceScan', daemon=True)
            self.worker.start()
            return True


class ProfileLock:
    """OS-released lock prevents two owned hosts using one profile concurrently."""
    def __init__(self, profile):
        self.handle = (Path(profile) / 'backend.lock').open('a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                self.handle.seek(0, 2)
                if not self.handle.tell(): self.handle.write(b'0'); self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise BackendError('This backend profile is already in use.') from None
    def close(self):
        if not self.handle.closed: self.handle.close()


class ProfileStore:
    def __init__(self, config, state, devices, device_status=None, runtime=None):
        self.config, self.state, self.devices = config, state, devices
        self.device_status = device_status or (lambda: {'status': 'ready', 'message': ''})
        self.runtime = runtime
        self.apply_lock = threading.Lock()
        self.last_apply = {'immediate': [], 'next_start': []}
        self.pending_transaction = None

    def load(self):
        path = self.config._settings_path()
        data = path.read_bytes() if path.exists() else b'{}'
        value = json.loads(data)
        if not isinstance(value, dict):
            raise BackendError('Backend settings are invalid.')
        values = {**self.config.DEFAULTS, **value}
        if values.get('mic_device_key') == 'system-default':
            default = next((row for row in self.devices() if row.get('is_default')), None)
            values['mic_index'] = default['id'] if default else -1
        return values, hashlib.sha256(data).hexdigest()

    def read(self):
        values, revision = self.load()
        active = self.runtime.active_settings() if self.runtime and hasattr(self.runtime, 'active_settings') else None
        effects = dict(self.last_apply)
        if self.pending_transaction:
            effects = {**effects, 'pending': True, 'status': 'reconnecting',
                       'streams': list(self.pending_transaction.get('roles', []))}
        audio = self.runtime.audio_status() if self.runtime and hasattr(self.runtime, 'audio_status') else {}
        return dict(values=values, active_values=active, apply_effects=effects, audio_status=audio,
                    storage_revision=revision, devices=self.devices(), devices_status=self.device_status())

    def apply(self, changes, expected_storage):
        from desktop_settings import SettingsError
        with self.apply_lock:
            state = self.state()
            if state not in ('stopped', 'running') or (state == 'running' and self.runtime is None):
                raise SettingsError('Settings cannot be changed while the engine is starting or stopping.')
            if getattr(self,'blocked',lambda:False)():
                raise SettingsError('Wait for settings sync before saving settings.')
            if self.pending_transaction:
                raise SettingsError('A settings change is still reconnecting. Stop remains available; retry after it completes.')
            if getattr(self, 'mic_test_busy', lambda: False)():
                raise SettingsError('Finish the brief microphone test before saving a device or speech change.')
            values, revision = self.load()
            if revision != expected_storage:
                raise SettingsError('Settings changed elsewhere. Reload before saving.')
            if 'mic_device_key' in changes:
                key = changes.get('mic_device_key')
                selected = (next((row for row in self.devices() if row.get('is_default')), None)
                            if key == 'system-default' else
                            next((row for row in self.devices() if row.get('stable_id') == key), None))
                if not selected or selected.get('id') != changes.get('mic_index', values.get('mic_index')):
                    raise SettingsError('The selected microphone changed or disconnected. Refresh and choose it again.')
            previous = dict(values)
            values.update(changes)
            values['bible_translation'] = values['bible_translation'].lower()
            if not self.config.save(values):
                raise SettingsError('Could not save backend settings; previous values retained.')
            if state == 'running':
                try:
                    applied = self.runtime.apply_live_settings(changes)
                except Exception:
                    if not self.config.save(previous):
                        raise SettingsError('Live settings apply failed and saved recovery also failed. Stop listening and inspect the detector log.') from None
                    raise SettingsError('Live settings apply failed; previous saved settings were restored.') from None
                if applied.get('pending'):
                    _saved, saved_revision = self.load()
                    self.pending_transaction = {'previous': previous, 'saved_revision': saved_revision,
                                                'roles': applied.get('streams', []), 'changes': dict(changes)}
                    self.last_apply = applied
                else:
                    self.last_apply = applied
            else:
                self.last_apply = {'immediate': [], 'next_start': list(changes)}

    def complete_runtime_apply(self, success, message=''):
        """Finish a background in-session reconnect and restore saved values on failure."""
        with self.apply_lock:
            tx = self.pending_transaction
            if not tx:
                return
            if success:
                self.last_apply = {'immediate': sorted(tx['changes']), 'next_start': [],
                                   'pending': False, 'status': 'applied',
                                   'streams': tx['roles'], 'message': ''}
            else:
                try:
                    _current, revision = self.load()
                    restored = revision == tx['saved_revision'] and self.config.save(tx['previous'])
                except Exception:
                    restored = False
                self.last_apply = {'immediate': [], 'next_start': [], 'pending': False,
                                   'status': 'recovered' if restored else 'recovery_required',
                                   'streams': tx['roles'],
                                   'message': ('Reconnect failed; previous settings restored.' if restored
                                               else 'Reconnect failed and settings recovery needs operator attention.')}
            self.pending_transaction = None

    def apply_import(self,changes,credential,expected_storage):
        return self.apply_sync(changes,credential,expected_storage,imported=True)

    def apply_sync(self,changes,credential,expected_storage,*,imported=False):
        from desktop_sync import SyncError,SyncConflict
        import tempfile
        if self.state()!='stopped':raise SyncConflict('Engine state changed.')
        try:values,revision=self.load()
        except (OSError,ValueError):raise SyncConflict('Private settings are unavailable.') from None
        if revision!=expected_storage:raise SyncConflict('Private settings changed.')
        allowed=self.config.SYNC_ALLOWED_KEYS
        if imported:
            from desktop_settings import FIELDS
            from desktop_options import SECRETS
            from desktop_cloud_settings import CREDENTIALS
            allowed=allowed|FIELDS|set(SECRETS)|set(CREDENTIALS)
        if not set(changes)<=allowed:raise SyncError('Unsupported settings fields.')
        merged={**values,**changes};created=None
        try:
            if credential is not None:
                if not self.config.validate_service_account_text(credential):raise SyncError('Invalid Google credentials.')
                data=credential.encode('utf-8');directory=self.config.get_managed_gcp_credentials_dir()
                if directory.is_symlink():raise SyncError('Managed credential directory is unavailable.')
                directory.mkdir(mode=0o700,parents=True,exist_ok=True)
                target=directory/('sync-'+hashlib.sha256(data).hexdigest()+'.json')
                if target.exists() or target.is_symlink():
                    if target.is_symlink() or target.stat().st_size!=len(data) or target.read_bytes()!=data:raise SyncError('Managed credential file conflicts with downloaded content.')
                else:
                    temporary=None
                    try:
                        with tempfile.NamedTemporaryFile(dir=directory,prefix='.sync-',delete=False) as handle:
                            temporary=handle.name;handle.write(data);handle.flush();os.fsync(handle.fileno())
                        os.replace(temporary,target);created=target
                    finally:
                        if temporary:Path(temporary).unlink(missing_ok=True)
                merged['gcp_credentials_path']=str(target)
            count=sum(1 for key,value in merged.items() if values.get(key)!=value)
            if count and not self.config.save(merged):raise SyncError('Private settings save failed.')
            return count
        except Exception:
            if created:created.unlink(missing_ok=True)
            raise


def configuration(values, config, engine, confirm):
    """Map persisted values to the existing configure signature; do not reset guards."""
    from desktop_settings import LANGUAGES, project
    values = {**values, **project(values)}
    parameters = inspect.signature(engine.configure).parameters
    result = {key: values[key] for key in parameters if key in values}
    result.update(language=LANGUAGES.get(values.get('language'), 'en'),
                  bible_translation=values.get('bible_translation', 'KJV').lower(),
                  local_llm_endpoint=config.resolve_local_llm_endpoint(values),
                  gcp_credentials_path=config.resolve_gcp_credentials_path(values),
                  confirm_request_callback=confirm, gui_app=None, bot_bridge_enabled=False, panic_key='')
    return result


def start_problem(values):
    provider = values.get('stt_engine', 'deepgram')
    key = {'deepgram': 'deepgram_api_key', 'sarvam': 'sarvam_api_key', 'gladia': 'gladia_api_key',
           'assemblyai': 'assemblyai_api_key', 'assemblyai_pro': 'assemblyai_api_key',
           'assemblyai_multilingual': 'assemblyai_api_key', 'azure': 'azure_speech_key'}.get(provider)
    if key and not values.get(key):
        return 'Provider credentials are missing. Configure them in the private backend settings file.'
    if values.get('dual_stt_enabled'):
        secondary = {**values, 'dual_stt_enabled': False, 'stt_engine': values.get('secondary_stt_engine', 'deepgram')}
        return start_problem(secondary)
    if provider == 'gladia' and values.get('gladia_region_confirmed') is not True:
        return 'Confirm the Gladia EU or US audio processing region in Speech settings before starting.'
    if provider == 'azure' and not values.get('azure_speech_region'):
        return 'Set the Azure Speech resource region in Speech settings before starting.'
    if provider == 'ai4bharat':
        model_path = values.get('ai4bharat_model_path', '')
        if not model_path or not __import__('os').path.isfile(model_path):
            return 'Choose an installed local AI4Bharat .nemo model file before starting.'
    return ''


class EngineRuntime:
    def __init__(self, publisher, profile, verification=False):
        import vv_streaming_master as engine
        self.engine, self.publisher, self.profile = engine, publisher, profile
        self.profile_store = None
        self.verification = verification
        self.thread = self.loop = None
        self.stop_requested = threading.Event()
        self.settings_lock = threading.RLock()
        self._active_settings = None
        self._reconnect_pending = False
        self.error = ''
        self.recovery = SessionRecovery(profile)
        self.checkpoint_due = 0
        self.has_started = False
        self.warmup = SessionWarmup()
        self.suggestions = WatcherInbox(engine, lambda: self.state() == 'running')
        self.outline = SessionOutline()
        from desktop_operator import OperatorTools
        self.operator = OperatorTools(self)
        from desktop_verses import VerseTools
        if verification:
            from backend_verification import verification_chapter
            self.verses = VerseTools(self, lookup=verification_chapter)
        else: self.verses = VerseTools(self)
        from desktop_notes import SessionNotes
        self.notes = SessionNotes(self)
        if verification:
            from backend_verification import verification_summary
            self.notes.generator = lambda snapshot: verification_summary(self.engine, snapshot, fail=json.loads((self.profile/'settings.json').read_text()).get('qa_notes_failure') is True)

    def state(self):
        if not self.thread or not self.thread.is_alive(): return 'stopped'
        if self.stop_requested.is_set(): return 'stopping'
        snapshot = self.publisher.snapshot() or {}
        return 'running' if snapshot.get('engine_state') == 'running' else 'starting'

    def start(self, values, config, confirm):
        if self.state() != 'stopped': return False
        if hasattr(self, 'connections') and self.connections.busy: raise BackendError('Wait for the connection action to finish.')
        if hasattr(self, 'notes') and (self.notes.busy or self.notes.pending_auto): raise BackendError('Wait for the notes call to finish or cancel it before starting a new listening session.')
        restored = self.recovery.for_start()
        problem = start_problem(values)
        if problem: raise BackendError(problem)
        self.error = ''
        if hasattr(self, 'operator'): self.operator.prepare_start(self.recovery.fresh_start)
        self.stop_requested.clear()
        if self.recovery.fresh_start:
            self.engine.clear_sermon_buffer()
            self.engine.full_sermon_transcript_secondary = ''
        mapped = configuration(values, config, self.engine, confirm)
        if hasattr(self, 'suggestions'):
            mapped['watcher_require_approval'] = True
            mapped['watcher_suggestion_callback'] = self.suggestions.prepare(values.get('watcher_enabled'))
        if hasattr(self, 'outline'):
            callback, current, status = self.outline.prepare(values.get('live_points_llm_enabled'))
            mapped.update(live_points_callback=callback, live_points_get_current_cb=current,
                          live_points_status_callback=status, live_points_enabled=bool(values.get('live_points_llm_enabled')))
        self.engine.configure(**mapped)
        if not hasattr(self, 'settings_lock'): self.settings_lock = threading.RLock()
        with self.settings_lock: self._active_settings = dict(values)
        if hasattr(self, 'operator'): self.operator.apply_mode()
        if hasattr(self, 'outline'):
            self.outline.provider_ready = bool(self.engine.LLM_ENABLED and
                self.engine._role_has_llm('outline', self.engine.cerebras_client, self.engine.groq_client))
        if restored:
            # configure resets anchor/quarantine and the secondary buffer.
            # Restore after it, before any recognition tasks can be launched.
            self.engine.restore_session_snapshot(restored)
        if hasattr(self, 'verses'): self.verses.prepare_start()
        self.recovery.started()
        self.has_started = True
        self.checkpoint_due = time.monotonic() + 15
        self.engine.show_malayalam_raw = bool(values.get('show_malayalam_raw'))
        if self.verification:
            snapshot = self.publisher.snapshot()
            self.publisher.begin(snapshot['config'], origin='callback-replay')
        self.thread = threading.Thread(target=self._run, args=(values,), name='VerseViewEngine', daemon=True)
        self.thread.start()
        return True

    def active_settings(self):
        with self.settings_lock:
            return dict(self._active_settings) if self._active_settings is not None and self.state() == 'running' else None

    def audio_status(self):
        try: return self.engine.get_input_levels()
        except Exception: return {}

    def retry_stream(self, role):
        if role not in ('primary', 'secondary'):
            raise BackendError('Choose a valid speech stream.')
        with self.settings_lock:
            if self.state() != 'running': raise BackendError('Listening is not running.')
            if self._reconnect_pending: raise BackendError('A speech stream is already reconnecting.')
            active = dict(self._active_settings or {})
            if not active: raise BackendError('Active speech settings are unavailable.')
            if role == 'secondary' and not active.get('dual_stt_enabled'):
                raise BackendError('The secondary speech stream is not enabled.')
            if not self.loop or not self.loop.is_running():
                raise BackendError('The speech event loop is unavailable.')
            future = self.engine.request_stt_restart({role}, active, rollback_values=active)
            self._reconnect_pending = True
            future.add_done_callback(self._finish_manual_stream_retry)
            return {'pending': True, 'stream': role}

    def _finish_manual_stream_retry(self, future):
        try:
            future.result()
            logger.info('Manual speech stream retry completed.')
        except Exception as exc:
            logger.warning('Manual speech stream retry failed (%s).', type(exc).__name__)
        finally:
            with self.settings_lock: self._reconnect_pending = False

    def apply_live_settings(self, changes):
        """Apply scalar settings or schedule a targeted provider/microphone replacement."""
        from desktop_settings import apply_live_patch
        if self.state() != 'running': raise BackendError('Listening changed while settings were being saved.')
        with self.settings_lock:
            if self.state() != 'running': raise BackendError('Listening changed while settings were being saved.')
            if getattr(self, '_reconnect_pending', False): raise BackendError('A speech stream is already reconnecting. Stop and panic remain available.')
            if self._active_settings is None: raise BackendError('Active settings are unavailable; stop and restart safely.')
            merged = {**self._active_settings, **changes}
            if start_problem(merged): raise BackendError(start_problem(merged))
            cloud_keys = {'free_cloud_enabled', 'free_cloud_config', 'settings_sync_url',
                          'groq_api_key', 'gemini_api_key', 'cloudflare_api_token',
                          'cloudflare_account_id', 'openrouter_api_key'}
            if set(changes) <= cloud_keys:
                if merged.get('free_cloud_enabled') is True:
                    raise BackendError('Changing the shared Free-only profile requires a stopped session. Auto settings remain available while listening when Free-only routing is off.')
                try:
                    self.engine.update_ai_auto(merged.get('free_cloud_config') or {}, {
                        'groq': merged.get('groq_api_key', ''), 'gemini': merged.get('gemini_api_key', ''),
                        'cloudflare': merged.get('cloudflare_api_token', ''),
                        'cloudflare_account_id': merged.get('cloudflare_account_id', ''),
                        'openrouter_api_key': merged.get('openrouter_api_key', '')})
                except Exception as exc:
                    raise BackendError(str(exc)) from None
                self._active_settings.update({key: merged[key] for key in changes})
                return {'immediate': sorted(changes), 'next_start': []}
            shared = {'mic_index', 'mic_device_key', 'rate', 'chunk'}
            primary = {'language', 'stt_engine', 'deepgram_api_key', 'assemblyai_api_key',
                       'stt_model',
                       'sarvam_api_key', 'sarvam_api_key_backup', 'gladia_api_key', 'gladia_region',
                       'gcp_credentials_path', 'aai_turn_cutoff', 'gcp_interim_flush',
                       'malayalam_transliteration'}
            secondary = {'dual_stt_enabled', 'secondary_language', 'secondary_stt_engine',
                         'secondary_stt_model',
                         'deepgram_api_key', 'assemblyai_api_key', 'sarvam_api_key',
                         'sarvam_api_key_backup', 'gladia_api_key', 'gladia_region', 'gcp_credentials_path',
                         'aai_turn_cutoff', 'gcp_interim_flush', 'malayalam_transliteration'}
            roles = set()
            if set(changes) & shared:
                roles.add('primary')
                if self._active_settings.get('dual_stt_enabled') or merged.get('dual_stt_enabled'):
                    roles.add('secondary')
            if set(changes) & primary: roles.add('primary')
            if set(changes) & secondary: roles.add('secondary')
            if 'azure_speech_region' in changes or 'ai4bharat_model_path' in changes:
                if merged.get('stt_engine') == 'azure' and 'azure_speech_region' in changes: roles.add('primary')
                if merged.get('stt_engine') == 'ai4bharat' and 'ai4bharat_model_path' in changes: roles.add('primary')
                if merged.get('dual_stt_enabled'):
                    if merged.get('secondary_stt_engine') == 'azure' and 'azure_speech_region' in changes: roles.add('secondary')
                    if merged.get('secondary_stt_engine') == 'ai4bharat' and 'ai4bharat_model_path' in changes: roles.add('secondary')
            if roles:
                if not hasattr(self, 'loop') or not self.loop or not self.loop.is_running():
                    raise BackendError('The live STT event loop is unavailable; settings were not applied.')
                future = self.engine.request_stt_restart(roles, merged,
                    secondary_enabled=(merged.get('dual_stt_enabled')
                                       if 'dual_stt_enabled' in changes else None),
                    rollback_values=dict(self._active_settings))
                self._reconnect_pending = True
                future.add_done_callback(lambda task: self._finish_stream_reconnect(task, changes))
                return {'immediate': [], 'next_start': [], 'pending': True,
                        'status': 'reconnecting', 'streams': sorted(roles)}
            effects = apply_live_patch(self.engine, changes)
            if self._active_settings is None: self._active_settings = {}
            self._active_settings.update({key: changes[key] for key in effects['immediate']})
            return effects

    def _finish_stream_reconnect(self, future, changes):
        success, message = True, ''
        try:
            future.result()
        except Exception as exc:
            success, message = False, type(exc).__name__
            logger.warning('Live STT reconnect failed; recovering saved settings (%s).', message)
        if success:
            with self.settings_lock:
                if self._active_settings is not None:
                    self._active_settings.update(changes)
        with self.settings_lock: self._reconnect_pending = False
        store = self.profile_store
        if store is None:
            logger.error('Live STT reconnect completed without an attached profile store.')
            return
        store.complete_runtime_apply(success, message)

    def stop(self):
        self.stop_requested.set()
        if getattr(self.engine, '_freepi_gate', None) is not None and getattr(self.engine, '_freepi_session_id', ''):
            self.engine._freepi_gate.end_session(self.engine._freepi_session_id)
            self.engine._freepi_session_id = ''
        # Freepi readiness is bound to one configured sermon session. Stop
        # invalidates it before any later session can reuse it.
        self.engine.ONWARDS_FREEPI_PROBE_OK = False
        self.engine._ONWARDS_PROBE_FINGERPRINT = ''
        if hasattr(self, 'verses'): self.verses.cancel()
        self.warmup.cancel()
        self.suggestions.cancel()
        self.outline.cancel()
        if self.loop and self.loop.is_running():
            try:self.loop.call_soon_threadsafe(self._signal_stop)
            except RuntimeError:pass  # The owned loop may have just completed.

    def panic(self):
        self.engine.trigger_panic()

    def _signal_stop(self):
        if self.engine.stop_event: self.engine.stop_event.set()

    async def _main(self, values):
        # Covers Stop during startup before engine.main has installed stop_event.
        self.warmup.start(self.engine, bool(values.get('local_llm_warm_at_start')),
                          stopped=self.stop_requested.is_set)
        task = asyncio.create_task(self.engine.main())
        while not task.done():
            if self.stop_requested.is_set(): self._signal_stop()
            await asyncio.wait([task], timeout=.1)
        await task

    def _run(self, values):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        try:
            if self.verification:
                from backend_verification import isolated_engine
                with isolated_engine(self.engine, silent=values.get('qa_bot_silence') is True, notes_fixture=values.get('qa_notes_fixture') is True): self.loop.run_until_complete(self._main(values))
            else:
                self.loop.run_until_complete(self._main(values))
            self.warmup.cancel()
            self.suggestions.cancel()
            self.outline.cancel()
            self.stop_requested.set()
            self.checkpoint('stopped')
            if hasattr(self, 'operator'): self.operator.normal_stop_save()
            if not (hasattr(self, 'operator') and self.operator.emergency):
                with self.settings_lock:
                    save_values = {**values, **(self._active_settings or {})}
                self._save_session(save_values)
        except Exception:
            self.warmup.cancel()
            self.suggestions.cancel()
            self.outline.cancel()
            self.checkpoint('error')
            logging.getLogger(__name__).exception('Backend engine or session processing failed')
            self.error = 'Engine or session processing failed. Inspect the private backend log.'
            self.publisher.emit('state', state='error')
        finally:
            self.stop_requested.set()
            self.suggestions.cancel()
            self.outline.cancel()
            self.suggestions.join()
            if hasattr(self,'bot'):self.bot.drain_delivery()
            if hasattr(self,'verses'):self.verses.join()
            pending = asyncio.all_tasks(self.loop)
            for task in pending: task.cancel()
            if pending: self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            # A cancelled async task can leave a synchronous model call in the
            # loop's executor. Retain Stopping until owned calls have returned.
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
            self.loop.close()
            self.loop = None

    def session_snapshot(self):
        snapshot = self.engine.get_session_snapshot() if self.has_started else {}
        snapshot['stream_languages'] = {'primary': self.engine.PRIMARY_LANGUAGE, 'secondary': self.engine.SECONDARY_LANGUAGE}
        feed = self.publisher.snapshot() or {}
        snapshot['raw_preview'] = {role: '\n'.join(row['text'] for row in feed.get('transcripts', [])
            if row['stream'] == role and row['is_final'])[-2000:] for role in ('primary', 'secondary')}
        return snapshot

    def checkpoint(self, reason):
        if not self.has_started: return
        try:
            with self.recovery.lock:
                if reason == 'autosave' and self.stop_requested.is_set(): return
                snapshot = self.session_snapshot()
                self.recovery.save(snapshot, reason)
        except Exception:
            logging.getLogger(__name__).exception('Session recovery checkpoint failed')
            self.recovery.error = 'Session checkpoint could not be saved. Inspect the private backend log.'

    def autosave(self):
        if self.state() in ('starting', 'running') and time.monotonic() >= self.checkpoint_due:
            self.checkpoint_due = time.monotonic() + 15
            self.checkpoint('autosave')
            if hasattr(self, 'operator') and not self.operator.snapshot()['busy']:
                self.operator.save(autosave=True)

    def _save_session(self, values):
        if hasattr(self, 'notes'):
            try: self.notes.on_stop(bool(values.get('auto_save_notes')))
            except Exception:
                self.notes.auto.update(status='failed', message='Transcript export could not be saved. Session-library and recovery saves are separate; check their status. No summary request was started.')
                logging.getLogger(__name__).exception('Stopped session transcript export failed')



class BackendHost:
    def __init__(self, config, publisher, runtime, devices, clock=None):
        from desktop_control import DesktopControl
        from desktop_settings import DesktopSettings
        self.config, self.publisher, self.runtime = config, publisher, runtime
        self.verification = bool(getattr(runtime, 'verification', False))
        self.closing = False
        self._unavailable_pinned_device = None
        self.notice = 'Recognition is stopped. Automatic listening requires this computer’s explicit startup preference.'
        self.inventory = devices if isinstance(devices, DeviceInventory) else DeviceInventory(lambda: devices, initial=devices)
        self.inventory.on_change = self._device_inventory_changed
        self.clock = clock
        self.store = ProfileStore(config, self.state, self.device_rows, self.device_status, runtime=runtime)
        runtime.profile_store = self.store
        self.settings = DesktopSettings(self.store.read, self.store.apply)
        if hasattr(runtime, 'notes'): runtime.notes.prepare_provider = self.prepare_notes_provider
        if hasattr(runtime, 'verses'): runtime.verses.translation = lambda: self.store.load()[0].get('bible_translation', 'kjv')
        from desktop_bot import DesktopBot
        self.bot = DesktopBot(runtime,self.store.load)
        runtime.bot = self.bot
        from desktop_sync import SettingsSync
        sync_options={}
        if runtime.verification:
            from backend_verification import verification_download
            sync_options['fetch']=verification_download
        self.sync=SettingsSync(config,self.store.load,self.store.apply_sync,self.sync_ready,**sync_options)
        from desktop_connections import Connections
        runtime.connections=Connections(runtime,self.store,self.settings)
        self.store.mic_test_busy=lambda:self.inventory.test_busy
        self.store.blocked=lambda:self.sync.busy or runtime.connections.busy
        self.sync.auto_start()
        self.publisher.begin({'streams': {}}, origin='callback-replay' if runtime.verification else 'engine')
        self.control = DesktopControl(publisher, self.state, self.start, runtime.stop, enabled=True, settings=self.settings,
                                      panic=runtime.panic, recovery=getattr(runtime, 'recovery', None),
                                      suggestions=getattr(runtime, 'suggestions', None), outline=getattr(runtime, 'outline', None),bot=self.bot,sync=self.sync,operator=getattr(runtime,'operator',None),verses=getattr(runtime,'verses',None), notes=getattr(runtime,'notes',None), connections=runtime.connections,
                                      engine=getattr(runtime, 'engine', None), preference_path=runtime.profile/'approval-preferences.json',
                                      refresh_devices=self.request_device_refresh,
                                      test_microphone=self.test_microphone)

    @property
    def devices(self): return self.inventory.snapshot()['devices']

    def device_rows(self): return self.inventory.snapshot()['devices']

    def device_status(self):
        snapshot = self.inventory.snapshot()
        return {key: snapshot[key] for key in ('status', 'message')} | {'test': snapshot['test']}

    def request_device_refresh(self):
        return self.inventory.refresh()

    def test_microphone(self, device_id, stable_key):
        values, _ = self.store.load()
        return self.inventory.test_microphone(device_id, stable_key,
            values.get('rate', 16000), values.get('chunk', 4096))

    def _device_inventory_changed(self, changed):
        active = self.runtime.active_settings() if hasattr(self.runtime, 'active_settings') else None
        if not active: return
        devices = self.inventory.snapshot()['devices']
        stable_key = active.get('mic_device_key')
        if stable_key == 'system-default':
            selected = next((row for row in devices if row.get('is_default')), None)
            if not selected or selected['id'] == active.get('mic_index'): return
        else:
            selected = next((row for row in devices if row.get('stable_id') == stable_key), None)
            if selected is None:
                if stable_key:
                    self._unavailable_pinned_device = stable_key
                    self.notice = 'Pinned microphone unavailable; waiting for that same device. No other input will be selected.'
                return
            if selected['id'] == active.get('mic_index') and self._unavailable_pinned_device != stable_key: return
            self._unavailable_pinned_device = None
        if selected:
            try:
                self.runtime.apply_live_settings({'mic_index': selected['id'], 'mic_device_key': stable_key})
                self.notice = ('System-default microphone changed; reconnecting the active stream.'
                               if stable_key == 'system-default' else
                               'Pinned microphone returned; reconnecting the active stream to that device.')
            except BackendError:
                self.notice = 'Microphone changed; waiting for the current settings action to finish.'

    def prepare_notes_provider(self):
        # Saved-session summaries can initialize clients without opening audio or Chrome.
        # Once listening has initialized the engine, saved changes still apply on next Start.
        if self.runtime.has_started: return
        if self.runtime.state() != 'stopped' or self.sync.busy: raise BackendError('Wait for settings and engine work to finish.')
        values, _ = self.store.load()
        mapped = configuration(values, self.config, self.runtime.engine, None)
        mapped.update(watcher_enabled=False, watcher_require_approval=True, live_points_enabled=False,
                      begin_observer_session=False)
        self.runtime.engine.configure(**mapped)
        self.runtime.operator.apply_mode()

    def sync_ready(self):
        return self.state()=='stopped' and self.bot.snapshot()['status'] in ('stopped','failed')

    def state(self):
        return 'closed' if self.closing else self.runtime.state()

    def start(self):
        if self.inventory.test_busy:
            self.inventory.cancel_microphone_test()
            if self.inventory.test_busy:
                self.notice = 'The local microphone check is still closing. Wait a moment before Start.'
                return False
        if self.sync.busy:
            self.notice='Wait for settings sync before starting recognition.'
            return False
        values, _ = self.store.load()
        schedule_notice = ''
        try:
            values, scheduled = effective_start_settings(values, self.clock() if self.clock else None)
            schedule_notice = ('Smart Schedule selected ' + scheduled +
                               (' with English secondary. ' if scheduled != 'English' else ' only. ')) if scheduled else ''
            from desktop_settings import project, validate_changes, SettingsError
            inventory = self.inventory.snapshot()['devices']
            selected = (next((device for device in inventory if device.get('is_default')), None)
                        if values.get('mic_device_key') == 'system-default' else
                        next((device for device in inventory if device['stable_id'] == values.get('mic_device_key')), None)
                        if values.get('mic_device_key') else None)
            if not values.get('mic_device_key') and not self.verification:
                raise BackendError('Confirm the microphone in Settings after device discovery. This prevents an index change from selecting different hardware.')
            if values.get('mic_device_key') and selected is None:
                if values.get('mic_device_key') == 'system-default':
                    raise BackendError('The system-default microphone is unavailable. Refresh devices or choose a pinned input.')
                raise BackendError('The selected microphone is unavailable. Choose an available input; VerseView will not switch microphones automatically.')
            if selected is not None: values['mic_index'] = selected['id']
            validate_changes(project(values), project(values), inventory)
            if values.get('mic_index') not in {device['id'] for device in inventory}:
                raise BackendError('The selected microphone is no longer an input device. Choose a microphone in Settings and save before starting.')
            result = self.runtime.start(values, self.config, self.confirm)
            self.notice = schedule_notice + 'Engine start requested; device/provider readiness is reported separately.'
            return result
        except (BackendError, SettingsError, RecoveryError) as exc:
            self.notice = schedule_notice + str(exc)
            return False
        except Exception:
            logging.getLogger(__name__).exception("Backend configuration failed")
            self.notice = "Could not configure the engine. Inspect the private backend log."
            return False

    def confirm(self, *args):
        return self.control.confirm(*args, cancelled=lambda: self.closing or self.runtime.stop_requested.is_set())

    def tick(self):
        self.sync.tick()
        if hasattr(self.runtime, 'autosave'): self.runtime.autosave()
        if hasattr(self.runtime, 'notes'): self.runtime.notes.tick()
        from desktop_setup import preview
        try: self.control.session_setup = preview(self.store.load()[0], self.clock() if self.clock else None, self.devices)
        except (OSError, ValueError): self.control.session_setup = dict(status='invalid', message='Settings are unavailable.')
        self.control.tick()
        cloud = (self.runtime.engine.free_cloud_status() if hasattr(getattr(self.runtime, 'engine', None), 'free_cloud_status') else {})
        cloud_notice = ' '.join(f'{role}: {state["message"]}' for role, state in cloud.items() if state['kind'] != 'ok')
        self.publisher.emit('host', value={'managed': True, 'notice': self.runtime.error or cloud_notice or self.notice,
                                           'verification': self.runtime.verification,
                                           'ai_routes': cloud,
                                           'warmup': self.runtime.warmup.snapshot() if hasattr(self.runtime, 'warmup') else None})

    def close(self):
        self.closing = True
        self.runtime.stop()
        bot_closed=self.bot.close()
        sync_closed=self.sync.close()
        self.control.close()
        if self.runtime.thread: self.runtime.thread.join(timeout=25)
        verses = getattr(self.runtime, 'verses', None)
        if verses: verses.join()
        notes = getattr(self.runtime, 'notes', None)
        if notes:
            if notes.worker: notes.worker.join(timeout=20)
            notes.tick()
            if notes.worker: notes.worker.join(timeout=20)
            if notes.busy or notes.pending_auto: return False
        connections=getattr(self.runtime,'connections',None)
        if connections and connections.worker:
            connections.cancelled.set();connections.worker.join(timeout=2)
            if connections.busy:return False
        worker = getattr(getattr(self.runtime,'operator',None),'worker',None)
        if not bot_closed or not sync_closed or self.runtime.thread and self.runtime.thread.is_alive() or worker and worker.is_alive(): return False
        self.publisher.close()
        return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', required=True)
    parser.add_argument('--verify-isolated', action='store_true')
    args = parser.parse_args()
    profile = Path(args.profile).resolve()
    if args.verify_isolated and (os.getenv('VV_PREVIEW_TEST_PROFILE') != '1' or 'QA' not in profile.parts):
        parser.error('Verification requires the explicit QA profile')
    profile.mkdir(mode=0o700, parents=True, exist_ok=True)
    lease = ProfileLock(profile)
    atexit.register(lease.close)
    os.environ['VERSEVIEW_PROFILE_DIRECTORY'] = str(profile)
    os.environ['VERSEVIEW_OBSERVER'] = '1'
    os.environ['VERSEVIEW_OBSERVER_DIRECTORY'] = str(profile / 'Observer')
    import settings as config
    import observer_feed
    shutdown = threading.Event()
    def parent_input():
        for line in sys.stdin:
            try:
                if json.loads(line) == {'action': 'shutdown'}: break
            except ValueError: pass
        shutdown.set()  # Parent pipe EOF must also stop recognition.
    threading.Thread(target=parent_input, name='BackendParent', daemon=True).start()
    for name in ('SIGTERM', 'SIGINT'):
        if hasattr(signal, name): signal.signal(getattr(signal, name), lambda *_: shutdown.set())
    runtime = EngineRuntime(observer_feed._publisher, profile, args.verify_isolated)
    if args.verify_isolated:
        devices = [{'id': 0, 'stable_id': hashlib.sha256(b'verification-input').hexdigest()[:32],
                    'label': 'Verification microphone — no audio capture'}]
    else:
        # Enumeration is asynchronous so launch never waits on a driver or permission prompt.
        devices = DeviceInventory(enumerate_input_devices)
    clock = None
    if args.verify_isolated:
        from backend_verification import verification_time
        clock = verification_time
    host = BackendHost(config, observer_feed._publisher, runtime, devices, clock=clock)
    host.tick()
    observer_feed._publisher.flush()
    print(json.dumps({'ready': True, 'pid': os.getpid(), 'frozen': bool(getattr(sys, 'frozen', False)),
                      'verification': args.verify_isolated, 'guiImported': 'vv_gui' in sys.modules or 'tkinter' in sys.modules}), flush=True)
    try:
        while not shutdown.wait(.15): host.tick()
    finally:
        warned=False
        while not host.close():
            if not warned:
                print(json.dumps({'error': 'Backend still stopping; process retained for cleanup'}), flush=True)
                warned=True
            time.sleep(.2)


if __name__ == '__main__':
    if os.getenv('VV_RUN_BOT') == '1':
        import runpy
        runpy.run_path(str(Path(getattr(sys,'_MEIPASS',Path(__file__).parent))/'vv_discord_bot.py'),run_name='__main__')
    else:
        main()
