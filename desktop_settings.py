"""Non-secret desktop settings projection and stopped-engine settings transaction."""
import copy
import hashlib
import json
import math
import re
import threading
from urllib.parse import urlsplit
import uuid
import desktop_setup
import desktop_options

LANGUAGES = {'English': 'en', 'Malayalam': 'ml', 'Hindi': 'hi', 'Multi-Language': 'multi'}
PROVIDERS = {'deepgram': 'Deepgram', 'sarvam': 'Sarvam AI',
             'assemblyai_pro': 'AssemblyAI (Universal-3 Pro)',
             'assemblyai_multilingual': 'AssemblyAI (Universal-3 Multilingual)',
             'gladia': 'Gladia', 'gcp': 'Google Cloud STT', 'local_whisper': 'Local Whisper', 'azure': 'Azure Speech', 'ai4bharat': 'AI4Bharat IndicConformer (local)'}
DEEPGRAM_MODELS = {'nova-3', 'nova-2'}

def models_for(provider, language):
    if provider != 'deepgram': return {'auto'}
    return {'nova-3', 'nova-2'} if language in ('en', 'hi') else {'nova-3'}
BIBLES = ['KJV', 'WEB', 'ASV', 'NET', 'NLT', 'NIV', 'ESV', 'NASB', 'NKJV', 'AMP', 'CSB', 'MSG', 'OEB', 'WEBBE']
DETECTION_DEFAULTS = {'confidence': .75, 'manual_confirm': True, 'verify': True,
                      'verse_interrupt': False, 'spoken_numeral_mode': False, 'smart_amen': True,
                      'auto_clear_verse': True, 'auto_clear_verse_seconds': 60, 'auto_save_notes': True}
DETECTION_WIDGETS = {'confidence': 'conf_var', 'manual_confirm': 'manual_var',
                     'verify': 'verify_var', 'verse_interrupt': 'verse_interrupt_var',
                     'spoken_numeral_mode': 'spoken_numeral_var', 'smart_amen': 'smart_amen_var',
                     'auto_clear_verse': 'auto_clear_verse_var', 'auto_save_notes': 'auto_save_var'}
WATCHER_DEFAULTS = {'watcher_enabled': False, 'watcher_provider': 'groq', 'watcher_batch_interval': 5.,
                    'watcher_auto_confidence': .85, 'watcher_passive_confidence': .60,
                    'watcher_window_lines': 10, 'watcher_window_seconds': 40, 'watcher_cooldown': 60}
WATCHER_PROVIDERS = {'groq': 'Groq', 'cerebras': 'Cerebras', 'mistral': 'Mistral', 'local': 'Local LLM', 'freepi': 'FreePI (separate opt-in)'}
WATCHER_ENTRIES = dict(watcher_batch_interval='watcher_interval_entry', watcher_auto_confidence='watcher_auto_conf_entry',
                       watcher_passive_confidence='watcher_passive_conf_entry', watcher_window_lines='watcher_window_lines_entry',
                       watcher_window_seconds='watcher_window_seconds_entry', watcher_cooldown='watcher_cooldown_entry')


def valid_watcher(key, value):
    if key == 'watcher_enabled': return type(value) is bool
    if key == 'watcher_provider': return isinstance(value, str) and value in WATCHER_PROVIDERS
    if type(value) not in (int, float) or not math.isfinite(value): return False
    bounds = {'watcher_batch_interval': (1, 300), 'watcher_auto_confidence': (0, 1), 'watcher_passive_confidence': (0, 1),
              'watcher_window_lines': (1, 100), 'watcher_window_seconds': (5, 600), 'watcher_cooldown': (0, 3600)}
    low, high = bounds[key]
    return low <= value <= high and (key not in ('watcher_window_lines', 'watcher_window_seconds', 'watcher_cooldown') or type(value) is int)


FIELDS = {'language', 'stt_engine', 'dual_stt_enabled', 'secondary_language',
          'secondary_stt_engine', 'stt_model', 'secondary_stt_model',
          'mic_index', 'mic_device_key', 'remote_url', 'bible_translation'} | DETECTION_DEFAULTS.keys() | WATCHER_DEFAULTS.keys() | desktop_setup.DEFAULTS.keys() | desktop_options.DEFAULTS.keys()


def valid_detection(key, value):
    if key == 'confidence':
        return type(value) in (int, float) and math.isfinite(value) and .5 <= value <= 1
    if key == 'auto_clear_verse_seconds':
        return type(value) is int and 5 <= value <= 3600
    return type(value) is bool


