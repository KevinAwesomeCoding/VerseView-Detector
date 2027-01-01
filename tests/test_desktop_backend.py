import copy
import inspect
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import settings
from desktop_backend import ProfileStore, BackendHost, BackendError, EngineRuntime, ProfileLock, DeviceInventory, configuration, start_problem
from observer_feed import ObserverPublisher


class BackendTests(unittest.TestCase):
    def test_manual_retry_restarts_only_selected_active_stream_without_saving_settings(self):
        from concurrent.futures import Future
        runtime = EngineRuntime.__new__(EngineRuntime)
        runtime.settings_lock = threading.RLock()
        runtime.state = Mock(return_value='running')
        runtime._reconnect_pending = False
        runtime._active_settings = {'dual_stt_enabled': True, 'secondary_language': 'ml', 'stt_engine': 'deepgram'}
        runtime.loop = SimpleNamespace(is_running=lambda: True)
        future = Future()
        runtime.engine = SimpleNamespace(request_stt_restart=Mock(return_value=future))
        result = runtime.retry_stream('secondary')
        self.assertTrue(result['pending'])
        runtime.engine.request_stt_restart.assert_called_once_with(
            {'secondary'}, runtime._active_settings, rollback_values=runtime._active_settings)
        future.set_result({'restarted': ['secondary']})
        self.assertFalse(runtime._reconnect_pending)
        with self.assertRaises(BackendError): runtime.retry_stream('invalid')

    def test_pinned_microphone_waits_for_same_identity_then_reconnects_at_new_index(self):
        host = BackendHost.__new__(BackendHost)
        host._unavailable_pinned_device = None
        host.notice = ''
        runtime = Mock()
        runtime.active_settings.return_value = {'mic_device_key': 'a' * 32, 'mic_index': 4}
        host.runtime = runtime
        inventory = Mock()
        host.inventory = inventory
        inventory.snapshot.return_value = {'devices': []}
        host._device_inventory_changed([])
        self.assertIn('same device', host.notice)
        runtime.apply_live_settings.assert_not_called()
        inventory.snapshot.return_value = {'devices': [{'id': 9, 'stable_id': 'a' * 32, 'is_default': False}]}
        host._device_inventory_changed([])
        runtime.apply_live_settings.assert_called_once_with({'mic_index': 9, 'mic_device_key': 'a' * 32})

    def test_device_inventory_refresh_is_nonblocking_coalesced_and_keeps_last_list_on_error(self):
        entered, release = threading.Event(), threading.Event()
        rows = [{'id': 3, 'stable_id': 'a' * 32, 'label': 'USB microphone · Core Audio', 'is_default': False}]
        def scan():
            entered.set()
            release.wait(2)
            return rows
        inventory = DeviceInventory(scan, initial=[])
        self.assertTrue(inventory.refresh())
        self.assertTrue(entered.wait(1))
        self.assertFalse(inventory.refresh())
        self.assertEqual(inventory.snapshot()['status'], 'checking')
        release.set()
        deadline = time.monotonic() + 2
        while inventory.busy and time.monotonic() < deadline: time.sleep(.005)
        self.assertEqual(inventory.snapshot()['devices'], rows)
        previous_revision = inventory.snapshot()['revision']
        inventory.enumerate_devices = Mock(side_effect=PermissionError('driver details are private'))
        self.assertTrue(inventory.refresh())
        deadline = time.monotonic() + 2
        while inventory.busy and time.monotonic() < deadline: time.sleep(.005)
        snapshot = inventory.snapshot()
        self.assertEqual(snapshot['status'], 'failed')
        self.assertEqual(snapshot['devices'], rows)
        self.assertEqual(snapshot['revision'], previous_revision)
        self.assertNotIn('driver details', snapshot['message'])

    def test_device_enumerator_disambiguates_identical_names_and_releases_audio_handle(self):
        from desktop_backend import enumerate_input_devices
        class Audio:
            terminated = False
            def get_device_count(self): return 3
            def get_default_input_device_info(self): return {'index': 1}
            def get_device_info_by_index(self, index):
                if index == 2: return {'maxInputChannels': 0, 'name': 'Output only'}
                return {'maxInputChannels': 1, 'hostApi': 0, 'defaultSampleRate': 48000, 'name': 'USB Mic'}
            def get_host_api_info_by_index(self, index): return {'name': 'Host API'}
            def terminate(self): self.terminated = True
        audio = Audio()
        with patch.dict('sys.modules', {'pyaudio': SimpleNamespace(PyAudio=lambda: audio)}):
            rows = enumerate_input_devices()
        self.assertEqual([row['id'] for row in rows], [0, 1])
        self.assertNotEqual(rows[0]['stable_id'], rows[1]['stable_id'])
        self.assertIn('device 1 of 2', rows[0]['label'])
        self.assertIn('device 2 of 2', rows[1]['label'])
        self.assertTrue(rows[1]['is_default'])
        self.assertTrue(audio.terminated)

    def test_device_hotplug_does_not_invalidate_settings_revision_or_drafts(self):
        from desktop_settings import DesktopSettings
        current = [{'id': 0, 'stable_id': 'a' * 32, 'label': 'First input'}]
        store = ProfileStore(settings, lambda: 'stopped', lambda: list(current))
        form = DesktopSettings(store.read, store.apply)
        first = form.snapshot()
        current[:] = [{'id': 1, 'stable_id': 'b' * 32, 'label': 'First input'}]
        form.refresh()
        second = form.snapshot()
        self.assertEqual(second['revision'], first['revision'])
        self.assertNotEqual(second['devices_revision'], first['devices_revision'])
        self.assertEqual(second['devices'][0]['id'], 1)

    def test_follow_default_resolves_only_an_explicit_default_and_reports_missing(self):
        values = {**settings.DEFAULTS, 'mic_device_key': 'system-default', 'mic_index': 0}
        self.path.write_text(json.dumps(values))
        current = [{'id': 3, 'stable_id': 'a' * 32, 'label': 'Default input', 'is_default': True}]
        store = ProfileStore(settings, lambda: 'stopped', lambda: list(current))
        self.assertEqual(store.load()[0]['mic_index'], 3)
        current.clear()
        self.assertEqual(store.load()[0]['mic_index'], -1)

    def test_follow_default_hotplug_changes_device_revision_without_settings_conflict(self):
        from desktop_settings import DesktopSettings
        self.path.write_text(json.dumps({**settings.DEFAULTS, 'mic_device_key': 'system-default'}))
        current = [{'id': 1, 'stable_id': 'a' * 32, 'label': 'First input', 'is_default': True}]
        store = ProfileStore(settings, lambda: 'stopped', lambda: list(current))
        form = DesktopSettings(store.read, store.apply)
        before = form.snapshot()
        current[:] = [{'id': 2, 'stable_id': 'b' * 32, 'label': 'Second input', 'is_default': True}]
        form.refresh()
        after = form.snapshot()
        self.assertEqual(after['revision'], before['revision'])
        self.assertNotEqual(after['devices_revision'], before['devices_revision'])
        self.assertEqual(after['values']['mic_index'], 2)

    def test_stopped_microphone_test_discards_audio_and_always_tears_down(self):
        from desktop_backend import DeviceInventory
        stream = SimpleNamespace(read=Mock(return_value=b'\x00\x00' * 1024))
        audio = object()
        inventory = DeviceInventory(lambda: [], initial=[{'id': 2, 'stable_id': 'a' * 32, 'label': 'Test input'}])
        with patch('stt_providers.utils.open_microphone', return_value=(audio, stream)) as opened, \
             patch('stt_providers.utils.teardown_microphone') as close:
            self.assertTrue(inventory.test_microphone(2, 'a' * 32))
            deadline = time.monotonic() + 2
            while inventory.test_busy and time.monotonic() < deadline: time.sleep(.005)
        opened.assert_called_once_with(2, 16000, 4096)
        close.assert_called_once_with(audio, stream, 4096, 16000)
        self.assertEqual(inventory.snapshot()['test']['status'], 'quiet')

    def test_stopped_microphone_test_distinguishes_no_frames_and_releases_capture(self):
        from desktop_backend import DeviceInventory
        stream = SimpleNamespace(read=Mock(return_value=b''))
        audio = object()
        inventory = DeviceInventory(lambda: [], initial=[{'id': 2, 'stable_id': 'a' * 32, 'label': 'Test input'}])
        with patch('stt_providers.utils.open_microphone', return_value=(audio, stream)), \
             patch('stt_providers.utils.teardown_microphone') as close:
            inventory.test_microphone(2, 'a' * 32)
            deadline = time.monotonic() + 2
            while inventory.test_busy and time.monotonic() < deadline: time.sleep(.005)
        self.assertEqual(inventory.snapshot()['test']['status'], 'failed')
        self.assertIn('No audio frames', inventory.snapshot()['test']['message'])
        close.assert_called_once()

    def test_cancelled_microphone_test_releases_before_caller_continues(self):
        from desktop_backend import DeviceInventory
        stream = SimpleNamespace(read=Mock(side_effect=lambda *_args, **_kwargs: (time.sleep(.05), b'\x01\x00' * 1024)[1]))
        inventory = DeviceInventory(lambda: [], initial=[{'id': 2, 'stable_id': 'a' * 32, 'label': 'Test input'}])
        with patch('stt_providers.utils.open_microphone', return_value=(object(), stream)), \
             patch('stt_providers.utils.teardown_microphone') as close:
            inventory.test_microphone(2, 'a' * 32)
            self.assertTrue(inventory.cancel_microphone_test())
        close.assert_called_once()
        self.assertEqual(inventory.snapshot()['test']['status'], 'cancelled')

    def test_follow_default_hotplug_switches_only_when_the_default_identity_changes(self):
        from desktop_backend import BackendHost
        runtime = SimpleNamespace(active_settings=lambda: {'mic_device_key': 'system-default', 'mic_index': 1},
                                  apply_live_settings=Mock())
        host = SimpleNamespace(runtime=runtime, inventory=SimpleNamespace(snapshot=lambda: {'devices': [
            {'id': 1, 'stable_id': 'a' * 32, 'is_default': False},
            {'id': 2, 'stable_id': 'b' * 32, 'is_default': True}]}), notice='')
        BackendHost._device_inventory_changed(host, True)
        runtime.apply_live_settings.assert_called_once_with({'mic_index': 2, 'mic_device_key': 'system-default'})
        self.assertIn('reconnecting', host.notice)

    def test_close_signals_engine_stop_even_when_owned_bot_is_still_draining(self):
        publisher=ObserverPublisher(True,self.temporary.name)
        runtime=SimpleNamespace(verification=True,state=lambda:'running',stop=Mock(),panic=Mock(),thread=None,
                                error='',stop_requested=threading.Event(),profile=Path(self.temporary.name),engine=SimpleNamespace())
        host=BackendHost(settings,publisher,runtime,[])
        try:
            with patch.object(host.bot,'close',return_value=False):
                self.assertFalse(host.close());runtime.stop.assert_called_once();self.assertTrue(host.control.closed)
        finally:host.close()

    def test_stop_tolerates_loop_finishing_between_status_check_and_signal(self):
        from desktop_backend import EngineRuntime
        runtime=EngineRuntime(ObserverPublisher(True,self.temporary.name),Path(self.temporary.name),True)
        runtime.loop=Mock();runtime.loop.is_running.return_value=True
        runtime.loop.call_soon_threadsafe.side_effect=RuntimeError('Loop already closed')
        runtime.stop();self.assertTrue(runtime.stop_requested.is_set());runtime.publisher.close()

    def test_headless_session_save_delegates_to_snapshot_notes_lifecycle(self):
        from desktop_backend import EngineRuntime
        notes=SimpleNamespace(on_stop=Mock())
        runtime=SimpleNamespace(notes=notes)
        EngineRuntime._save_session(runtime,{'auto_save_notes':False})
        notes.on_stop.assert_called_once_with(False)
        EngineRuntime._save_session(runtime,{'auto_save_notes':True})
        self.assertEqual(notes.on_stop.call_args.args,(True,))

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.path = Path(self.temporary.name)/'settings.json'
        self.path.write_text(json.dumps({**settings.DEFAULTS, 'deepgram_api_key': 'private', 'future': 42}))
        self.patcher = patch.object(settings, '_settings_path', return_value=self.path)
        self.patcher.start(); self.addCleanup(self.patcher.stop)
        directory_patch = patch.object(settings, '_app_data_dir', return_value=Path(self.temporary.name))
        # The profile-directory test explicitly exercises the real helper below.
        self.real_app_data_dir = settings._app_data_dir
        directory_patch.start(); self.addCleanup(directory_patch.stop)
        self.state = 'stopped'
        self.store = ProfileStore(settings, lambda: self.state, lambda: [{'id': 0, 'label': 'Synthetic input'}])

    def test_profile_lease_prevents_duplicate_host_and_releases_on_close(self):
        first = ProfileLock(self.temporary.name)
        try:
            with self.assertRaisesRegex(BackendError, 'already in use'): ProfileLock(self.temporary.name)
        finally: first.close()
        second = ProfileLock(self.temporary.name)
        second.close()

    def test_private_store_preserves_unknown_values_and_does_not_export_keys(self):
        from desktop_settings import DesktopSettings
        adapter = DesktopSettings(self.store.read, self.store.apply)
        self.assertNotIn('private', str(adapter.snapshot()))
        adapter.save(adapter.snapshot()['revision'], {'bible_translation': 'WEB'})
        saved = json.loads(self.path.read_text())
        self.assertEqual(saved['future'], 42)
        self.assertEqual(saved['deepgram_api_key'], 'private')

    def test_store_rechecks_running_state_conflicts_and_corruption(self):
        _, revision = self.store.load()
        self.state = 'running'
        with self.assertRaises(ValueError): self.store.apply({'mic_index': 0}, revision)
        self.state = 'stopped'; self.path.write_text(self.path.read_text()+' ')
        with self.assertRaises(ValueError): self.store.apply({'mic_index': 0}, revision)
        self.path.write_text('{broken')
        with self.assertRaises(ValueError): self.store.load()
        self.assertEqual(self.path.read_text(), '{broken')

    def test_running_save_applies_prospective_settings_and_restores_disk_on_runtime_failure(self):
        self.state = 'running'
        runtime = SimpleNamespace(active_settings=lambda: {**settings.DEFAULTS},
                                  apply_live_settings=Mock(return_value={'immediate': ['confidence'], 'next_start': ['language']}))
        store = ProfileStore(settings, lambda: self.state, self.store.devices, runtime=runtime)
        _, revision = store.load()
        store.apply({'confidence': .9, 'language': 'Malayalam'}, revision)
        self.assertEqual(json.loads(self.path.read_text())['confidence'], .9)
        runtime.apply_live_settings.assert_called_once_with({'confidence': .9, 'language': 'Malayalam'})
        previous = self.path.read_bytes()
        _, revision = store.load()
        runtime.apply_live_settings.side_effect = RuntimeError('private provider exception')
        with self.assertRaisesRegex(ValueError, 'previous saved settings were restored'):
            store.apply({'confidence': .8}, revision)
        self.assertEqual(self.path.read_bytes(), previous)

    def test_running_reconnect_is_pending_blocks_second_save_and_rolls_back_on_failure(self):
        from concurrent.futures import Future
        self.state = 'running'
        future = Future()
        runtime = SimpleNamespace(active_settings=lambda: {**settings.DEFAULTS, 'deepgram_api_key': 'private'},
                                  apply_live_settings=Mock(return_value={'pending': True, 'status': 'reconnecting',
                                                                         'streams': ['primary']}))
        store = ProfileStore(settings, lambda: self.state, self.store.devices, runtime=runtime)
        _, revision = store.load()
        store.apply({'language': 'Malayalam', 'stt_engine': 'sarvam'}, revision)
        self.assertTrue(store.read()['apply_effects']['pending'])
        _, next_revision = store.load()
        with self.assertRaisesRegex(ValueError, 'still reconnecting'):
            store.apply({'confidence': .9}, next_revision)
        saved_revision = store.pending_transaction['saved_revision']
        store.complete_runtime_apply(False, 'RuntimeError')
        self.assertEqual(json.loads(self.path.read_text())['language'], settings.DEFAULTS['language'])
        self.assertEqual(store.read()['apply_effects']['status'], 'recovered')
        self.assertIsNone(store.pending_transaction)

    def test_running_reconnect_success_reports_active_and_saved_completion(self):
        self.state = 'running'
        runtime = SimpleNamespace(active_settings=lambda: {**settings.DEFAULTS},
                                  apply_live_settings=Mock(return_value={'pending': True, 'status': 'reconnecting',
                                                                         'streams': ['primary', 'secondary']}))
        store = ProfileStore(settings, lambda: self.state, self.store.devices, runtime=runtime)
        _, revision = store.load()
        store.apply({'dual_stt_enabled': True, 'secondary_language': 'en'}, revision)
        store.complete_runtime_apply(True)
        self.assertEqual(store.read()['apply_effects']['status'], 'applied')
        self.assertEqual(store.read()['apply_effects']['streams'], ['primary', 'secondary'])
        self.assertFalse(store.read()['apply_effects'].get('pending', False))

    def test_engine_reconnect_callback_completes_the_attached_profile_store(self):
        from concurrent.futures import Future
        from desktop_backend import EngineRuntime
        self.state = 'running'
        runtime = SimpleNamespace(active_settings=lambda: {**settings.DEFAULTS},
                                  apply_live_settings=Mock(return_value={'pending': True, 'status': 'reconnecting',
                                                                         'streams': ['secondary']}))
        store = ProfileStore(settings, lambda: self.state, self.store.devices, runtime=runtime)
        _, revision = store.load()
        store.apply({'dual_stt_enabled': True, 'secondary_language': 'en'}, revision)
        engine_runtime = EngineRuntime.__new__(EngineRuntime)
        engine_runtime.profile_store = store
        engine_runtime.settings_lock = threading.RLock()
        engine_runtime._active_settings = {**settings.DEFAULTS}
        engine_runtime._reconnect_pending = True
        future = Future(); future.set_result({'restarted': ['secondary']})
        engine_runtime._finish_stream_reconnect(future, {'dual_stt_enabled': True, 'secondary_language': 'en'})
        self.assertEqual(store.read()['apply_effects']['status'], 'applied')
        self.assertFalse(store.read()['apply_effects']['pending'])
        self.assertFalse(engine_runtime._reconnect_pending)

    def test_runtime_routes_shared_mic_to_both_streams_and_primary_language_only_to_primary(self):
        from desktop_backend import EngineRuntime
        from concurrent.futures import Future
        active = {**settings.DEFAULTS, 'deepgram_api_key': 'private', 'dual_stt_enabled': True,
                  'secondary_language': 'ml', 'secondary_stt_engine': 'sarvam', 'sarvam_api_key': 'private'}
        request = Mock(return_value=Future())
        runtime = EngineRuntime.__new__(EngineRuntime)
        runtime.engine = SimpleNamespace(request_stt_restart=request)
        runtime.settings_lock = threading.RLock()
        runtime._active_settings = dict(active)
        runtime.state = Mock(return_value='running')
        runtime.loop = SimpleNamespace(is_running=lambda: True)
        with patch('desktop_backend.start_problem', return_value=''):
            effect = runtime.apply_live_settings({'mic_index': 4, 'mic_device_key': 'a' * 32})
        self.assertTrue(effect['pending'])
        self.assertEqual(request.call_args.args[0], {'primary', 'secondary'})
        self.assertEqual(request.call_args.kwargs['rollback_values'], active)
        runtime._reconnect_pending = False
        request.reset_mock()
        request.return_value = Future()
        with patch('desktop_backend.start_problem', return_value=''):
            runtime.apply_live_settings({'language': 'Hindi'})
        self.assertEqual(request.call_args.args[0], {'primary'})

    def test_local_model_path_changes_reconnect_only_streams_using_that_provider(self):
        from desktop_backend import EngineRuntime
        from concurrent.futures import Future
        active={**settings.DEFAULTS,'deepgram_api_key':'private','dual_stt_enabled':True,
                'secondary_language':'ml','secondary_stt_engine':'ai4bharat','ai4bharat_model_path':'C:/old/model.nemo'}
        request=Mock(return_value=Future());runtime=EngineRuntime.__new__(EngineRuntime);runtime.engine=SimpleNamespace(request_stt_restart=request)
        runtime.settings_lock=threading.RLock();runtime._active_settings=active;runtime.state=Mock(return_value='running');runtime.loop=SimpleNamespace(is_running=lambda:True);runtime._reconnect_pending=False
        with patch('desktop_backend.start_problem',return_value=''):
            effect=runtime.apply_live_settings({'ai4bharat_model_path':'C:/new/model.nemo'})
        self.assertTrue(effect['pending']);self.assertEqual(request.call_args.args[0],{'secondary'})

    def test_configuration_preserves_engine_guards_and_credentials(self):
        def configure(language='en', mic_index=0, confidence=.75, manual_confirm=True, verify=True,
                      cooldown=3, dedup_window=60, verse_interrupt=False, deepgram_api_key='',
                      local_llm_endpoint='', gcp_credentials_path='', bible_translation='KJV',
                      confirm_request_callback=None, gui_app=None, bot_bridge_enabled=True): pass
        engine = SimpleNamespace(configure=configure)
        values = {**settings.DEFAULTS, 'language': 'Malayalam', 'cooldown': 7, 'verify': False, 'deepgram_api_key': 'private'}
        callback = Mock()
        mapped = configuration(values, settings, engine, callback)
        self.assertEqual(mapped['cooldown'], 7)
        self.assertFalse(mapped['verify'])
        self.assertTrue(mapped['manual_confirm'])
        self.assertEqual(mapped['deepgram_api_key'], 'private')
        self.assertIs(mapped['confirm_request_callback'], callback)
        self.assertEqual(mapped['language'], 'ml')
        self.assertIsNone(mapped['gui_app'])
        self.assertFalse(mapped['bot_bridge_enabled'])
        values['language'] = 'Hindi Nova-3'
        self.assertEqual(configuration(values, settings, engine, callback)['language'], 'hi')

    def test_unsupported_features_and_missing_keys_are_explicit(self):
        self.assertIn('credentials are missing', start_problem(settings.DEFAULTS))
        values = {**settings.DEFAULTS, 'deepgram_api_key': 'present'}
        self.assertEqual(start_problem(values), '')
        self.assertEqual(start_problem({**values,'discord_bot_token':'private'}), '')
        self.assertEqual(start_problem({**values,'settings_sync_url':'https://sync.invalid/file'}), '')
        self.assertEqual(start_problem({**values, 'local_llm_warm_at_start': True}), '')
        self.assertEqual(start_problem({**values, 'watcher_enabled': True}), '')
        self.assertEqual(start_problem({**values, 'live_points_llm_enabled': True}), '')

    def test_schedule_resolves_at_explicit_start_without_saving_or_changing_guards(self):
        values, _ = self.store.load()
        values.update(smart_schedule=True, language='English', stt_engine='sarvam',
                      sarvam_api_key='private', secondary_stt_engine='assemblyai',
                      assemblyai_api_key='private', dedup_window=91)
        self.path.write_text(json.dumps(values))
        original = self.path.read_bytes()
        publisher = ObserverPublisher(True, self.temporary.name)
        runtime = SimpleNamespace(verification=True, state=Mock(return_value='stopped'), start=Mock(return_value=True),
                                  stop=Mock(), panic=Mock(), thread=None, error='', stop_requested=threading.Event(),profile=Path(self.temporary.name),engine=SimpleNamespace())
        host = BackendHost(settings, publisher, runtime, [{'id': 0, 'label': 'Synthetic input'}])
        self.addCleanup(host.close)
        runtime.start.assert_not_called()
        import datetime
        from service_schedule import effective_start_settings
        saturday = datetime.datetime(2026, 10, 17, 12)
        with patch('desktop_backend.effective_start_settings', side_effect=lambda raw, _: effective_start_settings(raw, saturday)):
            self.assertTrue(host.start())
        effective = runtime.start.call_args.args[0]
        self.assertEqual((effective['language'], effective['secondary_language']), ('Malayalam', 'en'))
        self.assertTrue(effective['dual_stt_enabled'])
        self.assertEqual(effective['dedup_window'], 91)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertIn('Smart Schedule selected Malayalam', host.notice)

    def test_schedule_incompatible_primary_provider_stays_stopped(self):
        values, _ = self.store.load()
        values.update(smart_schedule=True, language='English', stt_engine='deepgram')
        self.path.write_text(json.dumps(values))
        publisher = ObserverPublisher(True, self.temporary.name)
        runtime = SimpleNamespace(verification=True, state=Mock(return_value='stopped'), start=Mock(),
                                  stop=Mock(), panic=Mock(), thread=None, error='', stop_requested=threading.Event(),profile=Path(self.temporary.name),engine=SimpleNamespace())
        host = BackendHost(settings, publisher, runtime, [{'id': 0, 'label': 'Synthetic input'}])
        self.addCleanup(host.close)
        import datetime
        from service_schedule import effective_start_settings
        with patch('desktop_backend.effective_start_settings', side_effect=lambda raw, _: effective_start_settings(raw, datetime.datetime(2026, 10, 17))):
            self.assertFalse(host.start())
        runtime.start.assert_not_called()
        self.assertIn('supported primary language', host.notice)

    def test_host_boot_never_starts_recognition_and_close_stops_only_owned_runtime(self):
        publisher = ObserverPublisher(True, self.temporary.name)
        runtime = SimpleNamespace(verification=True, state=Mock(return_value='stopped'), start=Mock(return_value=True),
                                  stop=Mock(), panic=Mock(), thread=None, error='', stop_requested=threading.Event(),profile=Path(self.temporary.name),engine=SimpleNamespace())
        host = BackendHost(settings, publisher, runtime, [{'id': 0, 'label': 'Synthetic input'}])
        self.addCleanup(publisher.close)
        runtime.start.assert_not_called()
        host.tick()
        self.assertEqual(publisher.snapshot()['host']['verification'], True)
        self.assertTrue(host.close())
        runtime.stop.assert_called_once()

    def test_start_rejects_saved_output_device_after_audio_devices_change(self):
        values, _ = self.store.load()
        values['mic_index'] = 4  # A stale index can now identify a speaker.
        self.path.write_text(json.dumps(values))
        publisher = ObserverPublisher(True, self.temporary.name)
        runtime = SimpleNamespace(verification=True, state=Mock(return_value='stopped'), start=Mock(),
                                  stop=Mock(), panic=Mock(), thread=None, error='', stop_requested=threading.Event(),
                                  profile=Path(self.temporary.name),engine=SimpleNamespace())
        host = BackendHost(settings, publisher, runtime, [{'id': 2, 'label': 'MacBook Air Microphone'}])
        self.addCleanup(host.close)
        self.assertFalse(host.start())
        runtime.start.assert_not_called()
        self.assertIn('Choose a microphone in Settings', host.notice)

    def test_unexpected_start_error_never_exports_raw_exception(self):
        publisher = ObserverPublisher(True, self.temporary.name)
        runtime = SimpleNamespace(verification=True, state=Mock(return_value='stopped'), start=Mock(side_effect=ValueError('private-key')),
                                  stop=Mock(), panic=Mock(), thread=None, error='', stop_requested=threading.Event(),profile=Path(self.temporary.name),engine=SimpleNamespace())
        host = BackendHost(settings, publisher, runtime, [{'id': 0, 'label': 'Synthetic input'}])
        self.addCleanup(host.close)
        with patch('desktop_backend.logging.getLogger') as logger:
            self.assertFalse(host.start())
            logger.return_value.exception.assert_called_once()
        host.tick()
        self.assertNotIn('private-key', str(publisher.snapshot()))
        self.assertIn('private backend log', host.notice)

    def test_profile_override_isolated_and_legacy_profile_unchanged_when_unset(self):
        with patch.dict(os.environ, {'VERSEVIEW_PROFILE_DIRECTORY': self.temporary.name}):
            self.assertEqual(self.real_app_data_dir(), Path(self.temporary.name))
        with patch.dict(os.environ, {}, clear=True):
            with patch('pathlib.Path.home', return_value=Path(self.temporary.name)/'legacy-home'), patch('pathlib.Path.mkdir'):
                self.assertNotEqual(self.real_app_data_dir(), Path(self.temporary.name))

    def test_settings_module_import_does_not_require_tkinter(self):
        source = Path(settings.__file__).read_text(encoding='utf-8')
        import ast
        tree = ast.parse(source)
        self.assertFalse(any(isinstance(node, ast.Import) and any(alias.name.startswith('tkinter') for alias in node.names)
                             for node in tree.body))


if __name__ == '__main__': unittest.main()
