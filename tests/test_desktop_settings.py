import copy
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

import settings as config
from desktop_settings import DesktopSettings, GuiSettings, SettingsError, project, validate_changes, providers_for, PROVIDERS, DETECTION_WIDGETS, WATCHER_DEFAULTS, WATCHER_ENTRIES, WATCHER_PROVIDERS, apply_live_patch
from desktop_control import DesktopControl
from observer_feed import ObserverPublisher


class Widget:
    def __init__(self, value='', **properties):
        self.value, self.properties = value, {'values': [], 'state': 'normal', **properties}
    def get(self): return self.value
    def set(self, value): self.value = value
    def delete(self, *_): self.value = ''
    def insert(self, _, value): self.value = value
    def configure(self, **properties): self.properties.update(properties)
    def cget(self, key): return self.properties[key]


class FakeGUI:
    """The production GuiSettings binding, with inert widgets and no device calls."""
    def __init__(self):
        self._running = self._closing = False
        self._s = dict(config.DEFAULTS)
        self.mic_map = {'[0] Built-in test microphone': 0, '[2] USB test microphone': 2}
        for name, value in [('lang_var', 'English'), ('stt_engine_var', 'Deepgram'),
                            ('dual_stt_var', False), ('sec_lang_var', 'Malayalam'),
                            ('sec_engine_var', 'Sarvam AI'), ('mic_var', '[0] Built-in test microphone'),
                            ('bible_var', 'KJV'), ('url_entry', 'http://127.0.0.1:50010/control.html')]:
            setattr(self, name, Widget(value))
        for name in ('stt_engine_menu', 'sec_engine_menu', 'sec_lang_menu', 'ml_raw_cb', 'ml_translit_cb'):
            setattr(self, name, Widget())
        for key, name in DETECTION_WIDGETS.items(): setattr(self, name, Widget(config.DEFAULTS[key]))
        self.auto_clear_verse_seconds_entry=Widget(str(config.DEFAULTS['auto_clear_verse_seconds']))
        self.watcher_enabled_var=Widget(False); self.watcher_provider_var=Widget('Groq')
        for key,name in WATCHER_ENTRIES.items(): setattr(self,name,Widget(str(WATCHER_DEFAULTS[key])))
        self.conf_val_label = Widget(text='Confidence Threshold: 75%')
        self.discord_log_include_transcripts_var = Widget(False)
        self._set_dual_log_view = Mock()
        self._update_log_headers = Mock()

    def _collect_settings(self):
        provider_code = lambda label: next((code for code, value in PROVIDERS.items() if value == label), 'legacy-invalid')
        return {**self._s, 'auto_clear_verse_seconds':int(self.auto_clear_verse_seconds_entry.get()), 'watcher_enabled':self.watcher_enabled_var.get(), 'watcher_provider':next(k for k,v in WATCHER_PROVIDERS.items() if v==self.watcher_provider_var.get()), **{k:float(getattr(self,n).get()) if k in ('watcher_auto_confidence','watcher_passive_confidence','watcher_batch_interval') else int(getattr(self,n).get()) for k,n in WATCHER_ENTRIES.items()}, **{key: getattr(self, name).get() for key, name in DETECTION_WIDGETS.items()}, 'language': self.lang_var.get(), 'stt_engine': provider_code(self.stt_engine_var.get()),
                'dual_stt_enabled': self.dual_stt_var.get(),
                'secondary_language': {'English': 'en', 'Malayalam': 'ml', 'Hindi': 'hi'}[self.sec_lang_var.get()] if self.dual_stt_var.get() else None,
                'secondary_stt_engine': provider_code(self.sec_engine_var.get()),
                'mic_index': self.mic_map.get(self.mic_var.get(), 0), 'bible_translation': self.bible_var.get().lower(),
                'remote_url': self.url_entry.get(),
                'discord_log_include_transcripts': self.discord_log_include_transcripts_var.get()}


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(dir=getattr(self, 'test_directory', None))
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name) / 'settings.json'
        self.path_patch = patch.object(config, '_settings_path', return_value=self.path)
        self.path_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.gui = FakeGUI()
        self.gui._s['deepgram_api_key'] = 'private-key-never-export'
        self.path.write_text(json.dumps({**self.gui._collect_settings(), 'future_option': {'keep': True}}))
        self.binding = GuiSettings(self.gui, config)
        self.settings = DesktopSettings(self.binding.read, self.binding.apply)

    def test_watcher_can_be_configured_while_off_and_saved_transactionally(self):
        self.settings.save(self.settings.snapshot()['revision'],{'watcher_enabled':False,'watcher_provider':'local',
            'watcher_batch_interval':20.,'watcher_window_lines':12,'watcher_auto_confidence':.9})
        current=self.settings.snapshot()['values']
        self.assertFalse(current['watcher_enabled']);self.assertEqual(current['watcher_provider'],'local')
        self.assertEqual(self.gui.watcher_provider_var.get(),'Local LLM')
        self.assertEqual(self.gui.watcher_interval_entry.get(),'20.0')
        for patch_value in ({'watcher_provider':'unknown'},{'watcher_enabled':'yes'},{'watcher_batch_interval':0},
                            {'watcher_window_lines':1.5},{'watcher_cooldown':float('nan')},
                            {'watcher_auto_confidence':.2,'watcher_passive_confidence':.8}):
            with self.assertRaises(SettingsError):self.settings.save(self.settings.snapshot()['revision'],patch_value)
        before=self.gui.watcher_interval_entry.get()
        with patch.object(config,'save',return_value=False):
            with self.assertRaises(SettingsError):self.settings.save(self.settings.snapshot()['revision'],{'watcher_batch_interval':25.})
        self.assertEqual(self.gui.watcher_interval_entry.get(),before)

    def test_onwards_defaults_modes_provider_limits_custom_host_and_freepi_gate(self):
        values=self.settings.snapshot()['values']
        self.assertEqual(values['onwards_mode'],'auto')
        self.assertEqual(values['onwards_provider'],'inherit')
        self.settings.save(self.settings.snapshot()['revision'],{'onwards_mode':'explicit',
            'onwards_transcript_preference':'english_preferred','onwards_interval':4.,
            'onwards_timeout':90,'onwards_max_advances':25,'onwards_requests_per_minute':8,
            'onwards_max_requests':100})
        saved=json.loads(self.path.read_text())
        self.assertEqual(saved['onwards_mode'],'explicit')
        self.assertEqual(saved['onwards_interval'],4.)
        self.assertNotIn('onwards_deepseek_api_key',self.settings.snapshot()['values'])

    def test_discord_transcript_log_opt_in_defaults_off_and_saves_explicitly(self):
        values = self.settings.snapshot()['values']
        self.assertFalse(values['discord_log_include_transcripts'])
        self.settings.save(self.settings.snapshot()['revision'],
                           {'discord_log_include_transcripts': True})
        self.assertTrue(self.settings.snapshot()['values']['discord_log_include_transcripts'])
        self.assertTrue(self.gui.discord_log_include_transcripts_var.get())
        with self.assertRaises(SettingsError):
            self.settings.save(self.settings.snapshot()['revision'],
                               {'discord_log_include_transcripts': 'yes'})

    def test_live_transcript_consent_revocation_stops_queued_uploads(self):
        live_log = Mock()
        engine = SimpleNamespace(DISCORD_LOG_INCLUDE_TRANSCRIPTS=True, _discord_live_log=live_log)
        applied = apply_live_patch(engine, {'discord_log_include_transcripts': False})
        self.assertFalse(engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS)
        live_log.revoke_transcript_sharing.assert_called_once_with()
        self.assertEqual(applied['immediate'], ['discord_log_include_transcripts'])
        for patch_value in ({'onwards_mode':'always'}, {'onwards_provider':'silent-fallback'},
                            {'onwards_interval':.5}, {'onwards_timeout':9},
                            {'onwards_max_advances':201}, {'onwards_requests_per_minute':0},
                            {'onwards_max_requests':1001},
                            {'onwards_endpoint':'http://untrusted.example/v1'}):
            with self.assertRaises(SettingsError):
                self.settings.save(self.settings.snapshot()['revision'],patch_value)
        with self.assertRaises(SettingsError):
            self.settings.save(self.settings.snapshot()['revision'],{'onwards_provider':'custom'})
        self.settings.save(self.settings.snapshot()['revision'],{'onwards_provider':'custom',
            'onwards_endpoint':'https://ai.example/v1','onwards_model':'approved-model'})
        self.assertEqual(self.settings.snapshot()['values']['onwards_provider'],'custom')
        with self.assertRaises(SettingsError):
            self.settings.save(self.settings.snapshot()['revision'],{'onwards_provider':'freepi'})
        with self.assertRaises(SettingsError):
            self.settings.save(self.settings.snapshot()['revision'],{'onwards_provider':'freepi',
                'onwards_freepi_terms_reviewed':True,'onwards_freepi_external_consent':True,
                'onwards_freepi_use_basis':'written_authorization'})
        self.settings.save(self.settings.snapshot()['revision'],{'onwards_provider':'freepi',
            'onwards_freepi_terms_reviewed':True,'onwards_freepi_external_consent':True,
            'onwards_freepi_use_basis':'written_authorization',
            'onwards_freepi_authorization_ref':'Agreement 2026-01'})
        self.assertEqual(self.settings.snapshot()['values']['onwards_provider'],'freepi')
        self.assertEqual(self.settings.snapshot()['values']['onwards_freepi_authorization_ref'],'Agreement 2026-01')
        self.assertNotIn('onwards_freepi_api_key',str(self.settings.snapshot()))

    def test_auto_clear_defaults_on_and_saves_delay(self):
        values=self.settings.snapshot()['values']
        self.assertTrue(values['auto_clear_verse'])
        self.assertEqual(values['auto_clear_verse_seconds'],60)
        self.settings.save(self.settings.snapshot()['revision'],{'auto_clear_verse':False,'auto_clear_verse_seconds':90})
        self.assertFalse(self.gui.auto_clear_verse_var.get())
        self.assertEqual(self.gui.auto_clear_verse_seconds_entry.get(),'90')
        for value in (4,3601,60.5,'60'):
            with self.assertRaises(SettingsError):
                self.settings.save(self.settings.snapshot()['revision'],{'auto_clear_verse_seconds':value})

    def test_projection_drops_credentials_and_credential_bearing_url(self):
        self.assertNotIn('private-key', str(self.settings.snapshot()))
        self.gui.url_entry.set('http://username:password@localhost/control.html?token=private')
        self.settings.refresh()
        self.assertEqual(self.settings.snapshot()['values']['remote_url'], '')
        self.assertNotIn('password', str(self.settings.snapshot()))

    def test_save_updates_gui_and_disk_preserving_unknown_fields_secrets_and_guards(self):
        revision = self.settings.snapshot()['revision']
        self.settings.save(revision, {'mic_index': 2, 'language': 'Malayalam', 'stt_engine': 'sarvam',
                                     'dual_stt_enabled': True, 'secondary_language': 'en', 'secondary_stt_engine': 'deepgram',
                                     'remote_url': 'https://test-host.local/control.html', 'bible_translation': 'WEB'})
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['future_option'], {'keep': True})
        self.assertEqual(saved['deepgram_api_key'], 'private-key-never-export')
        for field in ('confidence', 'manual_confirm', 'verify', 'cooldown', 'dedup_window'):
            self.assertEqual(saved[field], config.DEFAULTS[field])
        self.assertEqual(saved['bible_translation'], 'web')
        self.assertEqual(self.gui.mic_var.get(), '[2] USB test microphone')
        self.assertEqual(self.gui.stt_engine_var.get(), 'Sarvam AI')
        self.assertNotEqual(self.settings.snapshot()['revision'], revision)

    def test_save_preserves_external_credentials_and_unrelated_gui_drafts(self):
        saved = json.loads(self.path.read_text())
        saved['future_option'] = {'external': 'latest'}
        saved['deepgram_api_key'] = 'external-key'
        self.path.write_text(json.dumps(saved))
        self.gui._s['deepgram_api_key'] = 'unsaved-gui-key'
        self.gui.conf_var.set(.99)
        self.settings.refresh()
        self.settings.save(self.settings.snapshot()['revision'], {'mic_index': 2})
        persisted = json.loads(self.path.read_text())
        self.assertEqual(persisted['deepgram_api_key'], 'external-key')
        self.assertEqual(persisted['future_option'], {'external': 'latest'})
        self.assertEqual(persisted['confidence'], config.DEFAULTS['confidence'])
        self.assertEqual(self.gui._s['deepgram_api_key'], 'unsaved-gui-key')
        self.assertEqual(self.gui.conf_var.get(), .99)
        self.assertEqual(self.gui.sec_lang_var.get(), 'Malayalam')
        self.assertEqual(self.gui.sec_engine_var.get(), 'Sarvam AI')

    def test_external_disk_and_unsaved_gui_edits_invalidate_revision(self):
        for edit in ('disk', 'gui'):
            with self.subTest(edit=edit):
                self.settings.refresh()
                old = self.settings.snapshot()['revision']
                if edit == 'disk': self.path.write_text(self.path.read_text() + ' ')
                else: self.gui.bible_var.set('WEB')
                with self.assertRaisesRegex(SettingsError, 'changed elsewhere'):
                    self.settings.save(old, {'mic_index': 2})

    def test_rejects_arbitrary_or_invalid_fields_and_provider_language_pairs(self):
        for changes in ({'deepgram_api_key': 'oops'}, {'manual_confirm': 'false'}, {'confidence': True},
                        {'confidence': .49}, {'confidence': float('nan')}, {'confidence': 1.01}, {'mic_index': True},
                        {'mic_index': 99}, {'language': 'Malayalam', 'stt_engine': 'deepgram'},
                        {'dual_stt_enabled': True, 'secondary_language': 'ml', 'secondary_stt_engine': 'assemblyai_pro'},
                        {'remote_url': 'file:///tmp/test'}, {'remote_url': 'http://host/?key=secret'},
                        {'bible_translation': 'unknown'}, {'language': []}):
            with self.subTest(changes=changes):
                with self.assertRaises(SettingsError):
                    self.settings.save(self.settings.snapshot()['revision'], changes)

    def test_per_stream_deepgram_model_is_validated_and_resets_with_provider(self):
        values = self.settings.snapshot()['values']
        selected = validate_changes({'stt_model': 'nova-2', 'dual_stt_enabled':True,
                                    'secondary_language':'en','secondary_stt_engine':'deepgram',
                                    'secondary_stt_model': 'nova-3'}, values,
                                    [{'id': 0, 'stable_id': 'a' * 32}])
        self.assertEqual(selected['stt_model'], 'nova-2')
        self.assertEqual(selected['secondary_stt_model'], 'nova-3')
        changed = validate_changes({'stt_engine': 'sarvam', 'language': 'Malayalam'}, values,
                                   [{'id': 0, 'stable_id': 'a' * 32}])
        self.assertEqual(changed['stt_model'], 'auto')
        multilingual = validate_changes({'language': 'Multi-Language', 'stt_model': 'nova-2'}, values,
                                        [{'id': 0, 'stable_id': 'a' * 32}])
        self.assertEqual(multilingual['stt_model'], 'nova-3')
        with self.assertRaises(SettingsError):
            validate_changes({'stt_model': 'unreviewed-model'}, values, [{'id': 0, 'stable_id': 'a' * 32}])
        import vv_streaming_master as engine
        with patch.object(engine, 'DeepgramProvider', side_effect=lambda config: config):
            staged = engine.build_stt_provider_for_settings({**values, 'language':'English',
                'stt_engine':'deepgram','stt_model':'nova-2','dual_stt_enabled':True,
                'secondary_language':'en','secondary_stt_engine':'deepgram','secondary_stt_model':'nova-3'}, False)
            secondary = engine.build_stt_provider_for_settings({**values, 'language':'English',
                'stt_engine':'deepgram','stt_model':'nova-2','dual_stt_enabled':True,
                'secondary_language':'en','secondary_stt_engine':'deepgram','secondary_stt_model':'nova-3'}, True)
        self.assertEqual(staged['model'], 'nova-2')
        self.assertEqual(secondary['model'], 'nova-3')

    def test_detection_save_persists_all_switches_and_rolls_back_on_failure(self):
        changes = dict(confidence=.9, manual_confirm=False, verify=False, verse_interrupt=True,
                       spoken_numeral_mode=True, smart_amen=False)
        before = self.gui._collect_settings()
        with patch.object(config, 'save', return_value=False):
            with self.assertRaises(SettingsError): self.settings.save(self.settings.snapshot()['revision'], changes)
        self.assertEqual(self.gui._collect_settings(), before)
        self.assertEqual(self.gui.conf_val_label.cget('text'), 'Confidence Threshold: 75%')
        self.settings.save(self.settings.snapshot()['revision'], changes)
        for key, value in changes.items():
            self.assertEqual(self.settings.snapshot()['values'][key], value)
            self.assertEqual(json.loads(self.path.read_text())[key], value)
        self.assertEqual(self.gui.conf_val_label.cget('text'), 'Confidence Threshold: 90%')

    def test_unavailable_microphone_may_be_preserved_but_not_newly_selected(self):
        values = self.settings.snapshot()['values']
        values['mic_index'] = 77
        self.assertEqual(validate_changes({'bible_translation': 'WEB'}, values, [])['bible_translation'], 'WEB')
        with self.assertRaises(SettingsError): validate_changes({'mic_index': 88}, values, [])

    def test_follow_default_is_explicit_and_tracks_only_the_current_default_row(self):
        values = self.settings.snapshot()['values']
        rows = [{'id': 4, 'stable_id': 'a' * 32, 'label': 'Input A', 'is_default': False},
                {'id': 7, 'stable_id': 'b' * 32, 'label': 'Input B', 'is_default': True}]
        result = validate_changes({'mic_device_key': 'system-default'}, values, rows)
        self.assertEqual(result, {'mic_device_key': 'system-default', 'mic_index': 7})
        with self.assertRaisesRegex(SettingsError, 'No system-default'):
            validate_changes({'mic_device_key': 'system-default'}, values, rows[:1])

    def test_failed_save_restores_widgets_and_keeps_original_file(self):
        old_file, old_widgets = self.path.read_bytes(), self.gui._collect_settings()
        with patch.object(config, 'save', return_value=False):
            with self.assertRaisesRegex(SettingsError, 'Previous values were retained'):
                self.settings.save(self.settings.snapshot()['revision'], {'language': 'Malayalam', 'stt_engine': 'sarvam', 'mic_index': 2})
        self.assertEqual(self.path.read_bytes(), old_file)
        self.assertEqual(self.gui._collect_settings(), old_widgets)
        self.assertEqual(self.gui.sec_lang_var.get(), 'Malayalam')

    def test_rollback_preserves_invalid_legacy_widget_labels(self):
        self.gui.stt_engine_var.set('Legacy provider')
        self.settings.refresh()
        with patch.object(config, 'save', return_value=False):
            with self.assertRaises(SettingsError):
                self.settings.save(self.settings.snapshot()['revision'], {'stt_engine': 'deepgram'})
        self.assertEqual(self.gui.stt_engine_var.get(), 'Legacy provider')

    def test_atomic_writer_failure_does_not_truncate_original_settings(self):
        original = self.path.read_bytes()
        with patch.object(config.os, 'replace', side_effect=OSError('isolated write failure')), patch('builtins.print'):
            self.assertFalse(config.save({'future_option': 'replacement'}))
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob('.settings-*')), [])

    def test_corrupt_file_is_unavailable_instead_of_overwritten_with_defaults(self):
        self.path.write_text('{broken')
        self.settings.refresh()
        self.assertIsNone(self.settings.snapshot())
        with self.assertRaises(SettingsError): self.settings.save(uuid.uuid4().hex, {'mic_index': 2})
        self.assertEqual(self.path.read_text(), '{broken')

    def test_binding_allows_running_scalar_save_and_checks_last_disk_revision(self):
        storage_revision = self.binding.read()['storage_revision']
        self.gui._running = True
        from concurrent.futures import Future
        future = Future()
        self.gui._desktop_active_settings = {**config.DEFAULTS, 'deepgram_api_key': 'fake'}
        with patch('vv_streaming_master.request_stt_restart', return_value=future) as restart:
            self.binding.apply({'mic_index': 2}, storage_revision)
        restart.assert_called_once()
        self.assertTrue(self.binding.read()['apply_effects']['pending'])
        self.gui._running = False
        self.path.write_text(self.path.read_text() + ' ')
        with self.assertRaisesRegex(SettingsError, 'changed elsewhere'): self.binding.apply({'mic_index': 2}, storage_revision)

    def test_settings_reads_stay_on_gui_thread_and_broker_rechecks_state(self):
        publisher = ObserverPublisher(True, self.temporary.name)
        publisher.begin({'streams': {}})
        self.addCleanup(publisher.close)
        main_thread = threading.get_ident()
        def read():
            self.assertEqual(threading.get_ident(), main_thread)
            return self.binding.read()
        settings = DesktopSettings(read, self.binding.apply)
        state = ['stopped']
        broker = DesktopControl(publisher, lambda: state[0], Mock(), Mock(), enabled=True, settings=settings, clock=lambda: 1000)
        self.addCleanup(broker.close)
        request = dict(id=uuid.uuid4().hex, action='save_settings', control_id=broker.control_id,
                       session_id=publisher.snapshot()['session_id'], created_at=1000,
                       settings_revision=settings.snapshot()['revision'], changes={'mic_index': 2})
        state[0] = 'running'
        broker.execute(request)
        self.assertEqual(publisher.snapshot()['control']['results'][-1]['outcome'], 'saved', publisher.snapshot()['control']['results'][-1])
        self.assertEqual(self.gui.mic_var.get(), '[2] USB test microphone')
        # Confirmation-worker refresh only reads cached non-secret settings.
        worker = threading.Thread(target=broker.refresh)
        worker.start(); worker.join(1)
        state[0] = 'stopped'
        request['id'] = uuid.uuid4().hex
        request['settings_revision'] = settings.snapshot()['revision']
        broker.execute(request)
        self.assertEqual(publisher.snapshot()['control']['results'][-1]['outcome'], 'saved')
        self.assertEqual(self.gui.mic_var.get(), '[2] USB test microphone')

    def test_catalog_supported_combinations(self):
        self.assertNotIn('deepgram', providers_for('ml'))
        self.assertIn('gcp', providers_for('ml'))
        self.assertNotIn('assemblyai_pro', providers_for('hi'))
        self.assertIn('assemblyai_multilingual', providers_for('multi'))


if __name__ == '__main__': unittest.main()