class SettingsError(ValueError):
    pass


LIVE_ENGINE_FIELDS = {
    'confidence': 'CONFIDENCE_THRESHOLD', 'manual_confirm': 'REQUIRE_MANUAL_CONFIRM',
    'verify': 'REQUIRE_VERIFY', 'verse_interrupt': 'VERSE_INTERRUPT_ENABLED',
    'smart_amen': 'SMART_AMEN_ENABLED', 'auto_clear_verse': 'AUTO_CLEAR_VERSE_ENABLED',
    'auto_clear_verse_seconds': 'AUTO_CLEAR_VERSE_SECONDS', 'cooldown': 'COOLDOWN',
    'dedup_window': 'DEDUP_WINDOW', 'bible_translation': 'BIBLE_TRANSLATION',
    'llm_enabled': 'LLM_ENABLED',
    'discord_log_include_transcripts': 'DISCORD_LOG_INCLUDE_TRANSCRIPTS',
    'onwards_mode': 'ONWARDS_MODE', 'onwards_provider': 'ONWARDS_PROVIDER',
    'onwards_model': 'ONWARDS_MODEL', 'onwards_endpoint': 'ONWARDS_ENDPOINT',
    'onwards_transcript_preference': 'ONWARDS_TRANSCRIPT_PREFERENCE',
    'onwards_interval': 'ONWARDS_INTERVAL', 'onwards_timeout': 'ONWARDS_TIMEOUT',
    'onwards_max_advances': 'ONWARDS_MAX_ADVANCES',
    'onwards_requests_per_minute': 'ONWARDS_REQUESTS_PER_MINUTE',
    'onwards_max_requests': 'ONWARDS_MAX_REQUESTS',
    'onwards_instructions': 'ONWARDS_INSTRUCTIONS',
    'onwards_freepi_terms_reviewed': 'ONWARDS_FREEPI_TERMS_REVIEWED',
    'onwards_freepi_external_consent': 'ONWARDS_FREEPI_EXTERNAL_CONSENT',
    'onwards_freepi_use_basis': 'ONWARDS_FREEPI_USE_BASIS',
}


def apply_live_patch(engine, changes):
    """Apply scalar settings that engine callbacks read prospectively, with rollback."""
    immediate = {key: value for key, value in changes.items() if key in LIVE_ENGINE_FIELDS or key in ('spoken_numeral_mode', 'auto_save_notes')}
    previous = {key: getattr(engine, LIVE_ENGINE_FIELDS[key]) for key in immediate if key in LIVE_ENGINE_FIELDS}
    numeral_before = getattr(engine, 'SPOKEN_NUMERAL_MODE', False) if 'spoken_numeral_mode' in immediate else None
    onwards_changed = any(key.startswith('onwards_') for key in immediate)
    onwards_generation_before = getattr(engine, '_onwards_generation', None)
    try:
        for key, value in immediate.items():
            if key in LIVE_ENGINE_FIELDS: setattr(engine, LIVE_ENGINE_FIELDS[key], value)
            elif key == 'spoken_numeral_mode':
                engine.SPOKEN_NUMERAL_MODE = value
                engine.set_spoken_numeral_mode(value)
        if onwards_changed:
            engine._stop_onwards()
            if getattr(engine, 'ONWARDS_PROVIDER', '') == 'freepi':
                engine.ONWARDS_FREEPI_PROBE_OK = False
                engine._ONWARDS_PROBE_FINGERPRINT = ''
        if previous.get('discord_log_include_transcripts') is True and not immediate.get('discord_log_include_transcripts', True):
            live_log = getattr(engine, '_discord_live_log', None)
            if live_log is not None:
                live_log.revoke_transcript_sharing()
    except Exception:
        for key, value in previous.items(): setattr(engine, LIVE_ENGINE_FIELDS[key], value)
        if numeral_before is not None:
            engine.SPOKEN_NUMERAL_MODE = numeral_before
            try: engine.set_spoken_numeral_mode(numeral_before)
            except Exception: pass
        if onwards_generation_before is not None:
            engine._onwards_generation = onwards_generation_before
        raise
    return {'immediate': sorted(immediate), 'next_start': sorted(set(changes) - set(immediate))}


def providers_for(language):
    allowed = ['deepgram', 'gladia', 'gcp', 'local_whisper']
    if language == 'multi': allowed.remove('gladia')
    if language in ('en', 'ml'): allowed.append('azure')
    if language == 'ml': allowed.append('ai4bharat')
    if language in ('ml', 'hi'):
        allowed.insert(1, 'sarvam')
    if language == 'ml':
        allowed.remove('deepgram')
    if language == 'en':
        allowed[1:1] = ['assemblyai_pro', 'assemblyai_multilingual']
    if language == 'multi':
        allowed.insert(1, 'assemblyai_multilingual')
    return allowed


def valid_url(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 512 or re.search(r'\s|[\x00-\x1f\x7f]', value):
        return False
    try:
        parsed = urlsplit(value)
        return (parsed.scheme in ('http', 'https') and bool(parsed.hostname) and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment
                and (parsed.port is None or 1 <= parsed.port <= 65535))
    except ValueError:
        return False


def project(raw):
    """Explicit allowlist: never export a settings dictionary or provider credentials."""
    language = {'Hindi Nova-3': 'Hindi', 'Hindi Sarvam AI': 'Hindi'}.get(raw.get('language'), raw.get('language'))
    provider = lambda key: 'assemblyai_pro' if raw.get(key) == 'assemblyai' else raw.get(key)
    return {**desktop_options.project(raw), **desktop_setup.project(raw), 'language': language if language in LANGUAGES else '',
            'stt_engine': provider('stt_engine') if provider('stt_engine') in PROVIDERS else '',
            'dual_stt_enabled': raw.get('dual_stt_enabled') is True,
            'secondary_language': raw.get('secondary_language') if raw.get('secondary_language') in ('en', 'ml', 'hi') else None,
            'secondary_stt_engine': provider('secondary_stt_engine') if provider('secondary_stt_engine') in PROVIDERS else '',
            'stt_model': raw.get('stt_model') if raw.get('stt_model') in models_for(provider('stt_engine'), LANGUAGES.get(language, '')) else 'nova-3' if provider('stt_engine') == 'deepgram' else 'auto',
            'secondary_stt_model': raw.get('secondary_stt_model') if raw.get('secondary_stt_model') in models_for(provider('secondary_stt_engine'), raw.get('secondary_language')) else 'nova-3' if provider('secondary_stt_engine') == 'deepgram' else 'auto',
            'mic_index': raw.get('mic_index') if type(raw.get('mic_index')) is int else -1,
            'mic_device_key': raw.get('mic_device_key') if raw.get('mic_device_key') == 'system-default' or isinstance(raw.get('mic_device_key'), str) and re.fullmatch(r'[a-f0-9]{32}', raw.get('mic_device_key')) else '',
            'remote_url': raw.get('remote_url') if valid_url(raw.get('remote_url')) else '',
            'bible_translation': str(raw.get('bible_translation', '')).upper() if str(raw.get('bible_translation', '')).upper() in BIBLES else '',
            **{key: raw.get(key, default) if valid_detection(key, raw.get(key, default)) else default
               for key, default in DETECTION_DEFAULTS.items()},
            **{key: raw.get(key, default) if valid_watcher(key, raw.get(key, default)) else default
               for key, default in WATCHER_DEFAULTS.items()}}


def validate_changes(changes, current, devices):
    if not isinstance(changes, dict) or not changes or not set(changes) <= FIELDS:
        raise SettingsError('Only the displayed speech, detection and connection settings can be changed.')
    for key, value in changes.items():
        if key in desktop_options.DEFAULTS:
            valid = desktop_options.valid(key, value)
        elif key in desktop_setup.DEFAULTS:
            valid = desktop_setup.valid(key, value)
        elif key in WATCHER_DEFAULTS:
            valid = valid_watcher(key, value)
        elif key in DETECTION_DEFAULTS:
            valid = valid_detection(key, value)
        elif key == 'dual_stt_enabled':
            valid = type(value) is bool
        elif key == 'mic_index':
            valid = type(value) is int
        elif key == 'mic_device_key':
            valid = isinstance(value, str) and (not value or value == 'system-default' or bool(re.fullmatch(r'[a-f0-9]{32}', value)))
        elif key == 'secondary_language':
            valid = value is None or isinstance(value, str)
        elif key in ('stt_model', 'secondary_stt_model'):
            valid = isinstance(value, str) and value in DEEPGRAM_MODELS | {'auto'}
        else:
            valid = isinstance(value, str)
        if not valid:
            if key == 'schedule_timezone': raise SettingsError('Time zone unavailable. Use system, UTC or an IANA zone supported on this computer.')
            if key == 'service_schedule': raise SettingsError('Use up to 16 valid day/time/language entries without duplicate slots.')
            if key == 'desktop_panic_shortcut': raise SettingsError('Use F1–F12, Shift+Escape, or a supported modified shortcut. Quit/debug shortcuts are reserved.')
            raise SettingsError('Invalid settings value.')
    result = dict(current)
    result.update(changes)
    if result['watcher_passive_confidence'] > result['watcher_auto_confidence']:
        raise SettingsError('Watcher suggestion threshold must not exceed its high-confidence threshold.')
    if result['language'] not in LANGUAGES or result['stt_engine'] not in providers_for(LANGUAGES[result['language']]):
        raise SettingsError('Choose a supported primary language and provider combination.')
    if type(result['dual_stt_enabled']) is not bool or result['secondary_language'] not in (None, 'en', 'ml', 'hi'):
        raise SettingsError('Choose a valid secondary language and dual speech setting.')
    if result['secondary_stt_engine'] not in PROVIDERS:
        raise SettingsError('Choose a supported secondary provider.')
    if result['dual_stt_enabled'] and (not result['secondary_language'] or result['secondary_stt_engine'] not in providers_for(result['secondary_language'])):
        raise SettingsError('Choose a supported secondary language and provider combination.')
    if (result['stt_engine'] == 'gladia' or
            result['dual_stt_enabled'] and result['secondary_stt_engine'] == 'gladia') and result.get('gladia_region_confirmed') is not True:
        raise SettingsError('Confirm whether Gladia will process audio in the EU or US region before starting.')
    for model_key, provider_key in (('stt_model', 'stt_engine'), ('secondary_stt_model', 'secondary_stt_engine')):
        model = result.get(model_key, 'auto')
        language = LANGUAGES.get(result.get('language'), '') if provider_key == 'stt_engine' else result.get('secondary_language')
        if model not in models_for(result.get(provider_key), language):
            if result.get(provider_key) != 'deepgram': result[model_key] = 'auto'
            else: result[model_key] = 'nova-3'
    if result['mic_device_key'] == 'system-default':
        selected = next((row for row in devices if row.get('is_default')), None)
        if not selected:
            raise SettingsError('No system-default microphone is available. Refresh devices or choose a pinned input.')
        result['mic_index'] = selected['id']
    elif type(result['mic_index']) is not int or result['mic_index'] < 0:
        raise SettingsError('That microphone is unavailable. Refresh the detector device list.')
    if result['mic_device_key'] != current.get('mic_device_key', '') and result['mic_device_key'] != 'system-default':
        selected = next((row for row in devices if row.get('stable_id') == result['mic_device_key']), None)
        if not selected or selected['id'] != result['mic_index']:
            raise SettingsError('That microphone changed or disconnected. Refresh the device list and choose an available input.')
    elif result['mic_device_key'] != 'system-default' and result['mic_index'] != current['mic_index']:
        selected = next((row for row in devices if row.get('id') == result['mic_index']), None)
        if not selected:
            raise SettingsError('That microphone is unavailable. Refresh the detector device list.')
        if selected.get('stable_id'): result['mic_device_key'] = selected['stable_id']
    if not valid_url(result['remote_url']):
        raise SettingsError('Use an HTTP or HTTPS VerseVIEW URL without credentials, query parameters, or a fragment.')
    if result['bible_translation'] not in BIBLES:
        raise SettingsError('Choose a supported Bible translation.')
    if result.get('onwards_provider') == 'custom' and (
            not result.get('onwards_endpoint') or not result.get('onwards_model')):
        raise SettingsError('A custom ONWARDS provider needs a validated endpoint and model name.')
    if result.get('onwards_provider') == 'freepi' and not (
            result.get('onwards_freepi_terms_reviewed') is True
            and result.get('onwards_freepi_external_consent') is True
            and result.get('onwards_freepi_use_basis') in ('personal', 'written_authorization')):
        raise SettingsError('Freepi stays unavailable until its terms are reviewed, consent is completed outside VerseView, and the API key use basis is confirmed.')
    if (result.get('onwards_provider') == 'freepi'
            and result.get('onwards_freepi_use_basis') == 'written_authorization'
            and not str(result.get('onwards_freepi_authorization_ref') or '').strip()):
        raise SettingsError('Prior written authorization for church or organizational Freepi use needs a written agreement reference.')
    freepi_roles = []
    if result.get('watcher_provider') == 'freepi': freepi_roles.append(('watcher', 'freepi_watcher_data_ack'))
    if result.get('outline_provider') == 'freepi': freepi_roles.append(('outline', 'freepi_outline_data_ack'))
    if result.get('summary_provider') == 'freepi': freepi_roles.append(('summary', 'freepi_summary_data_ack'))
    if freepi_roles:
        if not (result.get('onwards_freepi_terms_reviewed') is True
                and result.get('onwards_freepi_external_consent') is True
                and result.get('onwards_freepi_use_basis') in ('personal', 'written_authorization')):
            raise SettingsError('FreePI roles need terms review, provider-side consent, and an eligible use basis.')
        if (result.get('onwards_freepi_use_basis') == 'written_authorization'
                and not str(result.get('onwards_freepi_authorization_ref') or '').strip()):
            raise SettingsError('Prior written authorization needs a recorded agreement reference.')
        missing = [role for role, ack in freepi_roles if result.get(ack) is not True]
        if missing:
            raise SettingsError('Each selected FreePI role needs its separate data-submission acknowledgment: ' + ', '.join(missing) + '.')
    returned = set(changes) | ({'mic_device_key'} if 'mic_index' in changes else set())
    if 'stt_engine' in changes: returned.add('stt_model')
    if 'secondary_stt_engine' in changes: returned.add('secondary_stt_model')
    if 'mic_device_key' in changes and result['mic_device_key'] == 'system-default': returned.add('mic_index')
    return {key: result[key] for key in returned}


class DesktopSettings:
    """Only refresh/save access GUI fields; both are called on the GUI thread."""
    def __init__(self, read, apply):
        self.read, self.apply = read, apply
        self.lock = threading.Lock()
        self.signature, self.raw, self.view = None, None, None
        self.refresh()

    def refresh(self):
        try:
            raw = self.read()
            devices = [{'id': row['id'], 'stable_id': row.get('stable_id', ''), 'label': str(row['label'])[:160],
                        'is_default': row.get('is_default') is True} for row in raw['devices'][:256]
                       if type(row.get('id')) is int and row['id'] >= 0]
            settings_values = dict(raw.get('values', {}))
            if settings_values.get('mic_device_key') == 'system-default': settings_values.pop('mic_index', None)
            settings_raw = {'values': settings_values, 'storage_revision': raw.get('storage_revision')}
            signature = hashlib.sha256(json.dumps(settings_raw, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            device_signature = hashlib.sha256(json.dumps(devices, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            with self.lock:
                revision = self.view['revision'] if self.signature == signature and self.view else uuid.uuid4().hex
                self.raw, self.signature = raw, signature
                from desktop_cloud_settings import project_cloud
                values = project(raw['values'])
                device_revision = (self.view.get('devices_revision') if self.view and self.view.get('_device_signature') == device_signature
                                   else uuid.uuid4().hex)
                active_values = project(raw['active_values']) if isinstance(raw.get('active_values'), dict) else None
                effects = raw.get('apply_effects') if isinstance(raw.get('apply_effects'), dict) else {'immediate': [], 'next_start': []}
                effect_lists = {key: [item for item in effects.get(key, []) if isinstance(item, str) and item in FIELDS][:len(FIELDS)]
                                for key in ('immediate', 'next_start')}
                effect_lists.update(pending=effects.get('pending') is True,
                                    status=effects.get('status') if effects.get('status') in ('reconnecting','applied','recovered','recovery_required') else '',
                                    streams=[role for role in effects.get('streams', []) if role in ('primary','secondary')][:2],
                                    message=effects.get('message', '')[:180] if isinstance(effects.get('message'), str) else '')
                effects = effect_lists
                self.view = {'revision': revision, 'values': values, 'active_values': active_values,
                             'apply_effects': effects, 'devices': devices,
                             'audio_status': raw.get('audio_status', {}),
                             'devices_revision': device_revision,
                             'devices_status': raw.get('devices_status', {'status': 'ready', 'message': ''}),
                             '_device_signature': device_signature, 'cloud': project_cloud(raw['values'])}
        except Exception:
            with self.lock:
                self.raw, self.signature, self.view = None, None, None

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.view)

    def save(self, revision, changes):
        self.refresh()
        with self.lock:
            if not self.view:
                raise SettingsError('Settings are unavailable. Check detector settings.')
            if revision != self.view['revision']:
                raise SettingsError('Settings changed elsewhere. Reload the form before saving.')
            if isinstance(changes, dict) and set(changes) == {'cloud_settings'}:
                from desktop_cloud_settings import validate_cloud
                checked = validate_cloud(changes['cloud_settings'], self.raw['values'])
            elif isinstance(changes,dict) and set(changes)=={'connection_secrets'}:
                checked=desktop_options.validate_secrets(changes['connection_secrets'])
            else:
                checked = validate_changes(changes, self.view['values'], self.view['devices'])
            storage_revision = self.raw.get('storage_revision')
        self.apply(checked, storage_revision)
        self.refresh()


class GuiSettings:
    """Uses the legacy GUI fields and existing settings store without reloading the GUI."""
    def __init__(self, gui, config):
        self.gui, self.config = gui, config
        self.last_apply = {'immediate': [], 'next_start': []}

    def storage(self):
        path = self.config._settings_path()
        if not path.exists():
            return {}, 'missing'
        data = path.read_bytes()
        value = json.loads(data)
        if not isinstance(value, dict):
            raise SettingsError('Settings file is invalid.')
        return value, hashlib.sha256(data).hexdigest()

    def read(self):
        _, revision = self.storage()
        saved, _ = self.storage()
        mic_rows = getattr(self.gui, 'mic_device_map', {})
        if mic_rows:
            devices = [{'id': row['id'], 'stable_id': row['stable_id'], 'label': label,
                        'is_default': row.get('is_default') is True}
                       for label, row in mic_rows.items()
                       if type(row.get('id')) is int and row['id'] >= 0 and row.get('available', True)]
        else:
            devices = [{'id': index, 'stable_id': hashlib.sha256(f'legacy:{index}:{label}'.encode()).hexdigest()[:32], 'label': label}
                       for label, index in self.gui.mic_map.items() if type(index) is int and index >= 0]
        active = getattr(self.gui, '_desktop_active_settings', None) if self.gui._running else None
        try:
            import vv_streaming_master as engine
            audio_status = engine.get_input_levels() if self.gui._running else {}
        except Exception: audio_status = {}
        mic_test = getattr(self.gui, '_mic_test_inventory', None)
        test_status = mic_test.snapshot().get('test', {'status': 'idle', 'message': ''}) if mic_test else {'status': 'idle', 'message': ''}
        return {'values': {**saved, **self.gui._collect_settings()}, 'active_values': active,
                'audio_status': audio_status,
                'storage_revision': revision,
                'apply_effects': self.last_apply,
                'devices': devices,
                'devices_status': {'status': 'checking' if getattr(self.gui, '_mic_refreshing', False) else ('ready' if devices else 'empty'),
                                   'message': 'Scanning input devices.' if getattr(self.gui, '_mic_refreshing', False) else ('Input devices available.' if devices else 'No input devices available.'),
                                   'test': test_status}}

    def widgets(self, values):
        gui = self.gui
        if hasattr(gui, 'discord_log_include_transcripts_var'):
            gui.discord_log_include_transcripts_var.set(values['discord_log_include_transcripts'])
        for key, name in {'malayalam_transliteration':'ml_translit_var', 'show_malayalam_raw':'ml_raw_var', 'smart_schedule':'smart_schedule_var'}.items():
            if hasattr(gui, name): getattr(gui, name).set(values[key])
        for key, name in DETECTION_WIDGETS.items():
            getattr(gui, name).set(values[key])
        if hasattr(gui, 'auto_clear_verse_seconds_entry'):
            gui.auto_clear_verse_seconds_entry.delete(0, 'end')
            gui.auto_clear_verse_seconds_entry.insert(0, str(values['auto_clear_verse_seconds']))
        gui.watcher_enabled_var.set(values['watcher_enabled'])
        gui.watcher_provider_var.set(WATCHER_PROVIDERS[values['watcher_provider']])
        for key, name in WATCHER_ENTRIES.items():
            getattr(gui, name).delete(0, 'end')
            getattr(gui, name).insert(0, str(values[key]))
        gui.conf_val_label.configure(text=f"Confidence Threshold: {round(values['confidence'] * 100)}%")
        gui.lang_var.set(values['language'])
        gui.stt_engine_var.set(PROVIDERS[values['stt_engine']])
        gui.stt_engine_menu.configure(values=[PROVIDERS[key] for key in providers_for(LANGUAGES[values['language']])])
        if hasattr(gui, 'gladia_region_var'):
            gui.gladia_region_var.set('US · us1' if values.get('gladia_region') == 'us1' else 'EU · eu1')
            gui.gladia_region_confirmed_var.set(values.get('gladia_region_confirmed') is True)
        gui.dual_stt_var.set(values['dual_stt_enabled'])
        if values['secondary_language']:
            gui.sec_lang_var.set(next(name for name, code in LANGUAGES.items() if code == values['secondary_language']))
        gui.sec_engine_var.set(PROVIDERS[values['secondary_stt_engine']])
        gui.sec_engine_menu.configure(values=[PROVIDERS[key] for key in providers_for(values['secondary_language'] or LANGUAGES.get(gui.sec_lang_var.get(), 'en'))])
        state = 'normal' if values['dual_stt_enabled'] else 'disabled'
        gui.sec_lang_menu.configure(state=state)
        gui.sec_engine_menu.configure(state=state)
        match = (next((label for label, row in getattr(gui, 'mic_device_map', {}).items()
                       if row.get('stable_id') == values.get('mic_device_key')), None)
                 if values.get('mic_device_key') else None)
        if match is None:
            match = next((label for label, index in gui.mic_map.items() if index == values['mic_index']), None)
        if match:
            gui.mic_var.set(match)
        gui.bible_var.set(values['bible_translation'])
        gui.url_entry.delete(0, 'end')
        gui.url_entry.insert(0, values['remote_url'])
        gui.ml_raw_cb.configure(state='normal' if values['language'] == 'Malayalam' else 'disabled')
        gui.ml_translit_cb.configure(state='normal' if values['language'] == 'Malayalam' else 'disabled')
        gui._set_dual_log_view(values['dual_stt_enabled'])
        gui._update_log_headers()

    def apply(self, changes, expected_storage):
        gui = self.gui
        if gui._closing or getattr(gui, '_desktop_stopping', False):
            raise SettingsError('Settings cannot be changed while the engine is stopping.')
        saved, revision = self.storage()
        if revision != expected_storage:
            raise SettingsError('Settings changed elsewhere. Reload the form before saving.')
        if getattr(gui, '_live_settings_pending', False):
            raise SettingsError('A settings change is still reconnecting. Stop remains available; retry after it completes.')
        before = gui._collect_settings()
        before_safe = project(before)
        updated = {**before_safe, **changes}
        variable_names = ['lang_var', 'stt_engine_var', 'dual_stt_var', 'sec_lang_var',
                          'sec_engine_var', 'mic_var', 'bible_var', 'watcher_enabled_var', 'watcher_provider_var', *DETECTION_WIDGETS.values()]
        variable_names.extend(name for name in ('ml_translit_var', 'ml_raw_var', 'smart_schedule_var') if hasattr(gui, name))
        variables = [(getattr(gui, name), getattr(gui, name).get()) for name in variable_names]
        menu_properties = [('stt_engine_menu', ('values',)), ('sec_engine_menu', ('values', 'state')),
                           ('sec_lang_menu', ('state',)), ('ml_raw_cb', ('state',)), ('ml_translit_cb', ('state',))]
        menus = [(getattr(gui, name), {key: getattr(gui, name).cget(key) for key in keys})
                 for name, keys in menu_properties]
        entries = [(getattr(gui, name), getattr(gui, name).get()) for name in WATCHER_ENTRIES.values()]
        if hasattr(gui, 'auto_clear_verse_seconds_entry'):
            entries.append((gui.auto_clear_verse_seconds_entry, gui.auto_clear_verse_seconds_entry.get()))
        old_url = gui.url_entry.get()
        old_confidence_label = gui.conf_val_label.cget('text')
        persisted = False
        runtime_effects = {'immediate': [], 'next_start': sorted(changes)}
        try:
            self.widgets(updated)
            # A dashboard save never commits unrelated legacy GUI drafts or credentials.
            merged = {**self.config.DEFAULTS, **saved, **changes}
            merged['bible_translation'] = merged['bible_translation'].lower()
            if not self.config.save(merged):
                raise SettingsError('Could not save settings.')
            persisted = True
            if gui._running:
                import vv_streaming_master as engine
                active = dict(getattr(gui, '_desktop_active_settings', {}))
                merged_active = {**active, **changes}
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
                    if active.get('dual_stt_enabled') or merged_active.get('dual_stt_enabled'):
                        roles.add('secondary')
                if set(changes) & primary: roles.add('primary')
                if set(changes) & secondary: roles.add('secondary')
                if 'azure_speech_region' in changes or 'ai4bharat_model_path' in changes:
                    if merged_active.get('stt_engine') == 'azure' and 'azure_speech_region' in changes: roles.add('primary')
                    if merged_active.get('stt_engine') == 'ai4bharat' and 'ai4bharat_model_path' in changes: roles.add('primary')
                    if merged_active.get('dual_stt_enabled'):
                        if merged_active.get('secondary_stt_engine') == 'azure' and 'azure_speech_region' in changes: roles.add('secondary')
                        if merged_active.get('secondary_stt_engine') == 'ai4bharat' and 'ai4bharat_model_path' in changes: roles.add('secondary')
                if roles:
                    from desktop_backend import start_problem
                    problem = start_problem(merged_active)
                    if problem: raise SettingsError(problem)
                    future = engine.request_stt_restart(roles, merged_active,
                        secondary_enabled=(merged_active.get('dual_stt_enabled')
                                           if 'dual_stt_enabled' in changes else None),
                        rollback_values=active)
                    gui._live_settings_pending = True
                    gui._live_settings_previous = saved
                    runtime_effects = {'immediate': [], 'next_start': [], 'pending': True,
                                       'status': 'reconnecting', 'streams': sorted(roles)}
                    self.last_apply = runtime_effects
                    future.add_done_callback(lambda task: self._finish_live_reconnect(task, changes))
                else:
                    runtime_effects = apply_live_patch(engine, changes)
        except Exception:
            rollback_ok = True
            if persisted:
                try: rollback_ok = bool(self.config.save(saved))
                except Exception: rollback_ok = False
            try:
                for variable, value in variables:
                    variable.set(value)
                for entry, value in entries:
                    entry.delete(0, 'end'); entry.insert(0, value)
                for menu, properties in menus:
                    menu.configure(**properties)
                gui.url_entry.delete(0, 'end')
                gui.url_entry.insert(0, old_url)
                gui.conf_val_label.configure(text=old_confidence_label)
                gui._set_dual_log_view(before_safe['dual_stt_enabled'])
                gui._update_log_headers()
            except Exception:
                raise SettingsError('Settings save failed. Check the detector window before continuing.') from None
            if not rollback_ok:
                raise SettingsError('Runtime settings failed and saved recovery also failed. Stop listening and inspect the detector log.') from None
            raise SettingsError('Could not apply settings. Previous values were retained.') from None
        gui._s = {**gui._s, **changes}
        self.last_apply = runtime_effects
        if gui._running and not runtime_effects.get('pending'):
            active = dict(getattr(gui, '_desktop_active_settings', {}))
            active.update({key: changes[key] for key in runtime_effects['immediate']})
            gui._desktop_active_settings = active
        if 'bible_translation' in changes:
            gui._s['bible_translation'] = changes['bible_translation'].lower()

    def _finish_live_reconnect(self, future, changes):
        gui = self.gui
        try:
            future.result()
            outcome = 'applied'
            message = ''
        except Exception as exc:
            outcome = 'recovered'
            message = type(exc).__name__
        def finish_on_ui():
            nonlocal outcome, message
            import vv_streaming_master as engine
            previous = getattr(gui, '_live_settings_previous', {})
            if outcome == 'applied':
                try:
                    apply_live_patch(engine, changes)
                    gui._desktop_active_settings = {**getattr(gui, '_desktop_active_settings', {}), **changes}
                    self.last_apply = {'immediate': sorted(changes), 'next_start': [], 'pending': False,
                                       'status': outcome, 'message': ''}
                    gui._append_log('✅ Live speech settings applied to the selected streams.')
                except Exception:
                    outcome = 'recovery_required'
                    message = 'RuntimeApplyError'
            if outcome != 'applied':
                try:
                    restored = bool(self.config.save(previous))
                    self.widgets({**self.config.DEFAULTS, **previous})
                except Exception:
                    restored = False
                self.last_apply = {'immediate': [], 'next_start': [], 'pending': False,
                                   'status': 'recovered' if restored else 'recovery_required',
                                   'message': ('Reconnect failed; previous settings restored.' if restored
                                               else 'Reconnect failed and saved recovery needs operator attention.')}
                gui._s = {**self.config.DEFAULTS, **previous}
                gui._append_log('⚠️ Live speech reconnect failed (' + message + '). ' +
                                ('Previous settings were restored; retry when ready.' if restored else
                                 'Saved recovery failed; stop listening and inspect settings.'))
            gui._live_settings_pending = False
            gui._live_settings_previous = None
        try:
            gui.after(0, finish_on_ui)
        except Exception:
            gui._live_settings_pending = False
