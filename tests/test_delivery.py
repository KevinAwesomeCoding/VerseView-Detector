"""Delivery regression tests: real engine, fake browser/LLM, no live services."""
import logging
import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, Mock, patch

# Keep import-time logging and the Discord maintenance thread isolated.
with patch('logging.FileHandler', return_value=logging.NullHandler()), patch.object(threading.Thread, 'start'):
    import vv_streaming_master as engine
engine.logger.disabled = True
REAL_CONNECT = engine.VerseController.connect


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch('requests.sessions.Session.request', side_effect=AssertionError('Live HTTP forbidden')),
            patch.object(engine.VerseController, 'connect', side_effect=AssertionError('Live browser forbidden')),
            patch.object(engine, '_trigger_atem_keyer'),
            patch.object(engine, 'send_to_discord'),
            patch.object(engine, 'multi_fetch', return_value='Isolated verse text'),
            patch.object(engine, '_excerpt_since_last_advance', return_value='Isolated spoken excerpt'),
            patch.object(engine, '_mark_advance_offset'),
            patch.object(engine, '_llm_semantic_match', return_value=True),
            patch.object(engine.time, 'time', return_value=1000.0),
            patch.object(engine.time, 'sleep'),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = True
        engine.CONFIRM_CALLBACK = None
        engine.CONFIRM_REQUEST_CALLBACK = None
        engine.ASK_BEFORE_SENDING = False
        engine.AUTO_CLEAR_VERSE_ENABLED = True
        engine.AUTO_CLEAR_VERSE_SECONDS = 60
        engine.CONFIDENCE_THRESHOLD = .75
        engine.WORSHIP_MODE = False
        engine.WORSHIP_SUPPRESSED_COUNT = 0
        engine.DELIVERY_HOLD = False
        engine.VERSE_INTERRUPT_ENABLED = False
        engine.SCRIPTURE_READ_MODE = False
        engine.ONWARDS_MODE = 'off'
        engine.onwards_active = False
        engine._onwards_semantic_in_flight = False
        engine._onwards_last_excerpt = ''
        engine._onwards_last_check_time = 0
        engine._onwards_total_requests = 0
        engine._onwards_accepted_count = 0
        engine._split_range_pending = None
        engine._dual_explicit_pending = None
        engine._onwards_pending_streams.clear()
        for timer in engine._onwards_fallback_timers.values(): timer.cancel()
        engine._onwards_fallback_timers.clear()
        engine.DUAL_STT_ENABLED = False
        engine.PRIMARY_LANGUAGE = 'en'
        engine.SECONDARY_LANGUAGE = None
        engine.ONWARDS_TRANSCRIPT_PREFERENCE = 'english_preferred'
        engine.full_sermon_transcript = ''
        engine.full_sermon_transcript_secondary = ''
        engine.COOLDOWN = 3
        engine.DEDUP_WINDOW = 60
        engine.groq_client = object()
        engine.cerebras_client = None
        engine.LOCAL_LLM_ENABLED = False
        engine._last_presented_book_chapter = None
        engine._last_presented_time = 0
        engine._session_verse_high_water.clear()
        engine._verse_history.clear()
        engine.verses_cited.clear()
        engine.current_book = engine.current_chapter = engine.current_verse = None
        engine._sermon_anchor_book = engine._sermon_anchor_chapter = engine._sermon_anchor_verse = None
        engine._xref_anchor_book = engine._xref_anchor_chapter = engine._xref_anchor_verse = None
        engine._xref_anchor_time = 0.0
        engine._explicit_chapter_anchor_book = engine._explicit_chapter_anchor_chapter = None
        engine._explicit_chapter_anchor_time = 0.0
        engine._manual_context_set_time = 0
        engine._shutdown_flag.clear()
        engine._queue_semantic_in_flight = engine._vtc_semantic_in_flight = False
        engine._queue_last_check_time = engine._vtc_last_check_time = 0
        engine._queue_last_excerpt = engine._vtc_last_excerpt = ''
        with engine.verse_queue_lock:
            engine._clear_verse_queue('Test reset')
        engine._cancel_vtc()
        engine._delivery_events.clear()
        self.ctrl = self.controller()

    def tearDown(self):
        self.join_workers()
        engine._cancel_vtc()

    def test_onwards_inherited_sdk_route_uses_configured_request_timeout(self):
        client = Mock()
        engine._role_completion('verse', [{'role': 'user', 'content': 'synthetic'}],
                                client, 'model', temperature=0, max_tokens=180,
                                request_timeout=23)
        client.chat.completions.create.assert_called_once_with(
            model='model', messages=[{'role': 'user', 'content': 'synthetic'}],
            temperature=0, max_tokens=180, timeout=23)

    def test_freepi_requires_session_probe_and_disables_after_ambiguous_reply(self):
        old = (engine.ONWARDS_PROVIDER, engine.ONWARDS_FREEPI_TERMS_REVIEWED,
               engine.ONWARDS_FREEPI_EXTERNAL_CONSENT, engine.ONWARDS_FREEPI_USE_BASIS,
               engine.ONWARDS_FREEPI_PROBE_OK, engine.ONWARDS_FREEPI_API_KEY,
               engine.ONWARDS_MODEL, engine.ONWARDS_TIMEOUT, engine.ONWARDS_INSTRUCTIONS,
               engine.ONWARDS_FREEPI_AUTHORIZATION_REF)
        self.addCleanup(lambda: (
            setattr(engine, 'ONWARDS_PROVIDER', old[0]),
            setattr(engine, 'ONWARDS_FREEPI_TERMS_REVIEWED', old[1]),
            setattr(engine, 'ONWARDS_FREEPI_EXTERNAL_CONSENT', old[2]),
            setattr(engine, 'ONWARDS_FREEPI_USE_BASIS', old[3]),
            setattr(engine, 'ONWARDS_FREEPI_PROBE_OK', old[4]),
            setattr(engine, 'ONWARDS_FREEPI_API_KEY', old[5]),
            setattr(engine, 'ONWARDS_MODEL', old[6]),
            setattr(engine, 'ONWARDS_TIMEOUT', old[7]),
            setattr(engine, 'ONWARDS_INSTRUCTIONS', old[8]),
            setattr(engine, 'ONWARDS_FREEPI_AUTHORIZATION_REF', old[9])))
        engine.ONWARDS_PROVIDER = 'freepi'
        engine.ONWARDS_FREEPI_TERMS_REVIEWED = True
        engine.ONWARDS_FREEPI_EXTERNAL_CONSENT = True
        engine.ONWARDS_FREEPI_USE_BASIS = 'personal'
        engine.ONWARDS_FREEPI_API_KEY = 'synthetic-test-key'
        engine.ONWARDS_MODEL = ''
        engine.ONWARDS_TIMEOUT = 30
        engine.ONWARDS_INSTRUCTIONS = ''
        engine.ONWARDS_FREEPI_PROBE_OK = False
        self.assertFalse(engine._onwards_freepi_ready())
        engine.ONWARDS_FREEPI_PROBE_OK = True
        self.assertTrue(engine._onwards_freepi_ready())
        engine.ONWARDS_FREEPI_USE_BASIS = 'written_authorization'
        engine.ONWARDS_FREEPI_AUTHORIZATION_REF = ''
        self.assertFalse(engine._onwards_freepi_ready())
        self.assertFalse(engine.test_onwards_provider_connection('freepi', {
            'onwards_freepi_terms_reviewed': True, 'onwards_freepi_external_consent': True,
            'onwards_freepi_use_basis': 'written_authorization', 'onwards_freepi_authorization_ref': '',
            'onwards_freepi_api_key': 'synthetic-test-key'})[0])
        engine.ONWARDS_FREEPI_AUTHORIZATION_REF = 'Agreement 2026-01'
        self.assertTrue(engine._onwards_freepi_ready())
        engine.ONWARDS_FREEPI_USE_BASIS = 'personal'
        with patch('onwards_ai.openai_completion', return_value='Please agree to continue'):
            self.assertIsNone(engine._onwards_model_result(
                'John 3:16', 'current words', 'John 3:17', 'next words', 'fresh spoken words'))
        self.assertFalse(engine._onwards_freepi_ready())
        engine._cancel_smart_amen_timer()
        self.ctrl.cancel_idle_clear()

    def test_idle_clear_restarts_on_new_verse_and_old_timer_cannot_clear_it(self):
        timers=[]
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds,self.callback,self.cancelled=seconds,callback,False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled=True
        engine.COOLDOWN=0
        with patch.object(engine.threading,'Timer',Timer):
            self.assertTrue(self.ctrl.send_verse('John 3:16',source='FAST-PATH'))
            self.assertEqual(timers[0].seconds,60)
            self.assertTrue(self.ctrl.send_verse('John 3:17',source='FAST-PATH'))
            self.assertTrue(timers[0].cancelled)
            timers[0].callback()
            self.ctrl.driver.find_element.assert_not_called()
            with patch.object(self.ctrl, 'close_presentation', wraps=self.ctrl.close_presentation) as close:
                timers[1].callback()
                close.assert_called_once()
            self.assertIsNone(self.ctrl._idle_clear_timer)

    def test_idle_clear_off_and_manual_close_cancel_pending_timer(self):
        engine.AUTO_CLEAR_VERSE_ENABLED=False
        self.assertTrue(self.ctrl.send_verse('John 3:16',source='FAST-PATH'))
        self.assertIsNone(self.ctrl._idle_clear_timer)
        engine.AUTO_CLEAR_VERSE_ENABLED=True
        self.ctrl.note_presented_verse()
        timer=self.ctrl._idle_clear_timer
        self.assertIsNotNone(timer)
        self.ctrl.close_presentation()
        self.assertIsNone(self.ctrl._idle_clear_timer)

    def test_explicit_remote_display_starts_same_idle_clear_timer(self):
        previous=engine._controller
        engine._controller=self.ctrl
        self.addCleanup(setattr,engine,'_controller',previous)
        with patch.object(self.ctrl,'note_presented_verse') as note, patch.object(engine,'set_context'):
            ok,_=engine.remote_present_verse('John 3:16')
        self.assertTrue(ok)
        note.assert_called_once()

    def controller(self):
        ctrl = engine.VerseController()
        ctrl.driver = Mock()
        ctrl.driver.switch_to = Mock()
        type(ctrl.driver.switch_to).alert = property(lambda _: (_ for _ in ()).throw(RuntimeError('No alert')))
        ctrl.box, ctrl.btn = object(), object()
        ctrl.vv_version = 'verseview11'
        return ctrl

    def join_workers(self):
        for worker in list(engine._active_bg_threads):
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive(), 'Worker failed to finish')
        engine._active_bg_threads.clear()

    def test_operator_mode_cancels_queues_and_worship_keeps_detection_without_presentation(self):
        self.queue()
        engine.set_delivery_mode(worship=True)
        self.assertEqual(list(engine.verse_queue), [])
        engine.VERSE_INTERRUPT_ENABLED = True
        self.assertFalse(self.send())
        self.assertTrue(self.events('DETECTED'))
        self.assertTrue(any(e['stage'] == 'worship' for e in self.events('SUPPRESSED')))
        self.assertIsNone(engine._vtc_pending_ref)
        self.ctrl.driver.execute_script.assert_not_called()
        engine.set_delivery_mode(worship=False)
        self.assertEqual(list(engine.verse_queue), [])

    def test_old_approval_cannot_replay_after_worship_is_switched_on_then_off(self):
        finished = threading.Event()
        def approve(*args):
            engine.set_delivery_mode(worship=True)
            engine.set_delivery_mode(worship=False)
            finished.set()
            return True
        engine.CONFIRM_REQUEST_CALLBACK = approve
        self.assertFalse(self.ctrl.send_verse('John 3:18', confidence=.2))
        self.assertTrue(finished.wait(2))
        deadline = __import__('time').monotonic() + 2
        while self.ctrl._confirm_pending and __import__('time').monotonic() < deadline:
            threading.Event().wait(.005)
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertTrue(any(e['outcome'] == 'CANCELLED' for e in engine.get_delivery_events()))

    def test_ask_before_sending_holds_eligible_verse_until_approval(self):
        waiting, release = threading.Event(), threading.Event()
        def confirm(*args):
            waiting.set(); release.wait(2); return True
        engine.ASK_BEFORE_SENDING = True
        engine.CONFIRM_REQUEST_CALLBACK = confirm
        self.assertFalse(self.ctrl.send_verse('John 3:18', confidence=1, source='FAST-PATH'))
        self.assertTrue(waiting.wait(1))
        self.ctrl.driver.execute_script.assert_not_called()
        release.set()
        deadline = __import__('time').monotonic() + 2
        while not self.events('COMMAND_ACCEPTED') and __import__('time').monotonic() < deadline:
            threading.Event().wait(.005)
        self.assertEqual(len(self.events('COMMAND_ACCEPTED')), 1)
        self.assertFalse(self.ctrl.send_verse('John 3:18', confidence=1, source='FAST-PATH'))
        self.assertEqual(len(self.events('MANUAL_CONFIRM_REQUIRED')), 1)

    def test_ask_before_sending_denial_never_presents(self):
        answered = threading.Event()
        def deny(*args):
            answered.set(); return False
        engine.ASK_BEFORE_SENDING = True
        engine.CONFIRM_REQUEST_CALLBACK = deny
        self.assertFalse(self.ctrl.send_verse('John 3:18', confidence=1, source='PARSER'))
        self.assertTrue(answered.wait(1))
        deadline = __import__('time').monotonic() + 2
        while self.ctrl._confirm_pending and __import__('time').monotonic() < deadline:
            threading.Event().wait(.005)
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertTrue(self.events('CANCELLED'))

    def test_emergency_hold_or_mode_change_before_click_cannot_present(self):
        engine.set_delivery_mode(worship=False, hold=True)
        self.assertFalse(self.send()); self.ctrl.driver.execute_script.assert_not_called()
        engine.set_delivery_mode(worship=False)
        self.ctrl.driver.execute_script.side_effect = lambda *args: engine.set_delivery_mode(worship=True)
        self.assertFalse(self.send())
        self.assertEqual(self.ctrl.driver.execute_script.call_count, 1)
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.assertTrue(self.events('CANCELLED'))
        engine.set_delivery_mode(worship=False)

    def events(self, outcome=None):
        return [e for e in engine.get_delivery_events() if outcome is None or e['outcome'] == outcome]

    def send(self, ref='John 3:16', **kwargs):
        return engine.deliver_verse(ref, self.ctrl, source='FAST-PATH', bypass_cooldown=True, **kwargs)

    def queue(self, first=16, last=17):
        real_thread = threading.Thread
        workers = []
        def make_thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            workers.append(worker)
            return worker
        with patch.object(engine.threading, 'Thread', side_effect=make_thread):
            engine.queue_verse_range('John', '3', first, last, self.ctrl)
        for worker in workers:
            worker.join(timeout=2)
            self.assertFalse(worker.is_alive())

    def test_desktop_manual_tools_use_real_worship_duplicate_and_epoch_guards(self):
        from types import SimpleNamespace
        from desktop_verses import VerseTools
        engine._controller = self.ctrl
        runtime = SimpleNamespace(engine=engine, state=lambda:'running', stop_requested=threading.Event())
        tools = VerseTools(runtime, lambda *args:[{'num':16,'text':'Synthetic fixture'}])
        self.addCleanup(tools.join)
        def preview_send():
            tools.preview('John 3:16'); tools.lookup_worker.join(2)
            tools.send(tools.selected['id']); tools.send_worker.join(2)
            return tools.snapshot()['last_send']
        engine.set_delivery_mode(worship=True)
        sent = preview_send()
        self.assertEqual(sent['outcome'], 'SUPPRESSED')
        self.assertTrue(any(e['stage']=='worship' and e['candidate_id']==sent['candidate_id'] for e in self.events()))
        self.ctrl.driver.execute_script.assert_not_called()
        engine.set_delivery_mode(worship=False)
        self.assertEqual(preview_send()['outcome'], 'COMMAND_ACCEPTED')
        count = self.ctrl.driver.execute_script.call_count
        self.assertEqual(preview_send()['outcome'], 'SUPPRESSED')
        self.assertEqual(self.ctrl.driver.execute_script.call_count, count)
        old_epoch = engine._delivery_epoch
        engine.set_delivery_mode(worship=False)
        self.assertFalse(engine.deliver_verse('John 3:17', self.ctrl, source='DESKTOP-MANUAL', expected_epoch=old_epoch))
        self.assertEqual(self.ctrl.driver.execute_script.call_count, count)
        self.assertEqual(self.events()[-1]['outcome'], 'CANCELLED')

    def test_accepted_candidate_reaches_browser_with_one_id(self):
        self.assertTrue(self.send())
        self.assertEqual(self.ctrl.driver.execute_script.call_count, 2)
        events = self.events()
        self.assertEqual([e['outcome'] for e in events],
                         ['DETECTED', 'CHECKING', 'DELIVERY_REQUESTED', 'COMMAND_ACCEPTED'])
        attempt = next(event for event in events if event['stage'] == 'delivery_attempt')
        self.assertEqual(attempt['confidence_semantics'], 'internal_detection_score_not_probability')
        self.assertEqual(len({e['candidate_id'] for e in events}), 1)
        self.assertFalse(self.events('PRESENTATION_CONFIRMED'))

    def test_discord_manual_backtracking_bypasses_only_exact_duplicate_windows(self):
        self.assertTrue(engine.deliver_verse('John 3:16', self.ctrl, bypass_cooldown=True,
                                             source='DISCORD-MANUAL', stream='unknown', candidate_id='a'*32))
        self.assertTrue(engine.deliver_verse('John 3:17', self.ctrl, bypass_cooldown=True,
                                             source='DISCORD-MANUAL', stream='unknown', candidate_id='b'*32))
        self.assertTrue(engine.deliver_verse('John 3:16', self.ctrl, bypass_cooldown=True,
                                             source='DISCORD-MANUAL', stream='unknown', candidate_id='c'*32))
        self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, bypass_cooldown=True,
                                              source='PARSER', stream='primary', candidate_id='d'*32))
        self.assertTrue(any(row['stage']=='manual_repeat' and row['outcome']=='AUTHORIZED'
                            for row in self.events()))
        self.ctrl._uncertain_sends['John 3:16']=1000
        self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, bypass_cooldown=True,
                                              source='DISCORD-MANUAL', stream='unknown', candidate_id='e'*32))

    def test_changed_verse_in_same_chapter_passes(self):
        self.assertTrue(self.send())
        with patch.object(engine.time, 'time', return_value=1005):
            self.assertTrue(self.send('John 3:17'))
        self.assertEqual(self.ctrl.driver.execute_script.call_count, 4)

    def test_desktop_bot_keeps_real_worship_guard_and_candidate_acceptance(self):
        from types import SimpleNamespace
        from desktop_bot_bridge import ManagedBotBridge
        bridge=ManagedBotBridge(SimpleNamespace(engine=engine,stop_requested=threading.Event()))
        with patch.object(engine,'_controller',self.ctrl):
            engine.WORSHIP_MODE=True
            self.assertFalse(bridge.present('John 3:19','a'*32))
            self.assertTrue(any(e['candidate_id']=='a'*32 and e['stage']=='worship' and e['outcome']=='SUPPRESSED' for e in self.events()))
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
            engine.WORSHIP_MODE=False
            self.assertTrue(bridge.present('John 3:20','b'*32))
            accepted=self.events('COMMAND_ACCEPTED')[-1]
            self.assertEqual((accepted['candidate_id'],accepted['source'],accepted['stream']),('b'*32,'DISCORD-MANUAL','unknown'))

    def test_desktop_watcher_manual_send_reaches_actual_delivery_and_keeps_worship_guard(self):
        from types import SimpleNamespace
        from desktop_suggestions import WatcherInbox
        inbox=WatcherInbox(engine,lambda:True)
        receive=inbox.prepare(True)
        def suggestion(ref):
            return SimpleNamespace(suggested_reference=ref,status='passive_suggest',confidence=.7,
                stream='secondary',language='ml',reasoning='Synthetic advice')
        with patch.object(engine,'_controller',self.ctrl):
            receive(suggestion('John 3:19'))
            identity=inbox.snapshot()['rows'][0]['id']
            engine.WORSHIP_MODE=True
            inbox.send(identity);inbox.join()
            row=inbox.snapshot()['rows'][0]
            self.assertEqual(row['state'],'review')
            self.assertTrue(any(e['candidate_id']==row['candidate_id'] and e['stage']=='worship' and e['outcome']=='SUPPRESSED' for e in self.events()))
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
            engine.WORSHIP_MODE=False
            receive(suggestion('John 3:20'))
            identity=inbox.snapshot()['rows'][-1]['id']
            inbox.send(identity);inbox.join()
            row=inbox.snapshot()['rows'][-1]
            self.assertEqual(row['state'],'accepted')
            event=self.events('COMMAND_ACCEPTED')[-1]
            self.assertEqual((event['candidate_id'],event['source'],event['stream']),
                             (row['candidate_id'],'WATCHER-MANUAL','secondary'))

    def test_desktop_high_confidence_watcher_requires_approval_and_preserves_legacy_mode(self):
        from types import SimpleNamespace
        suggestion=SimpleNamespace(suggested_reference='John 3:19',status=engine.WatcherStatus.AUTO_SUGGEST,
            confidence=.95,stream='primary',delivery_epoch=engine._delivery_epoch)
        callback=Mock()
        with patch.object(engine,'WATCHER_REQUIRE_APPROVAL',True),patch.object(engine,'WATCHER_SUGGESTION_CALLBACK',callback),patch.object(engine,'deliver_verse') as deliver:
            engine._handle_watcher_suggestion(suggestion)
            callback.assert_called_once_with(suggestion);deliver.assert_not_called()
        with patch.object(engine,'WATCHER_REQUIRE_APPROVAL',False),patch.object(engine,'WATCHER_SUGGESTION_CALLBACK',None),patch.object(engine,'deliver_verse') as deliver,patch.object(engine.threading,'Thread') as worker:
            engine._handle_watcher_suggestion(suggestion)
            worker.assert_called_once();worker.call_args.kwargs['target']()
            self.assertEqual(deliver.call_args.kwargs['expected_epoch'],engine._delivery_epoch)

    def test_kjv_grid_and_delivery_share_validated_metadata_without_changing_other_numbering(self):
        with patch.object(engine,'BIBLE_TRANSLATION','kjv'):
            self.assertFalse(engine._reject_verse_out_of_range('Leviticus 27:34'))
            self.assertTrue(engine._reject_verse_out_of_range('John 3:37'))
            self.assertTrue(engine._reject_verse_out_of_range('3 John 1:15'))
            self.assertTrue(engine._is_structurally_impossible('Leviticus 28:1','Leviticus chapter twenty eight verse one'))
        with patch.object(engine,'BIBLE_TRANSLATION','web'):
            self.assertFalse(engine._reject_verse_out_of_range('3 John 1:15'))

    def test_transliteration_request_is_limited_to_malayalam_sarvam_streams(self):
        with patch.object(engine,'MALAYALAM_TRANSLITERATION',True),patch.object(engine,'PRIMARY_LANGUAGE','en'),patch.object(engine,'SECONDARY_LANGUAGE','ml'),patch.object(engine,'SarvamProvider') as provider:
            engine.build_stt_provider('sarvam',self.ctrl,False)
            self.assertFalse(provider.call_args.args[0]['transliteration'])
            engine.build_stt_provider('sarvam',self.ctrl,True)
            self.assertTrue(provider.call_args.args[0]['transliteration'])

    def test_notes_only_configuration_keeps_the_observer_session_and_legacy_default_still_begins(self):
        # Preserve module settings because configure intentionally initializes globals.
        with patch.dict(engine.__dict__, dict(engine.__dict__)), patch.object(engine, '_observer_begin') as begin:
            engine.configure(llm_enabled=False, watcher_enabled=False, begin_observer_session=False)
            begin.assert_not_called()
            engine.configure(llm_enabled=False, watcher_enabled=False)
            begin.assert_called_once()

    def test_captured_summary_uses_both_snapshot_languages_and_never_sends_notes_notifications(self):
        from types import SimpleNamespace
        client=Mock();client.chat.completions.create.return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='Captured summary'))])
        captured=dict(transcript='CAPTURED PRIMARY '*12,transcript_secondary='മലയാളം '*30,verses_cited=['John 3:16'],stream_languages={'primary':'en','secondary':'ml'})
        with patch.object(engine,'LLM_ENABLED',True),patch.object(engine,'_free_cloud_router',None),patch.object(engine,'_local_llm_active_for',return_value=False),patch.object(engine,'mistral_client',client),patch.object(engine,'full_sermon_transcript','LATER LIVE SPEECH'),patch.object(engine,'send_sermon_notes_to_discord') as notify:
            result=engine.generate_sermon_summary(captured,notify=False,strict=True)
            prompt=client.chat.completions.create.call_args.kwargs['messages'][0]['content']
            self.assertIn('CAPTURED PRIMARY',prompt);self.assertIn('മലയാളം',prompt);self.assertIn('SECONDARY TRANSCRIPT (ml)',prompt)
            self.assertNotIn('LATER LIVE SPEECH',prompt);self.assertIn('John 3:16',result);notify.assert_not_called()

    def test_memory_reset_clears_both_streams_and_guesses_but_retains_delivery_evidence_and_guards(self):
        engine.full_sermon_transcript='Primary';engine.full_sermon_transcript_secondary='Secondary'
        engine._session_verse_high_water['John 3']=17
        engine.current_book,engine.current_chapter,engine.current_verse='John','3','17'
        before=(engine.WORSHIP_MODE,engine.COOLDOWN,engine.DEDUP_WINDOW,engine.REQUIRE_VERIFY)
        self.send('John 3:16');events=list(engine.get_delivery_events());commands=self.ctrl.driver.execute_script.call_count
        with patch.object(engine,'_controller',self.ctrl):engine.reset_desktop_memory()
        self.assertEqual(engine.full_sermon_transcript,'');self.assertEqual(engine.full_sermon_transcript_secondary,'')
        self.assertFalse(engine._session_verse_high_water);self.assertIsNone(engine.current_book)
        self.assertFalse(self.ctrl.history);self.assertIsNone(self.ctrl.pending_verse)
        self.assertEqual(list(engine.get_delivery_events()),events);self.assertEqual(self.ctrl.driver.execute_script.call_count,commands)
        self.assertEqual((engine.WORSHIP_MODE,engine.COOLDOWN,engine.DEDUP_WINDOW,engine.REQUIRE_VERIFY),before)

    def test_failed_connection_does_not_poison_retry(self):
        self.ctrl.driver = None
        self.ctrl.connect = Mock(return_value=False)
        self.assertFalse(self.send())
        self.assertEqual(engine._last_presented_time, 0)
        self.assertEqual(self.ctrl.history, {})
        self.ctrl.driver = Mock()
        with patch.object(engine.time, 'time', return_value=1001):
            self.assertTrue(self.send())
        self.assertEqual(self.events('DELIVERY_FAILED')[0]['reason'], 'Controller connection failed')

    def test_failed_input_update_does_not_poison_retry(self):
        self.ctrl.driver.execute_script.side_effect = RuntimeError('secret-content-must-not-be-logged')
        self.assertFalse(self.send())
        self.assertEqual(self.ctrl.history, {})
        self.assertEqual(engine._last_presented_time, 0)
        self.ctrl.driver = Mock()
        self.assertTrue(self.send())
        self.assertNotIn('secret-content', str(self.events()))

    def test_uncertain_click_does_not_blindly_retry(self):
        self.ctrl.driver.execute_script.side_effect = [None, RuntimeError('transport lost')]
        self.assertFalse(self.send())
        self.assertTrue(self.events('DELIVERY_FAILED')[-1]['delivery_uncertain'])
        self.assertEqual(self.ctrl.history, {})
        self.ctrl.driver = Mock()
        self.assertFalse(self.send())
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'uncertain_command')

    def test_suppression_does_not_extend_cooldown(self):
        self.assertTrue(self.send())
        for tick in (1005, 1009, 1015, 1030, 1059):
            with patch.object(engine.time, 'time', return_value=tick):
                self.assertFalse(self.send())
        self.assertEqual(engine._last_presented_time, 1000)
        with patch.object(engine.time, 'time', return_value=1061):
            self.assertTrue(self.send())
        self.assertTrue(all('guard' in e for e in self.events('SUPPRESSED')))

    def test_global_cooldown_kept(self):
        self.assertTrue(self.send())
        self.assertFalse(engine.deliver_verse('Romans 8:1', self.ctrl, source='PARSER'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'COOLDOWN')

    def test_worship_mode_kept(self):
        engine.WORSHIP_MODE = True
        self.assertFalse(self.send())
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'WORSHIP_MODE')

    def test_worship_suppression_count_and_mode_change_diagnostics(self):
        decisions = []
        with patch.object(engine, '_session_decision', side_effect=lambda *a, **kw: decisions.append((a, kw))):
            engine.set_delivery_mode(worship=True, hold=False)
            self.assertFalse(self.send())
            self.assertEqual(engine.WORSHIP_SUPPRESSED_COUNT, 1)
            self.assertEqual(self.events('SUPPRESSED')[-1]['suppression_count'], 1)
            engine.set_delivery_mode(worship=False, hold=False)
        self.assertEqual([entry[0][1] for entry in decisions], ['CHANGED', 'CHANGED'])
        self.assertTrue(all(entry[1]['evidence']['timed_release_cancel_requested'] for entry in decisions))

    def test_invalid_candidate(self):
        self.assertFalse(self.send('John 3:999'))
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertTrue(self.events('INVALID'))

    def test_out_of_range_full_reference_cannot_fall_back_to_sermon_anchor(self):
        # Oct 25 18-38-53 log, lines 2555/2610-2620. The book and
        # number arrive in separate STT chunks but reach the hybrid parser together.
        cases = (
            ('Matthew fifteen verse ninety. There it says, for out of the heart comes evil thoughts, murder, and', 'Matthew 15:90', '44'),
            # Keep this independent of the existing Psalm alias validation fix:
            # verse 26 is valid in Psalm 44, but not in Matthew 1.
            ('Matthew chapter one verse twenty six', 'Matthew 1:26', '44'),
        )
        for text, rejected, chapter in cases:
            with self.subTest(text=text), patch.object(engine, 'normalize_numbers_only', engine.norm_eng), patch.object(engine, '_get_contextual_anchor', return_value=('Psalm', chapter, '2')):
                engine.current_book, engine.current_chapter, engine.current_verse = 'Psalm', chapter, '2'
                engine._delivery_events.clear()
                self.assertEqual(engine.parse_eng(text), [rejected])
                self.assertFalse(engine.detect_verse_hybrid(text, self.ctrl, parser=engine.parse_eng))
                self.assertEqual([(e['reference'], e['reason']) for e in self.events('SUPPRESSED')],
                                 [(rejected, 'Reference is out of range')])
                self.assertFalse(any(e['source'] == 'CONTEXTUAL' for e in self.events()))
                self.ctrl.driver.execute_script.assert_not_called()
                self.assertEqual(self.ctrl.history, {})

    def test_recorded_cross_references_survive_unrelated_chapter_high_water(self):
        for anchor, high_chapter, text, expected in (
            ('Psalm', '25', 'Matthew chapter twelve verse thirty five', 'Matthew 12:35'),
            ('Proverbs', '18', 'Ecclesiastes chapter seven verse nine. Be not quick in your spirit', 'Ecclesiastes 7:9'),
            ('Matthew', '40', 'Hebrews chapter thirteen verses seven and seventeen', 'Hebrews 13:7'),
        ):
            with self.subTest(text=text), patch.object(engine, 'normalize_numbers_only', engine.norm_eng):
                engine.current_book, engine.current_chapter = anchor, high_chapter
                engine._session_verse_high_water.clear()
                engine._session_verse_high_water[f'{anchor} {high_chapter}'] = 1
                ctrl = self.controller()
                engine._delivery_events.clear()
                self.assertTrue(engine._detect_explicit_reference(text, ctrl, parser=engine.parse_eng))
                self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], expected)

    def test_new_explicit_chapter_supersedes_older_xref_and_sermon_anchor(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Exodus', '32', '4'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Exodus', '32', '4'
        engine._xref_anchor_book, engine._xref_anchor_chapter, engine._xref_anchor_verse = 'Ruth', '1', '1'
        engine._xref_anchor_time = 999.0
        ctrl = self.controller()
        with patch.object(engine.time, 'time', return_value=1000.0):
            self.assertTrue(engine.detect_verse_hybrid(
                'Turn to Jeremiah chapter thirty nine', ctrl, parser=engine.parse_eng))
            self.assertEqual((engine.current_book, engine.current_chapter), ('Jeremiah', '39'))
            self.assertTrue(engine.detect_verse_hybrid(
                'Later, we see in verse fifteen, when Jeremiah had been confined to the courtyard',
                ctrl, parser=engine.parse_eng))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Jeremiah 39:15')

    def test_ambiguous_chapter_pair_does_not_change_context(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Exodus', '32', '4'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Exodus', '32', '4'
        ctrl = self.controller()
        self.assertFalse(engine.detect_verse_hybrid('Acts chapter ten and eleven', ctrl, parser=engine.parse_eng))
        self.assertEqual((engine.current_book, engine.current_chapter), ('Exodus', '32'))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_full_reference_wins_over_conflicting_chapter_only_same_blob_in_both_parsers(self):
        timers = []
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'en', 'ml'
        engine.REQUIRE_VERIFY = engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        with patch.object(engine.threading, 'Timer', Timer):
          for order in (('primary', 'secondary'), ('secondary', 'primary')):
            with self.subTest(order=order):
                engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', '6'
                engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'John', '3', '6'
                engine._dual_explicit_pending = None
                engine._last_presented_book_chapter = None
                engine._last_presented_time = 0
                engine.verses_cited.clear()
                engine._delivery_events.clear()
                self.ctrl.history.clear()
                self.ctrl.driver.reset_mock()
                parsers = {'primary': engine.parse_eng, 'secondary': engine.parse_hindi}
                for role in order:
                    token = engine.STT_STREAM_ROLE.set(role)
                    self.assertTrue(engine.detect_verse_hybrid(
                        'John chapter four verse five. Chapter six.', self.ctrl, parser=parsers[role]))
                    engine.STT_STREAM_ROLE.reset(token)
                    self.assertNotEqual(engine.current_chapter, '6')
                self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')], ['John 4:5'])

    def test_worship_suppressed_full_reference_does_not_apply_same_blob_chapter_fallback(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', '6'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'John', '3', '6'
        engine.WORSHIP_MODE = True
        self.assertTrue(engine.detect_verse_hybrid(
            'John chapter four verse five. Chapter six.', self.ctrl, parser=engine.parse_eng))
        self.assertEqual((engine.current_book, engine.current_chapter, engine.current_verse), ('John', '3', '6'))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_same_chapter_echo_preserves_last_accepted_verse(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '4', '9'
        self.assertFalse(engine.deliver_verse('John 4', self.ctrl, source='PARSER'))
        self.assertEqual((engine.current_book, engine.current_chapter, engine.current_verse), ('John', '4', '9'))

    def test_genuine_later_chapter_change_sets_context_for_following_verse(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '7', '12'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'John', '7', '12'
        self.assertTrue(engine.detect_verse_hybrid('John chapter eight', self.ctrl, parser=engine.parse_eng))
        self.assertEqual((engine.current_book, engine.current_chapter), ('John', '8'))
        self.assertTrue(engine.detect_verse_hybrid('verse nine', self.ctrl, parser=engine.parse_eng))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 8:9')

    def test_accepted_sermon_return_clears_explicit_chapter_overlay(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Jeremiah', '39', None
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Exodus', '32', '4'
        engine._explicit_chapter_anchor_book, engine._explicit_chapter_anchor_chapter = 'Jeremiah', '39'
        engine._explicit_chapter_anchor_time = 999.0
        self.assertTrue(engine.deliver_verse('Exodus 32:5', self.ctrl, source='FAST-PATH'))
        self.assertEqual(engine._get_contextual_anchor(), ('Exodus', '32', '5'))

    def test_explicit_chapter_context_expires_after_cross_reference_window(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Exodus', '32', '4'
        engine._explicit_chapter_anchor_book, engine._explicit_chapter_anchor_chapter = 'Jeremiah', '39'
        engine._explicit_chapter_anchor_time = 880.0
        with patch.object(engine.time, 'time', return_value=1000.0):
            self.assertEqual(engine._get_contextual_anchor(), ('Exodus', '32', '4'))
        self.assertIsNone(engine._explicit_chapter_anchor_book)

    def test_hindi_parser_preserves_numbered_english_books_and_verse_separator(self):
        for spoken, expected in (
            ('Second Corinthians chapter seven verse ten', '2 Corinthians 7:10'),
            ('Second Timothy chapter four verse thirteen', '2 Timothy 4:13'),
            ('Second Peter chapter three verse fifteen', '2 Peter 3:15'),
            ('First John chapter three', '1 John 3'),
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(engine.parse_hindi(spoken)[0], expected)

    def test_invalid_explicit_chapter_does_not_mutate_active_context(self):
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '21', '5'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = '1 Kings', '21', '5'
        self.assertFalse(engine.detect_verse_hybrid(
            'First Kings chapter twenty five', self.ctrl, parser=engine.parse_hindi))
        self.assertEqual((engine.current_book, engine.current_chapter, engine.current_verse),
                         ('1 Kings', '21', '5'))

    def test_fuzzy_books_and_number_substrings_need_reference_evidence(self):
        for spoken in (
            'Achariah at one point if you read',
            'Point number two',
            'Ruth\'s dad first time',
            'two tablets', 'two colors', 'two sorrows', 'two thousand',
        ):
            with self.subTest(spoken=spoken):
                self.assertEqual(engine.parse_hindi(spoken), [])
        self.assertEqual(engine.parse_hindi('Achariah chapter one verse two'), ['Zechariah 1:2'])

    def test_person_guard_uses_book_token_for_chapter_only_candidate(self):
        spoken = "Ruth's dad first time. For those who have read the book of Jeremiah."
        self.assertFalse(engine.detect_verse_hybrid(spoken, self.ctrl, parser=lambda _text: ['Ruth 1']))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_read_intent_question_does_not_select_a_verse_or_replay_after_worship(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Matthew', '28', '12'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Matthew', '28', '12'
        engine.set_delivery_mode(worship=True, hold=False)
        spoken = 'What was the initial bible verse he read, which was the twelve'
        self.assertFalse(engine.detect_verse_hybrid(spoken, self.ctrl, parser=engine.parse_hindi))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        engine.set_delivery_mode(worship=False, hold=False)
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_plain_quantities_do_not_jump_to_active_chapter_verse(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Exodus', '32', '1'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Exodus', '32', '1'
        for spoken in ('two tablets', 'Point number two', 'two colors', 'two sorrows', 'two thousand'):
            with self.subTest(spoken=spoken):
                self.assertFalse(engine.detect_verse_hybrid(spoken, self.ctrl, parser=engine.parse_hindi))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_sequential_verse_still_requires_and_accepts_local_navigation_evidence(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Exodus', '32', '1'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Exodus', '32', '1'
        self.assertTrue(engine.detect_verse_hybrid('go to verse two', self.ctrl, parser=engine.parse_eng))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Exodus 32:2')

    def test_recorded_job_time_phrase_remains_suppressed(self):
        text = 'When when my when my job is last last two years ago,'
        with patch.object(engine, 'normalize_numbers_only', engine.norm_hindi):
            self.assertEqual(engine.parse_hindi(text), [])
            self.assertFalse(engine.detect_verse_hybrid(text, self.ctrl, parser=engine.parse_hindi))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.ctrl.driver.execute_script.assert_not_called()

    def test_chapter_only_does_not_report_delivery(self):
        self.assertFalse(self.send('John 3'))  # context update is not delivery
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.assertEqual(engine.current_chapter, '3')

    def test_redundant_chapter_only_echo_preserves_accepted_verse(self):
        engine._session_verse_high_water['John 3'] = 18
        engine.REQUIRE_VERIFY = True
        phrases = ('John chapter three verse sixteen', 'John three seventeen',
                   'John chapter three verse seventeen', 'John three seventeen', 'John three eighteen')
        for index, phrase in enumerate(phrases):
            with patch('parse_reference_eng.SPOKEN_NUMERAL_MODE', False):
                parsed = engine.parse_eng(phrase)
            with patch.object(engine.time,'time',return_value=1000+index*13):
                if index in (0,2): self.assertTrue(self.send(parsed[0]))
                else:
                    self.assertEqual(parsed,['John 3'])
                    self.assertFalse(engine.deliver_verse(parsed[0], self.ctrl, source='PARSER'))
                self.assertEqual(engine.current_verse, '16' if index < 2 else '17')
        self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')],['John 3:16','John 3:17'])
        self.assertEqual(self.ctrl.driver.execute_script.call_count,4)
        self.assertEqual(engine.current_verse, '17')

    def test_spoken_numeral_option_resolves_shorthand_and_keeps_duplicate_guard(self):
        engine._session_verse_high_water['John 3'] = 18
        with patch('parse_reference_eng.SPOKEN_NUMERAL_MODE', True):
            self.assertEqual(engine.parse_eng('John three seventeen'), ['John 3:17'])
        self.assertTrue(self.send('John 3:17'))
        self.assertFalse(self.send('John 3:17'))
        self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')], ['John 3:17'])

    def test_smart_amen_accepts_standalone_prayer_and_ignores_cancelled_timer(self):
        with patch.object(engine, 'SMART_AMEN_ENABLED', True), patch.object(engine.threading,'Timer') as timer:
            self.assertTrue(engine.check_smart_amen('Let us pray.',self.ctrl))
            self.assertEqual(timer.call_args.args[0],2.5)
            callback=timer.call_args.args[1]
            with patch.object(self.ctrl,'close_presentation') as clear:
                callback();clear.assert_called_once()
                self.assertIsNone(engine._smart_amen_timer)
            self.assertTrue(engine.check_smart_amen('Let us pray.',self.ctrl))
            callback=timer.call_args.args[1]
            engine.set_delivery_mode(worship=True)
            with patch.object(self.ctrl,'close_presentation') as clear:
                callback();clear.assert_not_called()
        with patch.object(engine,'SMART_AMEN_ENABLED',False):
            self.assertFalse(engine.check_smart_amen('Let us pray.',self.ctrl))

    def test_remote_connection_sequence_is_bounded_and_cancelled_without_retrying(self):
        async def run():
            for results, expected in [([False]*5, False), ([False,True], True)]:
                stop = asyncio.Event()
                controller = Mock(connection_failure='remote')
                controller.connect.side_effect = results
                with patch.object(engine, 'stop_event', stop), patch.object(engine, '_observer_emit') as emit, patch.object(engine.asyncio, 'sleep', new_callable=AsyncMock):
                    self.assertEqual(await engine._connect_verseview(controller), expected)
                    events = [c.kwargs for c in emit.call_args_list if c.args == ('remote_connection',)]
                    self.assertEqual(controller.connect.call_count, len(results))
                    self.assertEqual(events[-1]['status'], 'connected' if expected else 'failed')
                    self.assertEqual([e['attempt'] for e in events if e['status']=='connecting'], list(range(1,len(results)+1)))
            stop = asyncio.Event()
            def connect(): stop.set(); return True
            controller = Mock(); controller.connect.side_effect=connect
            with patch.object(engine,'stop_event',stop),patch.object(engine,'_observer_emit') as emit:
                self.assertFalse(await engine._connect_verseview(controller))
                self.assertEqual(emit.call_args_list[-2].kwargs['status'],'cancelled')
                self.assertEqual(controller.connect.call_count,1)
        asyncio.run(run())

    def test_hear_twice_verification_kept(self):
        engine.REQUIRE_VERIFY = True
        self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, source='PARSER'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'REQUIRE_VERIFY')
        self.assertTrue(engine.deliver_verse('John 3:16', self.ctrl, source='PARSER'))

    def test_manual_confirmation_holds_and_reuses_id(self):
        entered, release = threading.Event(), threading.Event()
        def confirm(*_):
            entered.set()
            if not release.wait(2):
                raise RuntimeError('test timed out')
            return True
        engine.CONFIRM_CALLBACK = confirm
        real_thread = threading.Thread
        workers = []
        def make_thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            workers.append(worker)
            return worker
        with patch.object(engine.threading, 'Thread', side_effect=make_thread):
            self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, confidence=.5, source='PARSER'))
        self.assertTrue(entered.wait(1))
        self.ctrl.driver.execute_script.assert_not_called()
        self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, confidence=.5, source='PARSER'))
        release.set()
        workers[0].join(2)
        self.assertFalse(workers[0].is_alive())
        pending_id = self.events('MANUAL_CONFIRM_REQUIRED')[0]['candidate_id']
        self.assertEqual(self.events('COMMAND_ACCEPTED')[0]['candidate_id'], pending_id)
        self.assertEqual(len(workers), 1)

    def test_contextual_confirmation_retains_candidate_identity_and_guards(self):
        for worship in (False, True):
            with self.subTest(worship=worship):
                self.ctrl = self.controller()
                engine._delivery_events.clear()
                engine._last_presented_time = 0
                engine._last_presented_book_chapter = None
                engine.WORSHIP_MODE = False
                calls, workers = [], []
                real_thread = threading.Thread
                def confirm(*args):
                    calls.append(args)
                    engine.WORSHIP_MODE = worship
                    return True
                def make_thread(*args, **kwargs):
                    worker = real_thread(*args, **kwargs)
                    workers.append(worker)
                    return worker
                engine.CONFIRM_REQUEST_CALLBACK = confirm
                with patch.object(engine.threading, 'Thread', side_effect=make_thread):
                    engine.deliver_verse('John 3:18', self.ctrl, confidence=.2, source='PARSER', stream='secondary')
                workers[0].join(2)
                self.assertFalse(workers[0].is_alive())
                held_id = self.events('MANUAL_CONFIRM_REQUIRED')[0]['candidate_id']
                self.assertEqual(calls, [('John 3:18', .2, held_id, 'PARSER', 'secondary')])
                if worship:
                    self.assertFalse(self.events('COMMAND_ACCEPTED'))
                    self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'WORSHIP_MODE')
                else:
                    self.assertEqual(self.events('COMMAND_ACCEPTED')[0]['candidate_id'], held_id)
                engine.WORSHIP_MODE = False

    def test_manual_rejection_and_callback_exception(self):
        for result in (False, RuntimeError('private callback content')):
            with self.subTest(result=type(result).__name__):
                engine.CONFIRM_CALLBACK = Mock(side_effect=result) if isinstance(result, Exception) else Mock(return_value=result)
                workers = []
                real_thread = threading.Thread
                def make_thread(*args, **kwargs):
                    worker = real_thread(*args, **kwargs)
                    workers.append(worker)
                    return worker
                with patch.object(engine.threading, 'Thread', side_effect=make_thread):
                    engine.deliver_verse('John 3:16', self.ctrl, confidence=.5, source='PARSER')
                workers[0].join(2)
                self.assertFalse(workers[0].is_alive())
                self.assertEqual(self.ctrl._confirm_pending, set())
        self.assertTrue(self.events('CANCELLED'))
        self.assertTrue(self.events('ERROR'))
        self.ctrl.driver.execute_script.assert_not_called()

    def test_queued_verse_releases_with_original_id_and_stream(self):
        token = engine.STT_STREAM_ROLE.set('secondary')
        try:
            self.queue()
        finally:
            engine.STT_STREAM_ROLE.reset(token)
        candidate_id = engine.verse_queue[0][3]
        engine.check_verse_queue('ignored', self.ctrl)
        self.join_workers()
        self.assertEqual(engine.verse_queue, [])
        accepted = self.events('COMMAND_ACCEPTED')[0]
        self.assertEqual(accepted['candidate_id'], candidate_id)
        self.assertEqual(accepted['stream'], 'secondary')
        self.assertEqual(accepted['reference'], 'John 3:17')

    def test_queue_replacement_and_expiry_are_explained(self):
        self.queue()
        first_id = engine.verse_queue[0][3]
        self.queue(first=17, last=18)
        self.assertTrue(any(e['candidate_id'] == first_id for e in self.events('CANCELLED')))
        with patch.object(engine.time, 'time', return_value=1181):
            engine.check_verse_queue('ignored', self.ctrl)
        self.assertEqual(engine.verse_queue, [])
        self.assertTrue(self.events('EXPIRED'))

    def test_replaced_range_fetch_cannot_repopulate_queue(self):
        entered, release = threading.Event(), threading.Event()
        def fetch(ref):
            if ref == 'John 3:17':
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('test timed out')
            return 'Isolated verse'
        real_thread = threading.Thread
        workers = []
        def make_thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            workers.append(worker)
            return worker
        with patch.object(engine, 'fetch_verse_text', side_effect=fetch), patch.object(engine.threading, 'Thread', side_effect=make_thread):
            engine.queue_verse_range('John', '3', 16, 17, self.ctrl)
            self.assertTrue(entered.wait(1))
            engine.queue_verse_range('John', '3', 17, 18, self.ctrl)
            release.set()
            for worker in workers:
                worker.join(2)
                self.assertFalse(worker.is_alive())
        self.assertEqual([entry[0] for entry in engine.verse_queue], ['John 3:18'])
        self.assertEqual(len(self.events('CANCELLED')), 1)

    def test_queue_fetch_and_send_failures_are_recorded(self):
        with patch.object(engine, 'fetch_verse_text', return_value=None):
            self.queue()
        self.assertEqual(engine.verse_queue, [])
        self.assertEqual(self.events('DELIVERY_FAILED')[-1]['stage'], 'fetch')
        self.queue()
        self.ctrl.driver.execute_script.side_effect = RuntimeError('send failed')
        engine.check_verse_queue('ignored', self.ctrl)
        self.join_workers()
        self.assertEqual(engine.verse_queue, [])
        self.assertEqual(self.events('DELIVERY_FAILED')[-1]['stage'], 'browser_command')

    def test_queue_semantic_exception_remains_visible(self):
        self.queue()
        with patch.object(engine, '_llm_semantic_match', side_effect=RuntimeError('private excerpt')):
            engine.check_verse_queue('ignored', self.ctrl)
            self.join_workers()
        self.assertTrue(self.events('ERROR'))
        self.assertEqual(len(engine.verse_queue), 1)  # pending, can be checked again
        self.assertFalse(engine._queue_semantic_in_flight)

    def test_queue_book_change_cancels(self):
        self.queue()
        engine.current_book, engine.current_chapter = 'Romans', '8'
        engine.check_verse_queue('ignored', self.ctrl)
        self.assertEqual(engine.verse_queue, [])
        self.assertTrue(self.events('CANCELLED'))

    def test_missing_controller_and_controls(self):
        self.assertFalse(engine.deliver_verse('John 3:16', None))
        self.ctrl.btn = None
        self.assertFalse(self.send())
        self.assertEqual(len(self.events('DELIVERY_FAILED')), 2)

    def test_concurrent_candidates_produce_one_command(self):
        barrier = threading.Barrier(8)
        def send():
            barrier.wait()
            self.send()
        workers = [threading.Thread(target=send) for _ in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(self.ctrl.driver.execute_script.call_count, 2)
        self.assertEqual(len(self.events('COMMAND_ACCEPTED')), 1)

    def test_post_command_error_preserves_accepted_state(self):
        with patch.object(engine, '_trigger_atem_keyer', side_effect=RuntimeError('ancillary failure')):
            self.assertTrue(self.send())
        self.assertTrue(self.events('COMMAND_ACCEPTED'))
        self.assertEqual(self.events('ERROR')[-1]['stage'], 'post_command')
        self.ctrl.driver = Mock()
        self.assertFalse(self.send())
        self.ctrl.driver.execute_script.assert_not_called()

    def test_vtc_replacement_expiry_and_release(self):
        engine.VERSE_INTERRUPT_ENABLED = True
        self.assertFalse(self.send())
        first_id = engine._vtc_candidate_id
        self.assertFalse(self.send('John 3:17'))
        self.assertTrue(any(e['candidate_id'] == first_id for e in self.events('CANCELLED')))
        candidate_id = engine._vtc_candidate_id
        engine.check_vtc('ignored', self.ctrl)
        self.join_workers()
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['candidate_id'], candidate_id)
        self.assertIsNone(engine._vtc_pending_ref)
        self.send('John 3:18')
        engine._vtc_expire('John 3:18', engine._vtc_candidate_id)
        self.assertTrue(self.events('EXPIRED'))

    def test_vtc_fetch_failure_preserves_existing_fallback(self):
        engine.VERSE_INTERRUPT_ENABLED = True
        with patch.object(engine, 'fetch_verse_text', return_value=None):
            self.assertTrue(self.send())
        self.assertTrue(self.events('ERROR'))
        self.assertTrue(self.events('COMMAND_ACCEPTED'))

    def test_local_only_queue_and_vtc_can_match(self):
        engine.groq_client = engine.cerebras_client = None
        with patch.object(engine, '_local_llm_active_for', return_value=True):
            self.queue()
            engine.check_verse_queue('ignored', self.ctrl)
            self.join_workers()
            self.assertTrue(self.events('COMMAND_ACCEPTED'))
            engine.VERSE_INTERRUPT_ENABLED = True
            self.send('John 3:18')
            engine.check_vtc('ignored', self.ctrl)
            self.join_workers()
            self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:18')

    def test_delivery_diagnostics_are_bounded_and_copied(self):
        for index in range(350):
            engine._delivery_event(str(index), 'John 3:16', 'PARSER', 'primary', 'test', 'SUPPRESSED', 'Test')
        snapshot = engine.get_delivery_events()
        self.assertEqual(len(snapshot), 300)
        snapshot[0]['reason'] = 'tampered'
        self.assertEqual(engine.get_delivery_events()[0]['reason'], 'Test')

    def test_structured_delivery_decisions_reach_session_log_without_transcript_text(self):
        previous_text = engine.session_log_stream.getvalue()
        previous_disabled = engine.logger.disabled
        try:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.logger.disabled = False
            engine._delivery_event(
                'log-test-1', 'John 3:16', 'FAST-PATH', 'primary',
                'candidate', 'DETECTED', 'Reference candidate produced for delivery',
                matched_evidence='validated_full_reference', normalized_reference='John 3:16',
            )
            logged = engine.session_log_stream.getvalue()
            self.assertIn('VERSE_DELIVERY ', logged)
            self.assertIn('"candidate_id": "log-test-1"', logged)
            self.assertIn('"normalized_reference": "John 3:16"', logged)
            parser_candidate_id = engine._delivery_candidate('john 03:016', 'PARSER', 'primary')
            parser_candidate = next(row for row in engine.get_delivery_events()
                                    if row['candidate_id'] == parser_candidate_id)
            self.assertEqual(parser_candidate['normalized_reference'], 'John 3:16')
            self.assertEqual(parser_candidate['matched_evidence'], 'parser_returned_candidate')
            self.assertIn('"normalized_reference": "John 3:16"', engine.session_log_stream.getvalue())
            transcript_token = engine.ACTIVE_TRANSCRIPT_ID.set('transcript-log-test')
            try:
                engine._session_decision('scripture_read_lock', 'ENTERED',
                                         'Reading-intent phrase detected', source='SCRIPTURE-READ')
            finally:
                engine.ACTIVE_TRANSCRIPT_ID.reset(transcript_token)
            session_log = engine.session_log_stream.getvalue()
            self.assertIn('SESSION_DECISION ', session_log)
            self.assertIn('"transcript_id": "transcript-log-test"', session_log)
            class LiveLog:
                def __init__(self): self.lines = []
                def append(self, line): self.lines.append(line)
            live = LiveLog()
            handler = engine._DiscordLogHandler(live)
            record = logging.LogRecord('test', logging.INFO, __file__, 1,
                                       'SESSION_DECISION structured evidence', (), None)
            record.vv_decision_event = True
            with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'):
                handler.emit(record)
            self.assertEqual(live.lines, ['DECISION SESSION_DECISION structured evidence'])
            transcript_record = logging.LogRecord(
                'test', logging.INFO, __file__, 1,
                '📝 recognized private speech', (), None,
            )
            transcript_record.vv_transcript = True
            with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'):
                handler.emit(transcript_record)
            self.assertEqual(len(live.lines), 1)  # transcript sharing is off by default
            with patch.object(engine, 'DISCORD_LOG_INCLUDE_TRANSCRIPTS', True):
                transcript_record.vv_transcript_event = True
                handler.emit(transcript_record)
            self.assertEqual(live.lines[-1], 'TRANSCRIPT 📝 recognized private speech')
            freeform_record = logging.LogRecord(
                'test', logging.ERROR, __file__, 1,
                'provider output api_key=private-value', (), None,
            )
            with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'):
                handler.emit(freeform_record)
            self.assertEqual(len(live.lines), 2)
            self.assertNotIn('raw transcript', logged)
        finally:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.session_log_stream.write(previous_text)
            engine.session_log_stream.seek(0, 2)
            engine.logger.disabled = previous_disabled

    def test_discord_transcript_events_require_opt_in_and_keep_both_stream_metadata(self):
        previous_text = engine.session_log_stream.getvalue()
        previous_enabled = engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS
        previous_disabled = engine.logger.disabled
        try:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.logger.disabled = False
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = False
            engine._log_final_transcript_event('ordinary Malayalam speech', False, 'tx-primary')
            self.assertNotIn('SESSION_TRANSCRIPT', engine.session_log_stream.getvalue())

            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = True
            engine._log_final_transcript_event('സാധാരണ വാക്കുകൾ', False, 'tx-primary')
            engine._log_final_transcript_event('ordinary English speech', True, 'tx-secondary')
            logged = engine.session_log_stream.getvalue()
            self.assertEqual(logged.count('SESSION_TRANSCRIPT '), 2)
            self.assertIn('"transcript_id": "tx-primary"', logged)
            self.assertIn('"transcript_id": "tx-secondary"', logged)
            self.assertIn('"stream": "primary"', logged)
            self.assertIn('"stream": "secondary"', logged)
            self.assertIn('"text": "സാധാരണ വാക്കുകൾ"', logged)
            decision_only = engine._structured_discord_session_log(logged)
            shared = engine._structured_discord_session_log(logged, include_transcripts=True)
            self.assertNotIn('SESSION_TRANSCRIPT', decision_only)
            self.assertEqual(shared.count('SESSION_TRANSCRIPT '), 2)
        finally:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.session_log_stream.write(previous_text)
            engine.session_log_stream.seek(0, 2)
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = previous_enabled
            engine.logger.disabled = previous_disabled

    def test_final_stt_handlers_log_only_final_text_for_each_stream(self):
        previous_text = engine.session_log_stream.getvalue()
        previous_enabled = engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS
        previous_primary = engine.PRIMARY_LANGUAGE
        previous_secondary = engine.SECONDARY_LANGUAGE
        previous_disabled = engine.logger.disabled
        try:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.logger.disabled = False
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = True
            engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
            with patch.object(engine, '_observer_emit', side_effect=[None, 'primary-final', 'secondary-final']), \
                    patch.object(engine, 'check_verse_queue'), \
                    patch.object(engine, '_drop_if_degenerate', return_value=False), \
                    patch.object(engine, '_process_transcript_blob'):
                primary = engine.create_transcript_handler(self.ctrl, False, 'PRI-TEST', None)
                secondary = engine.create_transcript_handler(self.ctrl, True, 'SEC-TEST', None)
                primary('മലയാളം words', False, {})
                primary('മലയാളം final words', True, {})
                secondary('English final words', True, {})
            logged = engine._structured_discord_session_log(
                engine.session_log_stream.getvalue(), include_transcripts=True)
            self.assertEqual(logged.count('SESSION_TRANSCRIPT '), 2)
            self.assertIn('"transcript_id": "primary-final"', logged)
            self.assertIn('"transcript_id": "secondary-final"', logged)
            self.assertIn('"language": "ml"', logged)
            self.assertIn('"language": "en"', logged)
            self.assertIn('മലയാളം final words', logged)
            self.assertNotIn('മലയാളം words"', logged)
        finally:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.session_log_stream.write(previous_text)
            engine.session_log_stream.seek(0, 2)
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = previous_enabled
            engine.PRIMARY_LANGUAGE = previous_primary
            engine.SECONDARY_LANGUAGE = previous_secondary
            engine.logger.disabled = previous_disabled

    def test_discord_live_log_retains_bounded_pages(self):
        live = object.__new__(engine._DiscordLiveLog)
        live._msg_id = None
        live._page_ids = []
        live._page_content = ''
        live._transcript_epoch = 0
        live._worker_generation = 1
        live._lock = threading.Lock()
        live._lines = []
        live.MAX_CHARS = 100
        response_id = iter(f'page-{i}' for i in range(20))
        def created(*args, **kwargs):
            response = Mock(status_code=200)
            response.json.return_value = {'id': next(response_id)}
            return response
        posted = []
        def capture(*args, **kwargs):
            posted.append(kwargs['json']['content'])
            return created(*args, **kwargs)
        with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'), \
                patch.object(engine.requests, 'post', side_effect=capture), \
                patch.object(engine.requests, 'patch', return_value=Mock(status_code=200)):
            live._publish_lines(['A' * 90, 'B' * 90])
        self.assertGreaterEqual(len(live._page_ids), 2)
        self.assertTrue(any('A' * 20 in page for page in posted))
        self.assertTrue(any('B' * 20 in page for page in posted))
        self.assertTrue(all(len(page) <= live.MAX_CHARS for page in posted))

    def test_discord_log_split_preserves_utf8_and_consent_revocation_drops_pending_transcripts(self):
        data = ('മലയാളം🙂English\n' * 20).encode('utf-8')
        parts = engine._DiscordLiveLog._split_utf8(data, 23)
        self.assertEqual(b''.join(parts), data)
        self.assertTrue(all(len(part) <= 23 for part in parts))

        live = object.__new__(engine._DiscordLiveLog)
        live._lock = threading.Lock()
        live._lines = ['DECISION retained', 'TRANSCRIPT private text']
        live._dirty = True
        live._page_ids = []
        live._msg_id = None
        live._page_content = ''
        live._transcript_epoch = 0
        live._worker_generation = 1
        with patch.object(engine.threading, 'Thread') as thread:
            live.revoke_transcript_sharing()
        self.assertEqual(live._lines, ['DECISION retained'])
        thread.assert_called_once()

    def test_discord_log_retries_rate_limits_without_blocking_capture(self):
        limited = Mock(status_code=429, headers={'Retry-After': '2'})
        accepted = Mock(status_code=204)
        with patch.object(engine.time, 'sleep') as sleep, \
                patch.object(engine.requests, 'post', side_effect=[limited, accepted]) as post:
            result = engine._DiscordLiveLog._request_with_retry(
                engine.requests.post, 'configured', json={'content': 'structured'})
        self.assertIs(result, accepted)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(2.0)

    def test_discord_stop_snapshots_log_and_returns_before_webhook_io(self):
        live = object.__new__(engine._DiscordLiveLog)
        live._stop_evt = threading.Event()
        with patch.object(engine.session_log_stream, 'getvalue', return_value='snapshot'), \
                patch.object(live, '_url', return_value='configured'), \
                patch.object(engine.threading, 'Thread') as worker:
            live.stop()
        worker.assert_called_once()
        self.assertEqual(worker.call_args.kwargs['args'], ('snapshot', 'configured', engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS))
        worker.return_value.start.assert_called_once_with()

    def test_discord_live_worker_discards_stale_session_batch_after_restart(self):
        live = object.__new__(engine._DiscordLiveLog)
        live._worker_generation = 2
        live._transcript_epoch = 0
        live._page_content = ''
        live._page_ids = []
        live._msg_id = None
        live._lock = threading.Lock()
        live._lines = []
        live.MAX_CHARS = 1900
        with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'), \
                patch.object(engine.requests, 'post') as post:
            live._publish_lines(['DECISION from stale session'], generation=1)
        post.assert_not_called()
        self.assertEqual(live._page_ids, [])

    def test_discord_session_file_contains_structured_decisions_only(self):
        previous_text = engine.session_log_stream.getvalue()
        previous_disabled = engine.logger.disabled
        try:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.logger.disabled = False
            engine.logger.info('📝 private transcript that must not be uploaded',
                               extra={'vv_transcript': True})
            engine._delivery_event(
                'upload-test-1', 'John 3:16', 'FAST-PATH', 'primary',
                'candidate', 'DETECTED', 'Validated reference',
                matched_evidence='validated_full_reference',
                normalized_reference='John 3:16',
            )
            engine._session_decision(
                'scripture_read_lock', 'ENTERED', 'Reading-intent phrase detected',
                source='SCRIPTURE-READ', ref='John 3',
            )
            engine.logger.info('settings api_key=private-value')

            live_log = object.__new__(engine._DiscordLiveLog)
            live_log._close_message = ''
            with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'), \
                    patch.object(engine.requests, 'post') as post:
                post.return_value = Mock(status_code=204)
                live_log._upload_log_file()

            self.assertEqual(post.call_count, 1)
            uploaded = post.call_args.kwargs['files']['file'][1].decode('utf-8')
            self.assertIn('VERSE_DELIVERY ', uploaded)
            self.assertIn('SESSION_DECISION ', uploaded)
            self.assertIn('John 3:16', uploaded)
            self.assertNotIn('private transcript', uploaded)
            self.assertNotIn('api_key', uploaded)
            self.assertNotIn('private-value', uploaded)
        finally:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.session_log_stream.write(previous_text)
            engine.session_log_stream.seek(0, 2)
            engine.logger.disabled = previous_disabled

    def test_discord_session_file_includes_final_speech_only_with_explicit_opt_in(self):
        previous_text = engine.session_log_stream.getvalue()
        previous_enabled = engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS
        previous_disabled = engine.logger.disabled
        try:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.logger.disabled = False
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = True
            engine._log_final_transcript_event('ordinary words with no verse match', False, 'final-tx')
            live_log = object.__new__(engine._DiscordLiveLog)
            live_log._close_message = ''
            success = Mock(status_code=204)
            with patch.object(engine, 'DISCORD_LOG_WEBHOOK_URL', 'configured'), \
                    patch.object(engine.requests, 'post', return_value=success) as post:
                live_log._upload_log_file(engine.session_log_stream.getvalue(), 'configured', True)
            uploaded = post.call_args.kwargs['files']['file'][1].decode('utf-8')
            self.assertIn('SESSION_TRANSCRIPT ', uploaded)
            self.assertIn('ordinary words with no verse match', uploaded)
            self.assertNotIn('SESSION_TRANSCRIPT ', engine._structured_discord_session_log(uploaded))
        finally:
            engine.session_log_stream.seek(0)
            engine.session_log_stream.truncate(0)
            engine.session_log_stream.write(previous_text)
            engine.session_log_stream.seek(0, 2)
            engine.DISCORD_LOG_INCLUDE_TRANSCRIPTS = previous_enabled
            engine.logger.disabled = previous_disabled

    def test_normalized_references_share_dedup_state(self):
        self.assertTrue(self.send(' john 03:016 '))
        self.assertFalse(self.send('John 3:16'))
        self.assertEqual(len(self.events('COMMAND_ACCEPTED')), 1)

    def test_scripture_progression_only_after_command_acceptance(self):
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = 'John', '3'
        engine._sr_expected_verse = 16
        engine.WORSHIP_MODE = True
        self.assertFalse(self.send())
        self.assertEqual(engine._sr_expected_verse, 16)
        engine.WORSHIP_MODE = False
        self.assertTrue(self.send())
        self.assertEqual(engine._sr_expected_verse, 17)

    def test_scripture_read_allows_explicit_same_chapter_backreference(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = '1 Kings', '17'
        engine._sr_expected_verse = 24
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'
        engine._last_presented_verse_num = 24
        engine._last_presented_verse_book_chap = '1 Kings 17'

        engine.detect_verse_hybrid('Verse eight please.', self.ctrl, confidence=1.0, parser=engine.parse_eng)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], '1 Kings 17:8')
        self.assertEqual(engine._sr_expected_verse, 9)

        engine._sr_expected_verse = 24
        engine._delivery_events.clear()
        self.ctrl.driver.reset_mock()
        engine.deliver_verse('1 Kings 17:8', self.ctrl, confidence=1.0, source='CONTEXTUAL')
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'SCRIPTURE_READ_MODE')
        self.ctrl.driver.execute_script.assert_not_called()
        engine.SCRIPTURE_READ_MODE = False

    def test_explicit_verse_of_chapter_uses_spoken_chapter_during_scripture_read(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = '1 Kings', '17'
        engine._sr_expected_verse = 24
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'

        engine.detect_verse_hybrid('Verse eight of chapter seventeen.', self.ctrl,
                                   confidence=1.0, parser=engine.parse_eng)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], '1 Kings 17:8')
        engine.SCRIPTURE_READ_MODE = False

    def test_scripture_read_allows_validated_new_passage_only_after_acceptance(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = '1 Kings', '17'
        engine._sr_expected_verse = 24

        engine.WORSHIP_MODE = True
        engine._detect_explicit_reference('Luke chapter four verse twenty five.', self.ctrl,
                                          parser=engine.parse_eng)
        self.assertTrue(engine.SCRIPTURE_READ_MODE)
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

        engine.WORSHIP_MODE = False
        engine._detect_explicit_reference('Luke chapter four verse twenty five.', self.ctrl,
                                          parser=engine.parse_eng)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Luke 4:25')
        self.assertFalse(engine.SCRIPTURE_READ_MODE)
        engine.WORSHIP_MODE = False

    def test_scripture_read_does_not_exit_on_hypothetical_preaching(self):
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = '1 Kings', '17'
        engine._sr_expected_verse = 24

        engine._scripture_read_check_entry_exit(
            'If God gave you a dream that you are going to preach in French, what should you do?'
        )
        self.assertTrue(engine.SCRIPTURE_READ_MODE)

        engine._scripture_read_check_entry_exit('We are going to preach now.')
        self.assertFalse(engine.SCRIPTURE_READ_MODE)

    def test_intentional_manual_send_overrides_only_scripture_read_gate(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = 'John', '3'
        engine._sr_expected_verse = 24

        engine.WORSHIP_MODE = True
        self.assertFalse(engine.deliver_verse(
            'John 3:8', self.ctrl, source='DESKTOP-MANUAL',
            scripture_read_manual_override=True,
        ))
        self.assertTrue(engine.SCRIPTURE_READ_MODE)

        engine.WORSHIP_MODE = False
        with patch.object(engine, '_in_system_quarantine', return_value=True):
            self.assertFalse(engine.deliver_verse(
                'John 3:8', self.ctrl, source='DESKTOP-MANUAL',
                scripture_read_manual_override=True,
            ))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

        self.assertTrue(engine.deliver_verse(
            'John 3:8', self.ctrl, source='DESKTOP-MANUAL',
            scripture_read_manual_override=True,
        ))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:8')
        self.assertTrue(engine.SCRIPTURE_READ_MODE)
        self.assertEqual(engine._sr_expected_verse, 9)

    def test_scripture_and_quarantine_guards_are_reported(self):
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = 'Romans', '8'
        engine._sr_expected_verse = 1
        self.assertFalse(self.send())
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'SCRIPTURE_READ_MODE')
        engine.SCRIPTURE_READ_MODE = False
        with patch.object(engine, '_in_system_quarantine', return_value=True):
            self.assertFalse(engine.deliver_verse('John 3:16', self.ctrl, source='CONTEXTUAL'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['guard'], 'CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS')

    def test_sdk_callback_stream_and_exception_boundary(self):
        for factory in (engine.create_transcript_handler, engine.create_sarvam_transcript_handler):
            with self.subTest(factory=factory.__name__):
                seen = []
                def process(*_, **__):
                    seen.append(engine._safe_stream_role())
                    raise RuntimeError('private transcript')
                callback = factory(self.ctrl, True, '[SEC-TEST]', engine.parse_eng)
                with patch.object(engine, '_process_transcript_blob', side_effect=process), patch.object(engine, 'translate_to_english', return_value='Isolated text'):
                    with self.assertRaises(RuntimeError):
                        callback('Isolated text', True)
                self.assertEqual(seen, ['secondary'])
                self.assertIsNone(engine._safe_stream_role())
                self.assertEqual(self.events('ERROR')[-1]['stream'], 'secondary')
                self.assertNotIn('private transcript', str(self.events()))

    def test_onwards_failure_does_not_advance(self):
        engine.onwards_active = True
        engine.onwards_verse = 16
        engine.onwards_target_ref = 'John 3:17'
        engine.onwards_target_text = 'Isolated words'
        engine.onwards_trigger = 'isolated words'
        engine._onwards_last_check_time = 0
        engine._onwards_semantic_in_flight = False
        self.ctrl.driver = None
        self.ctrl.connect = Mock(return_value=False)
        with patch.object(engine, '_reset_onwards_timer') as timer, patch.object(engine, '_fetch_next_onwards') as fetch:
            self.assertFalse(engine._check_onwards_advance('isolated words', self.ctrl))
            self.assertEqual(engine.onwards_verse, 16)
            timer.assert_not_called()
            fetch.assert_not_called()
        engine.onwards_active = False

    def test_onwards_auto_starts_only_after_eligible_accepted_delivery(self):
        starts = []
        original = engine._start_onwards
        try:
            engine._start_onwards = lambda book, chapter, verse, **kwargs: starts.append((book, chapter, verse))
            engine.ONWARDS_MODE = 'auto'
            engine.verse_queue.clear()
            engine._queue_fetching.clear()
            engine.full_sermon_transcript = 'fresh base'
            engine.full_sermon_transcript_secondary = ''
            engine._on_verse_accepted('John 3:16', 'FAST-PATH', 'primary', self.ctrl)
            self.assertEqual(starts, [('John', '3', '16')])
            starts.clear()
            engine._on_verse_accepted('John 3:17', 'DESKTOP-MANUAL', 'primary', self.ctrl)
            engine.ONWARDS_MODE = 'explicit'
            engine._on_verse_accepted('John 3:18', 'FAST-PATH', 'primary', self.ctrl)
            self.assertEqual(starts, [])
        finally:
            engine._start_onwards = original

    def test_onwards_auto_restarts_keep_session_request_and_advance_budgets(self):
        engine.ONWARDS_MODE = 'auto'
        engine._onwards_total_requests = 23
        engine._onwards_accepted_count = 7
        engine._onwards_request_times = [10.0, 20.0]
        engine.verse_queue.clear()
        engine._queue_fetching.clear()

        with patch.object(engine, '_reset_onwards_timer'), \
                patch.object(engine.threading, 'Thread') as worker:
            self.assertIsNone(engine._on_verse_accepted(
                'John 3:20', 'PARSER', 'primary', self.ctrl,
            ))

        self.assertEqual(engine._onwards_total_requests, 23)
        self.assertEqual(engine._onwards_accepted_count, 7)
        self.assertEqual(engine._onwards_request_times, [10.0, 20.0])
        worker.assert_called_once()

    def test_onwards_unready_freepi_is_skipped_without_request_or_budget_charge(self):
        old_provider = engine.ONWARDS_PROVIDER
        old_probe = engine.ONWARDS_FREEPI_PROBE_OK
        self.addCleanup(setattr, engine, 'ONWARDS_PROVIDER', old_provider)
        self.addCleanup(setattr, engine, 'ONWARDS_FREEPI_PROBE_OK', old_probe)
        engine.ONWARDS_PROVIDER = 'freepi'
        engine.ONWARDS_FREEPI_PROBE_OK = False
        engine.ONWARDS_TRANSCRIPT_PREFERENCE = 'either'
        engine.ONWARDS_INTERVAL = 1
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets = {'primary': 0, 'secondary': 0}
        engine.full_sermon_transcript = 'fresh synthetic reading words'
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        engine._onwards_total_requests = 3
        request_time = engine.time.time()
        engine._onwards_request_times = [request_time - 10, request_time - 20, request_time - 30]

        with patch.object(engine, '_model_decision_event') as model_event, \
                patch.object(engine, '_onwards_model_result') as model:
            self.assertFalse(engine._check_onwards_advance(
                'fresh synthetic reading words', self.ctrl, stream='primary',
            ))

        model.assert_not_called()
        self.assertFalse(engine._onwards_semantic_in_flight)
        self.assertEqual(engine._onwards_total_requests, 3)
        self.assertEqual(engine._onwards_request_times,
                         [request_time - 10, request_time - 20, request_time - 30])
        model_event.assert_called_once()
        self.assertEqual(model_event.call_args.args[0], 'SKIPPED')

    def test_onwards_readiness_closed_after_reservation_releases_request_slot(self):
        names = ('ONWARDS_PROVIDER', 'ONWARDS_FREEPI_TERMS_REVIEWED',
                 'ONWARDS_FREEPI_EXTERNAL_CONSENT', 'ONWARDS_FREEPI_USE_BASIS',
                 'ONWARDS_FREEPI_AUTHORIZATION_REF', 'ONWARDS_FREEPI_API_KEY',
                 'ONWARDS_FREEPI_PROBE_OK')
        old = {name: getattr(engine, name) for name in names}
        self.addCleanup(lambda: [setattr(engine, name, value) for name, value in old.items()])
        engine.ONWARDS_PROVIDER = 'freepi'
        engine.ONWARDS_FREEPI_TERMS_REVIEWED = True
        engine.ONWARDS_FREEPI_EXTERNAL_CONSENT = True
        engine.ONWARDS_FREEPI_USE_BASIS = 'personal'
        engine.ONWARDS_FREEPI_AUTHORIZATION_REF = ''
        engine.ONWARDS_FREEPI_API_KEY = 'synthetic-test-key'
        engine.ONWARDS_FREEPI_PROBE_OK = True
        engine.ONWARDS_TRANSCRIPT_PREFERENCE = 'either'
        engine.ONWARDS_INTERVAL = 1
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets = {'primary': 0, 'secondary': 0}
        engine.full_sermon_transcript = 'fresh synthetic reading words'
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        engine._onwards_total_requests = 3
        request_time = engine.time.time()
        request_times = [request_time - 10, request_time - 20, request_time - 30]
        engine._onwards_request_times = list(request_times)

        with patch.object(engine, '_model_decision_event') as model_event, \
                patch.object(engine, '_onwards_model_result',
                             side_effect=engine._OnwardsProviderNotReady('No dispatch; probe changed')):
            engine._check_onwards_advance('fresh synthetic reading words', self.ctrl, stream='primary')
            self.join_workers()

        self.assertEqual(engine._onwards_total_requests, 3)
        self.assertEqual(engine._onwards_request_times, request_times)
        self.assertEqual([call.args[0] for call in model_event.call_args_list], ['SKIPPED'])

    def test_onwards_stops_at_known_chapter_end_without_fetching_next_chapter(self):
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = '1 Kings', '17', 24
        with patch.object(engine, '_session_decision') as decision, \
                patch.object(engine, '_stop_onwards') as stop, \
                patch.object(engine, 'fetch_verse_text') as fetch:
            engine._fetch_next_onwards(self.ctrl)

        fetch.assert_not_called()
        stop.assert_called_once_with()
        self.assertEqual(decision.call_args.args[:2], ('onwards', 'LIMIT_REACHED'))
        self.assertEqual(decision.call_args.kwargs['ref'], '1 Kings 17:24')
        self.assertEqual(decision.call_args.kwargs['next_reference'], '1 Kings 17:25')

    def test_onwards_fetches_next_verse_before_known_chapter_end(self):
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = '1 Kings', '17', 23
        with patch.object(engine, 'fetch_verse_text', return_value='synthetic next verse text') as fetch, \
                patch.object(engine, '_drain_onwards_pending'):
            engine._fetch_next_onwards(self.ctrl)

        fetch.assert_called_once_with('1 Kings 17:24')
        self.assertEqual(engine.onwards_target_ref, '1 Kings 17:24')

    def test_onwards_unknown_chapter_size_does_not_guess_boundary(self):
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'Unknown Book', '1', 99
        with patch.object(engine, 'fetch_verse_text', return_value='synthetic next verse text') as fetch, \
                patch.object(engine, '_drain_onwards_pending'):
            engine._fetch_next_onwards(self.ctrl)

        fetch.assert_called_once_with('Unknown Book 1:100')

    def test_onwards_acceptance_consumes_both_streams_before_next_verse(self):
        engine.onwards_active = True
        engine.onwards_verse = 16
        engine.onwards_target_ref = 'John 3:17'
        engine.full_sermon_transcript = 'primary consumed tail'
        engine.full_sermon_transcript_secondary = 'english consumed tail'
        engine._onwards_stream_offsets = {'primary': 0, 'secondary': 0}
        with patch.object(engine, '_reset_onwards_timer'), patch.object(engine, '_fetch_next_onwards'):
            engine._on_verse_accepted('John 3:17', 'ONWARDS', 'secondary', self.ctrl)
        self.assertEqual(engine._onwards_stream_offsets,
                         {'primary': len(engine.full_sermon_transcript),
                          'secondary': len(engine.full_sermon_transcript_secondary)})

    def test_accepted_browser_command_starts_auto_monitor_after_guards(self):
        starts = []
        engine.ONWARDS_MODE = 'auto'
        original = engine._start_onwards
        try:
            engine._start_onwards = lambda book, chapter, verse, **kwargs: starts.append((book, chapter, verse))
            self.assertTrue(self.ctrl.send_verse('John 3:16', source='FAST-PATH'))
            self.assertEqual(starts, [('John', '3', '16')])
            engine.WORSHIP_MODE = True
            self.assertFalse(self.ctrl.send_verse('John 3:17', source='FAST-PATH'))
            self.assertEqual(len(starts), 1)
        finally:
            engine._start_onwards = original

    def test_onwards_strict_next_result_sends_only_immediate_next_verse(self):
        done = threading.Event()
        sent = []
        ctrl = Mock()
        ctrl.send_verse.side_effect = lambda ref, **kwargs: (sent.append(ref), done.set(), True)[-1]
        engine.ONWARDS_MODE = 'auto'
        engine.ONWARDS_INTERVAL = 1
        engine.ONWARDS_MAX_REQUESTS = 100
        engine.ONWARDS_REQUESTS_PER_MINUTE = 60
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets['primary'] = max(0, len(engine.full_sermon_transcript) - 60)
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        with patch.object(engine, 'fetch_verse_text', return_value='Current verse text'), \
             patch.object(engine, '_onwards_model_result', return_value={'decision': 'NEXT', 'confidence': .99, 'evidence': 'current fresh words'}), \
             patch.object(engine, '_reset_onwards_timer'):
            engine.full_sermon_transcript += ' current fresh words'
            self.assertEqual(engine._onwards_stream_excerpt('primary'), 'current fresh words')
            engine._check_onwards_advance('current fresh words', ctrl)
            self.assertTrue(done.wait(2), f'continuation worker did not send: calls={ctrl.send_verse.call_args_list}, events={engine.get_delivery_events()[-4:]}')
        self.assertEqual(sent, ['John 3:17'])

    def test_onwards_commentary_suspends_and_range_queue_cancels_monitor(self):
        done = threading.Event()
        ctrl = Mock()
        engine.ONWARDS_MODE = 'auto'
        engine.ONWARDS_INTERVAL = 1
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets['primary'] = len(engine.full_sermon_transcript)
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        with patch.object(engine, 'fetch_verse_text', return_value='Current verse text'), \
             patch.object(engine, '_onwards_model_result', return_value={'decision': 'COMMENTARY', 'confidence': .99, 'evidence': ''}):
            engine.full_sermon_transcript += ' the speaker explains the passage now'
            engine._check_onwards_advance('the speaker explains the passage now', ctrl)
            self.join_workers()
        self.assertFalse(engine.onwards_active)
        ctrl.send_verse.assert_not_called()
        engine.onwards_active = True
        with patch.object(engine, '_stop_onwards') as stop:
            engine.queue_verse_range('John', '3', 17, 17, ctrl)
        stop.assert_called_once()

    def test_onwards_dual_stream_candidates_queue_once_in_both_arrival_orders(self):
        engine.onwards_active = True
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_semantic_in_flight = True
        for order in (('primary', 'secondary'), ('secondary', 'primary')):
            with self.subTest(order=order):
                engine._onwards_pending_streams.clear()
                for stream in order:
                    engine._check_onwards_advance('fresh stream text', self.ctrl, stream=stream)
                    engine._check_onwards_advance('duplicate stream text', self.ctrl, stream=stream)
                self.assertEqual(engine._onwards_pending_streams, list(order))
        engine._onwards_pending_streams.clear()
        engine._onwards_semantic_in_flight = False

    def test_onwards_english_preference_holds_non_english_for_two_seconds_then_releases(self):
        timers=[]
        class Timer:
            def __init__(self, delay, callback): self.delay,self.callback=delay,callback;timers.append(self)
            def start(self): pass
            def cancel(self): pass
        engine.DUAL_STT_ENABLED=True
        engine.PRIMARY_LANGUAGE='ml';engine.SECONDARY_LANGUAGE='en'
        engine.ONWARDS_TRANSCRIPT_PREFERENCE='english_preferred'
        engine.ONWARDS_INTERVAL=1
        engine.onwards_active=True
        engine.onwards_book,engine.onwards_chapter,engine.onwards_verse='John','3',16
        engine.onwards_target_ref,engine.onwards_target_text='John 3:17','Next verse text'
        engine._onwards_generation+=1
        engine._onwards_stream_offsets={'primary':0,'secondary':0}
        engine.full_sermon_transcript='fresh Malayalam speech'
        engine.full_sermon_transcript_secondary=''
        engine._onwards_last_check_time=0;engine._onwards_last_excerpt=''
        engine._onwards_semantic_in_flight=False
        called=threading.Event()
        def classify(*args, **kwargs): called.set();return {'decision':'CURRENT','confidence':.95,'evidence':''}
        with patch.object(engine.threading,'Timer',Timer), \
             patch.object(engine,'fetch_verse_text',return_value='Current verse text'), \
             patch.object(engine,'_onwards_model_result',side_effect=classify) as model:
            engine._check_onwards_advance('fresh Malayalam speech',self.ctrl,stream='primary')
            self.assertEqual(len(timers),1);self.assertEqual(timers[0].delay,2.0)
            self.assertFalse(engine._onwards_semantic_in_flight)
            engine.full_sermon_transcript_secondary='fresh English speech'
            engine._check_onwards_advance('fresh English speech',self.ctrl,stream='secondary')
            self.assertTrue(called.wait(2));self.join_workers()
            self.assertEqual(model.call_count,1)
            engine._onwards_last_check_time=-100
            timers[0].callback()
            self.join_workers()
            self.assertEqual(model.call_count,2)

    def test_onwards_delivery_keeps_verse_interrupt_guard(self):
        queued = threading.Event()
        ctrl = Mock()
        engine.VERSE_INTERRUPT_ENABLED = True
        engine.ONWARDS_MODE = 'auto'
        engine.ONWARDS_INTERVAL = 1
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets['primary'] = len(engine.full_sermon_transcript)
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        with patch.object(engine, 'fetch_verse_text', return_value='Current verse text'), \
             patch.object(engine, '_onwards_model_result', return_value={'decision': 'NEXT', 'confidence': .99, 'evidence': 'current fresh words'}), \
             patch.object(engine, '_start_vtc', side_effect=lambda *args, **kwargs: queued.set() or False):
            engine.full_sermon_transcript += ' current fresh words'
            engine._check_onwards_advance('current fresh words', ctrl)
            self.assertTrue(queued.wait(2), 'guarded verse interrupt was not used')
        ctrl.send_verse.assert_not_called()

    def test_onwards_stale_model_result_is_discarded_after_stop(self):
        started, release = threading.Event(), threading.Event()
        ctrl = Mock()
        engine.ONWARDS_MODE = 'auto'
        engine.ONWARDS_INTERVAL = 1
        engine.ONWARDS_MAX_REQUESTS = 100
        engine.ONWARDS_REQUESTS_PER_MINUTE = 60
        engine.onwards_active = True
        engine.onwards_book, engine.onwards_chapter, engine.onwards_verse = 'John', '3', 16
        engine.onwards_target_ref, engine.onwards_target_text = 'John 3:17', 'Next verse text'
        engine._onwards_generation += 1
        engine._onwards_stream_offsets['primary'] = max(0, len(engine.full_sermon_transcript) - 60)
        engine._onwards_last_check_time = 0
        engine._onwards_last_excerpt = ''
        engine._onwards_semantic_in_flight = False
        def classify(*args, **kwargs):
            started.set()
            release.wait(2)
            return {'decision': 'NEXT', 'confidence': .99, 'evidence': 'current fresh words'}
        with patch.object(engine, 'fetch_verse_text', return_value='Current verse text'), \
             patch.object(engine, '_onwards_model_result', side_effect=classify):
            engine.full_sermon_transcript += ' current fresh words'
            engine._check_onwards_advance('current fresh words', ctrl)
            self.assertTrue(started.wait(2))
            engine._stop_onwards()
            release.set()
            self.join_workers()
        ctrl.send_verse.assert_not_called()

    def test_version_and_legacy_selector_paths_with_fake_selenium(self):
        import sys
        from types import ModuleType, SimpleNamespace
        # Exercise the actual connect implementation and actual version detector.
        module_names = ('selenium', 'selenium.webdriver', 'selenium.webdriver.chrome',
                        'selenium.webdriver.chrome.service', 'selenium.webdriver.common',
                        'selenium.webdriver.common.by', 'selenium.webdriver.support',
                        'selenium.webdriver.support.ui', 'selenium.webdriver.support.expected_conditions',
                        'webdriver_manager', 'webdriver_manager.chrome')
        modules = {name: ModuleType(name) for name in module_names}
        for name, module in modules.items():
            if '.' in name:
                parent, attr = name.rsplit('.', 1)
                setattr(modules[parent], attr, module)
        modules['selenium.webdriver.chrome.service'].Service = Mock()
        modules['selenium.webdriver.common.by'].By = SimpleNamespace(ID='id', XPATH='xpath', TAG_NAME='tag')
        modules['selenium.webdriver.support.expected_conditions'].presence_of_element_located = lambda selector: selector
        modules['webdriver_manager.chrome'].ChromeDriverManager = Mock(side_effect=AssertionError('No downloads'))
        webdriver = modules['selenium.webdriver']
        webdriver.ChromeOptions = Mock()
        for version, legacy in ((10, False), (11, False), (11, True)):
            with self.subTest(version=version, legacy=legacy):
                driver = Mock()
                driver.title = f'VerseVIEW Remote {version}.0.0'
                driver.find_elements.return_value = [object()] if version == 11 else []
                input_id = 'remote_bibleRefID' if legacy else 'remotebibleRefID'
                button_id = 'remote_bible_present' if legacy else 'remotebiblepresent'
                controls = {input_id: object(), button_id: object()}
                def find(by, selector):
                    if selector not in controls:
                        raise LookupError(selector)
                    return controls[selector]
                driver.find_element.side_effect = find
                webdriver.Chrome = Mock(return_value=driver)
                wait = Mock()
                wait.until.side_effect = lambda selector: find(*selector)
                modules['selenium.webdriver.support.ui'].WebDriverWait = Mock(return_value=wait)
                with patch.dict(sys.modules, modules), patch.object(engine._glob, 'glob', return_value=['isolated-driver']), patch.object(engine.os.path, 'getmtime', return_value=0):
                    self.assertTrue(REAL_CONNECT(self.ctrl))
                self.assertEqual(self.ctrl.vv_version, f'verseview{version}')
                self.assertIs(self.ctrl.box, controls[input_id])
                self.assertIs(self.ctrl.btn, controls[button_id])
                self.ctrl.history.clear()
                self.ctrl.last_sent = None
                self.assertTrue(self.send())
                driver.execute_script.assert_any_call('arguments[0].click();', controls[button_id])


    def test_transcript_to_browser_preserves_candidate_identity(self):
        engine.PRIMARY_PARSER = engine.parse_eng
        handler = engine.create_transcript_handler(self.ctrl, True, '[SEC-TEST]', engine.parse_eng)
        handler('John 3:16', True)
        accepted = self.events('COMMAND_ACCEPTED')[-1]
        self.assertEqual(accepted['source'], 'FAST-PATH')
        self.assertEqual(accepted['stream'], 'secondary')
        self.assertEqual(len({event['candidate_id'] for event in self.events()}), 1)

    def test_observer_keeps_raw_sarvam_text_when_translation_raises(self):
        handler = engine.create_sarvam_transcript_handler(self.ctrl, True, '[SEC-TEST]', engine.parse_ml)
        with patch.object(engine, '_observer_emit') as observe, patch.object(
                engine, 'translate_to_english', side_effect=RuntimeError('translation unavailable')):
            with self.assertRaises(RuntimeError):
                handler('യോഹന്നാൻ 3:16', True)
        self.assertEqual(observe.call_args_list[0].args, ('transcript',))
        self.assertEqual(observe.call_args_list[0].kwargs['stream'], 'secondary')
        self.assertEqual(observe.call_args_list[0].kwargs['text'], 'യോഹന്നാൻ 3:16')
        self.assertEqual(self.events('ERROR')[-1]['stage'], 'transcript_callback')
        self.ctrl.driver.execute_script.assert_not_called()

    def test_secondary_malayalam_uses_its_parser_and_translation(self):
        engine.PRIMARY_PARSER = engine.parse_eng
        engine.USE_SARVAM = False
        handler = engine.create_sarvam_transcript_handler(
            self.ctrl, True, '[SEC-ML]', engine.parse_ml)
        with patch.object(engine, 'translate_to_english',
                          return_value='The Gospel of John, Chapter 3, Verse 16.'):
            handler('യോഹന്നാൻ 3:16', True)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:16')
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['source'], 'FAST-PATH')

        engine._delivery_events.clear()
        engine.current_book = engine.current_chapter = engine.current_verse = None
        with patch.object(engine, 'translate_to_english',
                          return_value='The Gospel of John, Chapter 1, Verse 3.'):
            handler('യോഹന്നാന്റെ സുവിശേഷം ഒന്നാമത്തേയായ മൂന്ന്', True)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 1:3')
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['source'], 'TRANSLATION-PATH')

    def test_malayalam_reference_phrasings_and_noisy_speech(self):
        examples = {
            'യോഹന്നാൻ 1:3': 'John 1:3',
            'യോഹന്നാൻ 1 3': 'John 1:3',
            'യോഹന്നാൻ ൧:൩': 'John 1:3',
            'യോഹന്നാന്റെ സുവിശേഷം ഒന്നാം അധ്യായം മൂന്നാം വാക്യം': 'John 1:3',
            'യോഹന്നാന്റെ സുവിശേഷത്തിൽ ഒന്നാമത്തെ അധ്യായം മൂന്നാമത്തെ വാക്യം': 'John 1:3',
            'യോഹന്നാൻ അദ്ധ്യായം ഒന്ന് വാക്യം മൂന്ന്': 'John 1:3',
            'മത്തായിയുടെ സുവിശേഷം ഒന്നാം അധ്യായം മൂന്നാം വാക്യം': 'Matthew 1:3',
            'മത്തായി ഒന്നാം അധ്യായം മൂന്നാം വാക്യം': 'Matthew 1:3',
            'John chapter one verse three': 'John 1:3',
            'Matthew chapter one verse three': 'Matthew 1:3',
            'Yohanna ande suvishesham onnamadi ayyam moonu': 'John 1:3',
            'Yohannante suvishesham onnam adhyayam moonam vakyam': 'John 1:3',
            'Mathayiyude suvishesham onnam adhyayam moonnam vakyam': 'Matthew 1:3',
        }
        for speech, expected in examples.items():
            with self.subTest(speech=speech):
                self.assertIn(expected, engine.parse_ml(speech))
        noisy = 'യോഹന്നാന്റെ സുവിശേഷം ഒന്നാമത്തേയായ മൂന്ന്'
        self.assertNotIn('Matthew 3', engine.parse_ml(noisy))
        repeated = noisy + ' യോഹന്നാന്റെ സുവിശേഷം ഒന്നാം അധ്യായം മൂന്ന്'
        self.assertNotIn('3 John 1:3', engine.parse_ml(repeated))

    def test_false_positive_and_translation_guards_remain_explainable(self):
        engine.PRIMARY_PARSER = engine.parse_eng
        with patch.object(engine, '_is_book_as_person', return_value=True):
            self.assertFalse(engine._detect_explicit_reference('John 3:16', self.ctrl))
        self.assertEqual(self.events('SUPPRESSED')[-1]['stage'], 'parser_guard')
        engine.USE_SARVAM = True
        try:
            self.assertFalse(engine._detect_from_translation('John 3:16', self.ctrl))
            self.assertEqual(self.events('SUPPRESSED')[-1]['reason'], 'Translated text is too short')
        finally:
            engine.USE_SARVAM = False
        self.ctrl.driver.execute_script.assert_not_called()

    def test_multilingual_parser_outputs_still_deliver(self):
        for parser, text in ((engine.parse_eng, 'John 3:16'),
                             (engine.parse_hindi, 'यूहन्ना 3:16'),
                             (engine.parse_ml, 'യോഹന്നാൻ 3:16')):
            with self.subTest(parser=parser.__module__):
                refs = parser(text)
                self.assertEqual(refs, ['John 3:16'])
                ctrl = self.controller()
                self.assertTrue(engine.deliver_verse(refs[0], ctrl, bypass_cooldown=True, source='FAST-PATH'))
                self.assertEqual(ctrl.driver.execute_script.call_count, 2)

    def test_vtc_replaced_fetch_and_old_expiry_cannot_affect_new_candidate(self):
        entered, release = threading.Event(), threading.Event()
        def fetch(ref):
            if ref == 'John 3:16' and not release.is_set():
                entered.set()
                if not release.wait(2):
                    raise RuntimeError('test timed out')
            return 'Isolated verse'
        engine.VERSE_INTERRUPT_ENABLED = True
        with patch.object(engine, 'fetch_verse_text', side_effect=fetch):
            worker = threading.Thread(target=self.send)
            worker.start()
            self.assertTrue(entered.wait(1))
            first_id = engine._vtc_candidate_id
            self.send('John 3:17')
            release.set()
            worker.join(2)
            self.assertFalse(worker.is_alive())
        self.assertEqual(engine._vtc_pending_ref, 'John 3:17')
        self.send('John 3:16')
        engine._vtc_expire('John 3:16', first_id)
        self.assertEqual(engine._vtc_pending_ref, 'John 3:16')
        self.assertNotEqual(engine._vtc_candidate_id, first_id)

    def test_manual_pending_is_cancelled_when_controller_closes(self):
        entered, release = threading.Event(), threading.Event()
        def confirm(*_):
            entered.set()
            if not release.wait(2):
                raise RuntimeError('test timed out')
            return True
        engine.CONFIRM_CALLBACK = confirm
        real_thread = threading.Thread
        workers = []
        def make_thread(*args, **kwargs):
            worker = real_thread(*args, **kwargs)
            workers.append(worker)
            return worker
        with patch.object(engine.threading, 'Thread', side_effect=make_thread):
            engine.deliver_verse('John 3:16', self.ctrl, confidence=.5, source='PARSER')
        self.assertTrue(entered.wait(1))
        self.ctrl.cleanup()
        release.set()
        workers[0].join(2)
        self.assertFalse(workers[0].is_alive())
        self.assertTrue(self.events('CANCELLED'))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))


    def test_hybrid_parser_acceptance_and_guard_have_correlated_events(self):
        self.assertTrue(engine.detect_verse_hybrid('John 3:16', self.ctrl, parser=engine.parse_eng))
        self.assertEqual(len({event['candidate_id'] for event in self.events()}), 1)
        self.assertTrue(self.events('COMMAND_ACCEPTED'))
        engine._delivery_events.clear()
        with patch.object(engine, '_is_book_as_person', return_value=True):
            engine.detect_verse_hybrid('John 3:17', self.ctrl, parser=engine.parse_eng)
        self.assertTrue(self.events('SUPPRESSED'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['stage'], 'parser_guard')
        self.assertFalse(self.events('COMMAND_ACCEPTED'))

    def test_malayalam_explicit_book_without_colon_reaches_delivery(self):
        phrase = 'എന്തുണ്ട് വിശേഷം? എന്തുണ്ട് വിശേഷം? യോഹന്നാൻ 1 3.'
        self.assertEqual(engine.parse_ml(phrase), ['John 1:3'])
        self.assertTrue(engine.detect_verse_hybrid(phrase, self.ctrl, parser=engine.parse_ml))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 1:3')
        self.assertFalse(self.events('SUPPRESSED'))

    def test_observed_malayalam_john_spelling_reaches_delivery(self):
        phrase = 'ജോഹന്നോൻ 3 5.'
        self.assertEqual(engine.parse_ml(phrase), ['John 3:5'])
        self.assertTrue(engine._has_malayalam_book_anchor(phrase, 'John'))
        self.assertTrue(engine.detect_verse_hybrid(phrase, self.ctrl, parser=engine.parse_ml))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:5')
        self.assertFalse(self.events('SUPPRESSED'))

    def test_malayalam_anchor_requires_whole_matching_book_not_casual_numbers(self):
        self.assertTrue(engine._has_malayalam_book_anchor('യോഹന്നാൻ 1 3', 'John'))
        self.assertTrue(engine._has_malayalam_book_anchor('യോഹന്നാന് 1 3', 'John'))
        self.assertFalse(engine._is_book_as_person('John', 'യോഹന്നാൻ 1 3'))
        self.assertTrue(engine._is_book_as_person('John', 'യോഹന്നാൻ സംസാരിച്ചു 1 3'))
        self.assertFalse(engine._is_book_as_person('Luke', 'ലൂക്ക് ചാപ്റ്റർ ഫോർ വേഴ്സ് 25'))
        self.assertTrue(engine._is_book_as_person('Luke', 'ലൂക്കോസ് സംസാരിച്ചു 4 25'))
        for phrase, ref in [('എന്തുണ്ട് വിശേഷം 1 3', 'John 1:3'),
                            ('യോഹന്നാൻ 1 3', 'Romans 1:3'),
                            ('അയോഹന്നാൻ 1 3', 'John 1:3'),
                            ('യോഹന്നാൻകഥ 1 3', 'John 1:3')]:
            with self.subTest(phrase=phrase, ref=ref):
                self.assertFalse(engine._has_malayalam_book_anchor(phrase, ref.rsplit(" ", 1)[0]))
        with patch.object(engine, 'PRIMARY_PARSER', return_value=['John 1:3']):
            self.assertFalse(engine.detect_verse_hybrid('എന്തുണ്ട് വിശേഷം 1 3', self.ctrl))
        self.assertEqual(self.events('SUPPRESSED')[-1]['reason'], 'No book, chapter or verse anchor')
        self.ctrl.driver.execute_script.assert_not_called()

    def test_ambiguous_malayalam_appo_needs_reference_evidence(self):
        self.assertEqual(engine.parse_ml('അപ്പൊ ഒന്ന് വായിച്ചേ'), [])
        self.assertEqual(engine.parse_ml('അപ്പൊ 1:2'), ['Acts 1:2'])
        self.assertEqual(engine.parse_ml('അപ്പൊസ്തലപ്രവൃത്തികൾ 1'), ['Acts 1'])

    def test_read_intent_binds_verse_number_to_reading_instruction(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Acts', '1', None

        self.assertFalse(engine.detect_verse_hybrid(
            'And second thing she says, the Lord\'s word from your mouth is true.',
            self.ctrl, confidence=1.0, parser=engine.parse_eng,
        ))
        self.assertFalse(self.events('CANDIDATE'))
        self.ctrl.driver.execute_script.assert_not_called()

        self.assertTrue(engine.detect_verse_hybrid(
            'Read from verse two.', self.ctrl, confidence=1.0, parser=engine.parse_eng,
        ))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Acts 1:2')

    def test_read_intent_range_queues_only_after_accepted_start(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', None
        with patch.object(engine, 'queue_verse_range') as queue:
            engine.WORSHIP_MODE = True
            self.assertTrue(engine.detect_verse_hybrid(
                "Let's read four and five.", self.ctrl, confidence=1.0, parser=engine.parse_eng,
            ))
            queue.assert_not_called()
            self.assertFalse(self.events('COMMAND_ACCEPTED'))

            engine.WORSHIP_MODE = False
            self.ctrl.driver.reset_mock()
            self.assertTrue(engine.detect_verse_hybrid(
                "Let's read four and five.", self.ctrl, confidence=1.0, parser=engine.parse_eng,
            ))
            self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:4')
            queue.assert_called_once_with('John', '3', 4, 5, self.ctrl)
        engine.WORSHIP_MODE = False

    def test_malayalam_contextual_ordinal_and_polite_onnu_select_verse_number(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = '1 Kings', '17'
        engine._sr_expected_verse = 24
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'
        engine._last_presented_verse_num = 24
        engine._last_presented_verse_book_chap = '1 Kings 17'

        self.assertEqual(engine.parse_verse_jump('പതിനാറാം വാക്യം കൂടെ ഒന്ന് വായിച്ചേ'), 16)
        self.assertEqual(engine.parse_verse_jump('12-ാം വാക്യത്തില് ഒന്ന് വായിച്ചേ'), 12)
        self.assertEqual(engine.parse_verse_jump('ഒന്നാം വാക്യം'), 1)
        self.assertEqual(engine.parse_verse_jump('1-ാം വാക്യം'), 1)
        self.assertIsNone(engine.parse_verse_jump('12-ാം വാക്യത്തില് 13-ാം വാക്യത്തില്'))
        self.assertEqual(engine.parse_verse_jump('വേഴ്സ് 12'), 12)
        engine.detect_verse_hybrid('പതിനാറാം വാക്യം കൂടെ ഒന്ന് വായിച്ചേ', self.ctrl,
                                   confidence=1.0, parser=engine.parse_ml)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], '1 Kings 17:16')
        engine.SCRIPTURE_READ_MODE = False

    def test_malayalam_polite_onnu_without_target_never_jumps_to_verse_one(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '25'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'Luke', '4'
        engine._last_presented_verse_num = 25
        engine._last_presented_verse_book_chap = 'Luke 4'

        phrase = 'ആ വാക്യം ഒന്ന് വായിക്ക്'
        self.assertIsNone(engine.parse_verse_jump(phrase))
        self.assertFalse(engine.detect_verse_hybrid(
            phrase, self.ctrl, confidence=1.0, parser=engine.parse_ml,
        ))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.ctrl.driver.execute_script.assert_not_called()

    def test_malayalam_spaced_ordinal_and_polite_onnu_advance_to_explicit_verse(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '12'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'
        engine._last_presented_verse_num = 12
        engine._last_presented_verse_book_chap = '1 Kings 17'

        phrase = 'വാക്യം കൂടെ ഒന്ന് വായിച്ചേ. 14 ആം വാക്യം കൂടെ.'
        self.assertEqual(engine.parse_verse_jump(phrase), 14)
        self.assertTrue(engine.detect_verse_hybrid(
            phrase, self.ctrl, confidence=1.0, parser=engine.parse_ml,
        ))
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], '1 Kings 17:14')

    def test_explicit_malayalam_luke_range_beats_person_and_polite_number_cues(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = None, None, None
        engine._sermon_anchor_book = engine._sermon_anchor_chapter = None
        phrase = ('ലൂക്ക് ചാപ്റ്റർ ഫോർ വേഴ്സ് 25 ടു 26. '
                  'ലൂക്കോസിന്റെ സൂക്ഷ്മ നാലാം അദ്ധ്യായം 25 മുതൽ 26 ആം വാക്യം ഒന്ന് വായിച്ചേ.')

        with patch.object(engine, 'queue_verse_range') as queue:
            self.assertTrue(engine.detect_verse_hybrid(
                phrase, self.ctrl, confidence=1.0, parser=engine.parse_ml,
            ))
            self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Luke 4:25')
            queue.assert_called_once_with('Luke', '4', 25, 26, self.ctrl)
        self.assertIsNone(engine._split_range_pending)
        self.assertFalse(any(row.get('reference') == 'Luke 4:1'
                             for row in self.events('COMMAND_ACCEPTED')))

    def test_multiple_malayalam_verse_cues_remain_ambiguous(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'

        self.assertFalse(engine.detect_verse_hybrid(
            '12-ാം വാക്യത്തില് 13-ാം വാക്യത്തില് എന്താ പറയുന്നത്?', self.ctrl,
            confidence=1.0, parser=engine.parse_ml,
        ))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.ctrl.driver.execute_script.assert_not_called()

    def test_contextual_go_to_and_followup_verse_phrasing(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.SCRIPTURE_READ_MODE = True
        engine._sr_locked_book, engine._sr_locked_chapter = 'John', '3'
        engine._sr_expected_verse = 12
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', '11'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'John', '3'

        engine.detect_verse_hybrid('Can we go to verse 12?', self.ctrl,
                                   confidence=1.0, parser=engine.parse_eng)
        engine.detect_verse_hybrid('Verse 13?', self.ctrl,
                                   confidence=1.0, parser=engine.parse_eng)
        self.assertEqual([event['reference'] for event in self.events('COMMAND_ACCEPTED')],
                         ['John 3:12', 'John 3:13'])
        engine.SCRIPTURE_READ_MODE = False

    def test_alternative_verse_choices_are_not_resolved_to_first_number(self):
        engine.current_book, engine.current_chapter = 'John', '3'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'John', '3'

        self.assertTrue(engine._detect_explicit_reference(
            'Verse 12 or verse 13?', self.ctrl, parser=engine.parse_eng,
        ))
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.assertEqual(self.events('SUPPRESSED')[-1]['reason'],
                         'Alternative verse choices are ambiguous')

    def test_split_english_range_attaches_only_to_immediate_same_stream_start(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'Luke', '4'
        with patch.object(engine, 'queue_verse_range') as queue, \
                patch.object(engine, '_session_decision') as decision, \
                patch.object(engine.time, 'monotonic', return_value=100.0):
            token = engine.STT_STREAM_ROLE.set('primary')
            try:
                self.assertTrue(engine.detect_verse_hybrid(
                    'Luke chapter four verse twenty five.', self.ctrl,
                    confidence=1.0, parser=engine.parse_eng,
                ))
                partial = ['']
                engine._process_transcript_blob('to twenty six. Luke.', partial, self.ctrl,
                                                 parser=engine.parse_eng)
            finally:
                engine.STT_STREAM_ROLE.reset(token)

        queue.assert_called_once_with('Luke', '4', 25, 26, self.ctrl)
        self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')], ['Luke 4:25'])
        self.assertTrue(any(call.args[:2] == ('range_attachment', 'ATTACHED')
                            for call in decision.call_args_list))

    def test_split_range_expires_rejects_wrong_stream_and_quantities(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'Luke', '4'
        with patch.object(engine, 'queue_verse_range') as queue, \
                patch.object(engine.time, 'monotonic', return_value=100.0):
            start = {'ref': 'Luke 4:25', 'sentence': 'Luke chapter four verse twenty five.',
                     'source': 'FAST-PATH', 'stream': 'primary'}
            engine._remember_split_range_start(start)
            self.assertFalse(engine._attach_split_range_tail('to twenty six.', self.ctrl, 'secondary'))
            self.assertIsNone(engine._split_range_pending)
            engine._remember_split_range_start(start)
            with patch.object(engine.time, 'monotonic', return_value=106.0):
                self.assertFalse(engine._attach_split_range_tail('to twenty six.', self.ctrl, 'primary'))
            self.assertIsNone(engine._split_range_pending)
            engine._remember_split_range_start(start)
            self.assertFalse(engine._attach_split_range_tail('to twenty six thousand people.', self.ctrl, 'primary'))
        queue.assert_not_called()

    def test_split_range_rejects_chapter_overflow_and_context_change_cancels(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '42'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'Luke', '4'
        with patch.object(engine, 'queue_verse_range') as queue, \
                patch.object(engine.time, 'monotonic', return_value=100.0):
            token = engine.STT_STREAM_ROLE.set('primary')
            try:
                self.assertTrue(engine.detect_verse_hybrid(
                    'Luke chapter four verse forty three.', self.ctrl,
                    confidence=1.0, parser=engine.parse_eng,
                ))
                self.assertFalse(engine._attach_split_range_tail('to forty five.', self.ctrl, 'primary'))
                self.assertTrue(engine.detect_verse_hybrid(
                    'Luke chapter four verse forty three.', self.ctrl,
                    confidence=1.0, parser=engine.parse_eng,
                ))
                engine.set_context('John', '3', '12')
                self.assertIsNone(engine._split_range_pending)
                self.assertFalse(engine._attach_split_range_tail('to forty five.', self.ctrl, 'primary'))
            finally:
                engine.STT_STREAM_ROLE.reset(token)
        queue.assert_not_called()

    def test_split_range_tail_attaches_to_pending_dual_candidate_until_acceptance(self):
        class Timer:
            def __init__(self, seconds, callback): self.seconds, self.callback = seconds, callback
            def start(self): pass
            def cancel(self): pass

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'en', 'ml'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '24'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'Luke', '4'
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        with patch.object(engine.threading, 'Timer', Timer), \
                patch.object(engine, 'queue_verse_range') as queue:
            token = engine.STT_STREAM_ROLE.set('primary')
            try:
                self.assertTrue(engine._detect_explicit_reference(
                    'Luke chapter four verse twenty five.', self.ctrl, parser=engine.parse_eng,
                ))
                candidate = engine._dual_explicit_pending[0]
                partial = ['']
                engine._process_transcript_blob('to twenty six. Luke.', partial, self.ctrl,
                                                 parser=engine.parse_eng)
                self.assertEqual(candidate.get('range_end'), 26)
                engine._flush_dual_explicit_candidate(candidate['candidate_id'])
            finally:
                engine.STT_STREAM_ROLE.reset(token)

        queue.assert_called_once_with('Luke', '4', 25, 26, self.ctrl)
        self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')], ['Luke 4:25'])

    def test_unrelated_numeral_and_generic_malayalam_word_do_not_form_a_fresh_target(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'Luke', '4', '1'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter, engine._sermon_anchor_verse = 'Luke', '4', '1'
        partial = ['']
        engine._process_transcript_blob('two tablets.', partial, self.ctrl, parser=engine.parse_ml)
        engine._process_transcript_blob('ദൈവത്തിൻ്റെ വചനം പൂർണ്ണമായി.', partial, self.ctrl,
                                        parser=engine.parse_ml)
        self.assertFalse(any(e.get('reference') == 'Luke 4:2'
                             for e in self.events('COMMAND_ACCEPTED')))

    def test_split_malayalam_ordinal_then_verse_word_resolves_only_joined_target(self):
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '12'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = '1 Kings', '17'
        engine._last_presented_verse_num = 12
        engine._last_presented_verse_book_chap = '1 Kings 17'
        partial = ['']
        token = engine.STT_STREAM_ROLE.set('primary')
        try:
            engine._process_transcript_blob('16-ാം', partial, self.ctrl, parser=engine.parse_ml)
            engine._process_transcript_blob('വാക്യം', partial, self.ctrl, parser=engine.parse_ml)
        finally:
            engine.STT_STREAM_ROLE.reset(token)
        self.assertEqual([e['reference'] for e in self.events('COMMAND_ACCEPTED')], ['1 Kings 17:16'])

    def test_dual_stream_arbitration_prefers_english_in_both_arrival_orders(self):
        timers = []
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            index = 0
            for non_english in ('ml', 'hi'):
                for primary_language, secondary_language in (
                    (non_english, 'en'), ('en', non_english),
                ):
                    engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = primary_language, secondary_language
                    english_role = 'primary' if primary_language == 'en' else 'secondary'
                    non_english_role = 'secondary' if english_role == 'primary' else 'primary'
                    for order in (('primary', 'secondary'), ('secondary', 'primary')):
                        with self.subTest(primary=primary_language, secondary=secondary_language, order=order):
                            engine._dual_explicit_pending = None
                            engine._delivery_events.clear()
                            engine._last_presented_book_chapter = None
                            engine._last_presented_time = 0
                            engine.verses_cited.clear()
                            self.ctrl.history.clear()
                            self.ctrl.driver.reset_mock()
                            candidates = {
                                non_english_role: {
                                      'ref': 'Luke 4:25', 'sentence': f'{non_english} explicit reference',
                                    'controller': self.ctrl, 'candidate_id': f'non-en-{index}',
                                    'stream': non_english_role,
                                },
                                english_role: {
                                    'ref': 'Luke 4:25', 'sentence': 'Luke chapter four verse twenty five',
                                    'controller': self.ctrl, 'candidate_id': f'en-{index}',
                                    'stream': english_role,
                                },
                            }
                            for role in order:
                                engine._arbitrate_explicit_candidate(candidates[role])
                            accepted = self.events('COMMAND_ACCEPTED')
                            self.assertEqual(len(accepted), 1)
                            self.assertEqual(accepted[0]['reference'], 'Luke 4:25')
                            self.assertEqual(accepted[0]['stream'], english_role)
                            self.assertTrue(any(event['candidate_id'] == f'non-en-{index}'
                                                and event['stage'] == 'stream_arbitration'
                                                and event['outcome'] == 'SUPPRESSED'
                                                and event.get('correlation_basis') == 'exact_normalized_reference'
                                                for event in self.events()))
                            index += 1

    def test_dual_stream_falls_back_to_non_english_when_english_has_no_candidate(self):
        callbacks = []
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                callbacks.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:25', 'sentence': 'ലൂക്ക് നാലാം അധ്യായം 25 ആം വാക്യം',
                'controller': self.ctrl, 'candidate_id': 'ml-fallback', 'stream': 'primary',
            })
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
            arbitration_timers = [timer for timer in callbacks if timer.seconds == 2.0]
            self.assertEqual(len(arbitration_timers), 1)
            arbitration_timers[0].callback()
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'Luke 4:25')
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['stream'], 'primary')

    def test_late_english_duplicate_after_fallback_cannot_send_twice(self):
        callbacks = []
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                callbacks.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:25', 'sentence': 'Malayalam explicit reference',
                'controller': self.ctrl, 'candidate_id': 'late-ml', 'stream': 'primary',
            })
            self.assertEqual(callbacks[0].seconds, 2.0)
            arbitration_timers = [timer for timer in callbacks if timer.seconds == 2.0]
            arbitration_timers[0].callback()
            self.assertEqual(len(self.events('COMMAND_ACCEPTED')), 1)

            # With no shared utterance ID, this late English result is a new
            # arbitration candidate. The existing duplicate guard must still
            # prevent a second browser command for the same verse.
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:25', 'sentence': 'Luke chapter four verse twenty five',
                'controller': self.ctrl, 'candidate_id': 'late-en', 'stream': 'secondary',
            })
            arbitration_timers = [timer for timer in callbacks if timer.seconds == 2.0]
            self.assertEqual(len(arbitration_timers), 2)
            arbitration_timers[1].callback()

        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual(len(accepted), 1)
        self.assertTrue(any(row['candidate_id'] == 'late-en'
                            and row['outcome'] == 'SUPPRESSED'
                            for row in self.events()))

    def test_late_different_english_reference_after_fallback_is_new_candidate(self):
        callbacks = []
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                callbacks.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:25', 'sentence': 'Malayalam explicit reference',
                'controller': self.ctrl, 'candidate_id': 'fallback-ml-different', 'stream': 'primary',
            })
            first_timer = next(timer for timer in callbacks if timer.seconds == 2.0)
            first_timer.callback()
            self.assertEqual([row['reference'] for row in self.events('COMMAND_ACCEPTED')], ['Luke 4:25'])

            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:26', 'sentence': 'Luke chapter four verse twenty six',
                'controller': self.ctrl, 'candidate_id': 'late-en-different', 'stream': 'secondary',
            })
            arbitration_timers = [timer for timer in callbacks if timer.seconds == 2.0]
            self.assertEqual(len(arbitration_timers), 2)
            arbitration_timers[1].callback()

        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual([row['reference'] for row in accepted], ['Luke 4:25', 'Luke 4:26'])
        self.assertTrue(any(row['candidate_id'] == 'fallback-ml-different'
                            and row['outcome'] == 'FALLBACK'
                            for row in self.events()))
        self.assertTrue(any(row['candidate_id'] == 'late-en-different'
                            and row['outcome'] == 'QUEUED'
                            for row in self.events()))
        self.assertTrue(any(row['candidate_id'] == 'late-en-different'
                            and row['outcome'] == 'FALLBACK'
                            for row in self.events()))

    def test_delayed_timer_cannot_extend_two_second_pairing_deadline(self):
        callbacks = []
        clock = [10.0]
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                callbacks.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer), \
                patch.object(engine.time, 'monotonic', side_effect=lambda: clock[0]):
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:25', 'sentence': 'Malayalam explicit reference',
                'controller': self.ctrl, 'candidate_id': 'deadline-ml', 'stream': 'primary',
            })
            clock[0] = 12.1
            engine._arbitrate_explicit_candidate({
                'ref': 'Luke 4:26', 'sentence': 'Luke chapter four verse twenty six',
                'controller': self.ctrl, 'candidate_id': 'deadline-en', 'stream': 'secondary',
            })

        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual([row['reference'] for row in accepted], ['Luke 4:25'])
        self.assertTrue(any(row['candidate_id'] == 'deadline-ml'
                            and row['outcome'] == 'FALLBACK'
                            and 'No exact normalized' in row['reason']
                            for row in self.events()))
        self.assertTrue(any(row['candidate_id'] == 'deadline-en'
                            and row['outcome'] == 'QUEUED'
                            for row in self.events()))

    def test_dual_stream_contextual_verse_cues_prefer_english_in_both_orders(self):
        timers = []
        class Timer:
            def __init__(self, seconds, callback):
                self.callback, self.cancelled = callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', '11'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'John', '3'
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            for index, order in enumerate((('primary', 'secondary'), ('secondary', 'primary'))):
                with self.subTest(order=order):
                    engine._dual_explicit_pending = None
                    engine._delivery_events.clear()
                    engine._last_presented_book_chapter = None
                    engine._last_presented_time = 0
                    engine.verses_cited.clear()
                    self.ctrl.history.clear()
                    self.ctrl.driver.reset_mock()
                    lines = {
                        'primary': ('12-ാം വാക്യം ഒന്ന് വായിച്ചേ', engine.parse_ml),
                        'secondary': ('Can we go to verse 12?', engine.parse_eng),
                    }
                    for role in order:
                        token = engine.STT_STREAM_ROLE.set(role)
                        try:
                            self.assertTrue(engine.detect_verse_hybrid(
                                lines[role][0], self.ctrl, confidence=1.0,
                                parser=lines[role][1]))
                        finally:
                            engine.STT_STREAM_ROLE.reset(token)
                    accepted = self.events('COMMAND_ACCEPTED')
                    self.assertEqual(len(accepted), 1)
                    self.assertEqual(accepted[0]['reference'], 'John 3:12')
                    self.assertEqual(accepted[0]['stream'], 'secondary')

    def test_weak_english_fragment_does_not_override_non_english_candidate(self):
        callbacks = []
        class Timer:
            def __init__(self, seconds, callback): self.callback, self.cancelled = callback, False; callbacks.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', '11'
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'John', '3'
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            token = engine.STT_STREAM_ROLE.set('primary')
            try:
                engine.detect_verse_hybrid('12-ാം വാക്യം ഒന്ന് വായിച്ചേ', self.ctrl,
                                           confidence=1.0, parser=engine.parse_ml)
            finally:
                engine.STT_STREAM_ROLE.reset(token)
            token = engine.STT_STREAM_ROLE.set('secondary')
            try:
                self.assertFalse(engine.detect_verse_hybrid('Verse', self.ctrl,
                                                            confidence=0.2, parser=engine.parse_eng))
            finally:
                engine.STT_STREAM_ROLE.reset(token)
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
            callbacks[0].callback()
        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]['reference'], 'John 3:12')
        self.assertEqual(accepted[0]['stream'], 'primary')

    def test_dual_stream_keeps_rapid_same_stream_candidates_for_fifo_pairing(self):
        timers = []
        class Timer:
            def __init__(self, seconds, callback):
                self.callback, self.cancelled = callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        engine.current_book, engine.current_chapter = 'John', '3'
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            for index, order in enumerate((
                ('ml12', 'ml13', 'en12', 'en13'),
                ('en12', 'en13', 'ml12', 'ml13'),
            )):
                with self.subTest(order=order):
                    engine._dual_explicit_pending = None
                    engine._delivery_events.clear()
                    engine._last_presented_book_chapter = None
                    engine._last_presented_time = 0
                    engine.verses_cited.clear()
                    self.ctrl.history.clear()
                    self.ctrl.driver.reset_mock()
                    candidates = {
                        'ml12': {'ref': 'John 3:12', 'sentence': 'Malayalam verse twelve',
                                 'controller': self.ctrl, 'candidate_id': f'ml12-{index}', 'stream': 'primary',
                                 'source': 'CONTEXTUAL-ML-JUMP', 'confidence': 1.0, 'bypass_cooldown': False},
                        'ml13': {'ref': 'John 3:13', 'sentence': 'Malayalam verse thirteen',
                                 'controller': self.ctrl, 'candidate_id': f'ml13-{index}', 'stream': 'primary',
                                 'source': 'CONTEXTUAL-ML-JUMP', 'confidence': 1.0, 'bypass_cooldown': False},
                        'en12': {'ref': 'John 3:12', 'sentence': 'Can we go to verse 12?',
                                 'controller': self.ctrl, 'candidate_id': f'en12-{index}', 'stream': 'secondary',
                                 'source': 'CONTEXTUAL', 'confidence': 1.0, 'bypass_cooldown': False},
                        'en13': {'ref': 'John 3:13', 'sentence': 'Verse 13?',
                                 'controller': self.ctrl, 'candidate_id': f'en13-{index}', 'stream': 'secondary',
                                 'source': 'CONTEXTUAL', 'confidence': 1.0, 'bypass_cooldown': False},
                    }
                    for key in order:
                        engine._arbitrate_explicit_candidate(candidates[key])
                    accepted = self.events('COMMAND_ACCEPTED')
                    self.assertEqual([row['reference'] for row in accepted], ['John 3:12', 'John 3:13'])
                    self.assertEqual([row['stream'] for row in accepted], ['secondary', 'secondary'])

    def test_exact_match_behind_older_pending_candidate_preserves_arrival_order(self):
        timers = []
        clock = [10.0]
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer), \
                patch.object(engine.time, 'monotonic', side_effect=lambda: clock[0]):
            engine._arbitrate_explicit_candidate({
                'ref': 'John 3:11', 'sentence': 'Malayalam verse eleven',
                'controller': self.ctrl, 'candidate_id': 'older-ml', 'stream': 'primary',
            })
            clock[0] = 10.1
            engine._arbitrate_explicit_candidate({
                'ref': 'John 03:012', 'sentence': 'Malayalam verse twelve',
                'controller': self.ctrl, 'candidate_id': 'match-ml', 'stream': 'primary',
            })
            clock[0] = 10.2
            engine._arbitrate_explicit_candidate({
                'ref': 'John 3:12', 'sentence': 'John chapter three verse twelve',
                'controller': self.ctrl, 'candidate_id': 'match-en', 'stream': 'secondary',
            })
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
            clock[0] = 12.2
            next(timer for timer in timers if timer.seconds == 2.0).callback()

        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual([row['reference'] for row in accepted], ['John 3:11', 'John 3:12'])
        self.assertEqual([row['stream'] for row in accepted], ['primary', 'secondary'])
        self.assertTrue(any(row['candidate_id'] == 'match-en'
                            and row.get('correlation_basis') == 'exact_normalized_reference'
                            for row in self.events()))

    def test_different_sequential_and_unrelated_references_remain_independent(self):
        timers = []
        clock = [20.0]
        class Timer:
            def __init__(self, seconds, callback):
                self.seconds, self.callback, self.cancelled = seconds, callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        candidates = (
            ('John 3:12', 'primary', 'ml-12'),
            ('John 3:13', 'secondary', 'en-13'),
            ('Luke 4:24', 'primary', 'ml-luke'),
            ('Acts 1:2', 'secondary', 'en-acts'),
        )
        with patch.object(engine.threading, 'Timer', Timer), \
                patch.object(engine.time, 'monotonic', side_effect=lambda: clock[0]):
            for index, (ref, stream, candidate_id) in enumerate(candidates):
                clock[0] = 20.0 + index * 0.1
                engine._arbitrate_explicit_candidate({
                    'ref': ref, 'sentence': f'explicit {ref}',
                    'controller': self.ctrl, 'candidate_id': candidate_id, 'stream': stream,
                })
            clock[0] = 22.4
            next(timer for timer in timers if timer.seconds == 2.0).callback()

        accepted = self.events('COMMAND_ACCEPTED')
        self.assertEqual([row['reference'] for row in accepted],
                         ['John 3:12', 'John 3:13', 'Luke 4:24', 'Acts 1:2'])
        self.assertEqual([row['stream'] for row in accepted],
                         ['primary', 'secondary', 'primary', 'secondary'])
        self.assertFalse(self.events('SUPPRESSED'))
    def test_dual_stream_pending_candidate_is_cancelled_at_session_boundary(self):
        timers = []
        class Timer:
            def __init__(self, seconds, callback):
                self.callback, self.cancelled = callback, False
                timers.append(self)
            def start(self): pass
            def cancel(self): self.cancelled = True

        engine.DUAL_STT_ENABLED = True
        engine.PRIMARY_LANGUAGE, engine.SECONDARY_LANGUAGE = 'ml', 'en'
        previous_pending = engine._dual_explicit_pending
        self.addCleanup(setattr, engine, '_dual_explicit_pending', previous_pending)
        self.addCleanup(setattr, engine, 'DUAL_STT_ENABLED', False)
        with patch.object(engine.threading, 'Timer', Timer):
            engine._dual_explicit_pending = None
            engine._delivery_events.clear()
            engine._arbitrate_explicit_candidate({
                'ref': 'John 3:12', 'sentence': '12-ാം വാക്യം', 'controller': self.ctrl,
                'candidate_id': 'session-boundary-1', 'stream': 'primary',
                'source': 'CONTEXTUAL-ML-JUMP', 'confidence': 1.0,
                'bypass_cooldown': False,
            })
            engine._clear_dual_explicit_pending('test session boundary')
            timers[0].callback()
        self.assertTrue(timers[0].cancelled)
        self.assertFalse(self.events('COMMAND_ACCEPTED'))
        self.assertEqual(self.events('CANCELLED')[-1]['reason'], 'test session boundary')

    def test_observed_malayalam_luke_range_parses_only_its_supported_start(self):
        phrase = ('ലൂക്ക് ചാപ്റ്റർ ഫോർ വേഴ്സ് 25 ടു 26. '
                  'ലൂക്കോസിന്റെ സൂക്ഷമ നാലാം അദ്ധ്യായം 25 മുതൽ 26 ആം വാക്യം ഒന്ന് വായിച്ചേ.')
        self.assertEqual(engine.parse_ml(phrase), ['Luke 4:25'])
        self.assertNotIn('Luke 25:26', engine.parse_ml(phrase))

    def test_explicit_fast_path_queues_range_only_after_acceptance(self):
        phrase = 'Luke chapter four verses 25 to 26.'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0

        with patch.object(engine, 'queue_verse_range') as queue:
            engine.WORSHIP_MODE = True
            engine._detect_explicit_reference(phrase, self.ctrl, parser=engine.parse_eng)
            queue.assert_not_called()

            engine.WORSHIP_MODE = False
            engine._detect_explicit_reference(phrase, self.ctrl, parser=engine.parse_eng)
            queue.assert_called_once_with('Luke', '4', 25, 26, self.ctrl)
        engine.WORSHIP_MODE = False

    def test_accepted_cross_reference_range_survives_sermon_book_queue_guard(self):
        engine.current_book, engine.current_chapter, engine.current_verse = '1 Kings', '17', '24'
        engine._xref_anchor_book, engine._xref_anchor_chapter = 'Luke', '4'
        engine._xref_anchor_verse, engine._xref_anchor_time = '25', 1000.0
        with engine.verse_queue_lock:
            engine.verse_queue.append(('Luke 4:26', 'Isolated verse text', 1000.0,
                                       'xref-range', 'primary'))
        with patch.object(engine, '_excerpt_since_last_advance', return_value=''):
            self.assertFalse(engine.check_verse_queue('unrelated sermon speech', self.ctrl))
        self.assertEqual(engine.verse_queue[0][0], 'Luke 4:26')

    def test_verse_range_first_pattern_recognizes_spoken_range(self):
        engine.current_book, engine.current_chapter, engine.current_verse = 'John', '3', None
        engine._sermon_anchor_book, engine._sermon_anchor_chapter = 'John', '3'
        engine.REQUIRE_VERIFY = False
        engine.REQUIRE_MANUAL_CONFIRM = False
        engine.COOLDOWN = 0

        engine.detect_verse_hybrid('Verse seven to nine.', self.ctrl,
                                   confidence=1.0, parser=engine.parse_eng)
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], 'John 3:7')
        self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['source'], 'VERSE-RANGE-FIRST')

    def test_gui_diagnostics_refresh_is_bounded_and_read_only(self):
        # Execute the actual GUI methods with fake widgets; no Tk window or
        # import of the application (which could start its bridge) is needed.
        import ast
        from pathlib import Path
        from types import SimpleNamespace
        tree = ast.parse(Path(engine.__file__).with_name('vv_gui.py').read_text(encoding='utf-8'))
        app = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'VerseViewApp')
        method = next(node for node in app.body if isinstance(node, ast.FunctionDef) and node.name == '_update_delivery_diagnostics')
        namespace = {'engine': engine}
        exec(compile(ast.Module(body=[method], type_ignores=[]), 'vv_gui.py', 'exec'), namespace)
        for index in range(100):
            engine._delivery_event(str(index), 'John 3:16', 'PARSER', 'primary', 'test', 'SUPPRESSED', 'Test')
        box = Mock()
        box.yview.return_value = (0, 1)
        view = SimpleNamespace(_delivery_diag_snapshot=[], _delivery_diag_box=box, after=Mock())
        view._update_delivery_diagnostics = lambda: namespace['_update_delivery_diagnostics'](view)
        view._update_delivery_diagnostics()
        self.assertEqual(box.insert.call_count, 80)
        box.configure.assert_called_with(state='disabled')
        view.after.assert_called_with(500, view._update_delivery_diagnostics)
        box.reset_mock()
        view._update_delivery_diagnostics()
        box.insert.assert_not_called()

    def test_restore_keeps_both_buffers_as_metadata_without_delivery(self):
        previous = engine.get_session_snapshot()
        quarantine = (engine._manual_context_set_time, engine._quarantine_transcript_offset)
        try:
            engine.restore_session_snapshot({'transcript': 'Saved English', 'transcript_secondary': 'യോഹന്നാൻ',
                'verse_history': [{'ref': 'John 3:16', 'time': '10:00', 'layer': 'PARSER'}],
                'sermon_anchor': {'book': 'John', 'chapter': 3, 'verse': 16}})
            self.assertEqual(engine.full_sermon_transcript_secondary, 'യോഹന്നാൻ')
            self.assertEqual(engine.get_session_snapshot()['transcript_secondary'], 'യോഹന്നാൻ')
            self.assertEqual(engine.current_verse, 16)
            self.assertGreater(engine._manual_context_set_time, 0)
            self.ctrl.driver.execute_script.assert_not_called()
            engine.send_to_discord.assert_not_called()
            self.assertFalse(self.events('COMMAND_ACCEPTED'))
        finally:
            engine.restore_session_snapshot(previous)
            engine._manual_context_set_time, engine._quarantine_transcript_offset = quarantine

    def test_restored_sermon_anchor_resolves_fresh_malayalam_ordinal(self):
        previous = engine.get_session_snapshot()
        quarantine = (engine._manual_context_set_time, engine._quarantine_transcript_offset)
        try:
            engine.restore_session_snapshot({
                'transcript': 'old synthetic commentary mentioning Luke 4:2',
                'sermon_anchor': {'book': '1 Kings', 'chapter': 17, 'verse': 12},
                'current_book': '1 Kings', 'current_chapter': 17, 'current_verse': 12,
            })
            self.assertEqual(engine._get_contextual_anchor(), ('1 Kings', 17, 12))
            engine.REQUIRE_VERIFY = False
            engine.REQUIRE_MANUAL_CONFIRM = False
            engine.COOLDOWN = 0
            with patch.object(engine, '_in_system_quarantine', return_value=False):
                self.assertTrue(engine.detect_verse_hybrid(
                    'വാക്യം കൂടെ 14 ആം വാക്യം കൂടെ', self.ctrl,
                    confidence=1.0, parser=engine.parse_ml,
                ))
            self.assertEqual(self.events('COMMAND_ACCEPTED')[-1]['reference'], '1 Kings 17:14')
        finally:
            engine.restore_session_snapshot(previous)
            engine._manual_context_set_time, engine._quarantine_transcript_offset = quarantine

    def test_confirming_explicit_chapter_cross_reference_preserves_scripture_read_lock(self):
        previous = engine.get_session_snapshot()
        quarantine = (engine._manual_context_set_time, engine._quarantine_transcript_offset)
        try:
            engine.restore_session_snapshot({
                'transcript': 'old synthetic Luke 4:2 material',
                'sermon_anchor': {'book': 'Luke', 'chapter': 4, 'verse': 2},
                'current_book': 'Luke', 'current_chapter': 4, 'current_verse': 2,
            })
            engine.REQUIRE_VERIFY = False
            engine.REQUIRE_MANUAL_CONFIRM = False
            engine.COOLDOWN = 0
            self.assertTrue(engine.detect_verse_hybrid(
                '1 Kings chapter seventeen', self.ctrl, confidence=1.0, parser=engine.parse_eng,
            ))
            token = engine.STT_STREAM_ROLE.set('secondary')
            try:
                self.assertTrue(engine.deliver_verse(
                    '1 Kings 17:24', self.ctrl, source='FAST-PATH', stream='secondary',
                    explicit_reference=True,
                ))
            finally:
                engine.STT_STREAM_ROLE.reset(token)

            partial = ['']
            engine._process_transcript_blob("Let's read the passage now.", partial, self.ctrl,
                                             parser=engine.parse_eng)
            self.assertTrue(engine.SCRIPTURE_READ_MODE)
            self.assertEqual((engine._sr_locked_book, engine._sr_locked_chapter), ('1 Kings', '17'))
            self.assertIsNone(engine._sr_expected_verse)
            self.assertFalse(any(row.get('reference') == 'Luke 4:2'
                                 for row in self.events('COMMAND_ACCEPTED')))
        finally:
            engine.restore_session_snapshot(previous)
            engine._manual_context_set_time, engine._quarantine_transcript_offset = quarantine

    def test_compact_layout_keeps_transcript_and_history_room(self):
        # Exercise Tk's geometry allocation with the actual row configuration.
        # The old weighted rows shrink the transcript below both history headers
        # when suggestions and diagnostics compete in the default window.
        import ast
        import tkinter as tk
        from pathlib import Path
        from types import SimpleNamespace
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f'Tk display unavailable: {exc}')
        self.addCleanup(root.destroy)
        root.attributes('-alpha', 0.0)
        root.geometry('750x470')
        root.grid_rowconfigure(0, weight=1)
        root.grid_columnconfigure(0, weight=1)
        mid = tk.Frame(root)
        mid.grid(row=0, column=0, sticky='nsew')
        tree = ast.parse(Path(engine.__file__).with_name('vv_gui.py').read_text(encoding='utf-8'))
        statements = [node for node in ast.walk(tree)
                      if isinstance(node, ast.Expr)
                      and isinstance(node.value, ast.Call)
                      and isinstance(node.value.func, ast.Attribute)
                      and isinstance(node.value.func.value, ast.Name)
                      and node.value.func.value.id == 'mid'
                      and node.value.func.attr == 'grid_rowconfigure']
        namespace = {'mid': mid, 'self': SimpleNamespace(
            _sugg_top_weight=1000, _sugg_bottom_weight=300)}
        exec(compile(ast.Module(body=statements, type_ignores=[]),
                     'vv_gui.py', 'exec'), namespace)
        top = tk.Frame(mid, width=750, height=200)
        top.grid(row=0, column=0, sticky='nsew')
        tk.Frame(mid, height=20).grid(row=1, column=0, sticky='ew')
        tk.Frame(mid, height=300).grid(row=2, column=0, sticky='nsew')
        tk.Frame(mid, height=122).grid(row=3, column=0, sticky='ew')
        # Windows maps the native window via Configure events, not just Tk's
        # idle geometry queue. Process those events before measuring frames.
        root.update()
        root.update_idletasks()
        self.assertEqual(mid.winfo_height(), 470)
        # Two headers, manual entry and a few visible history/transcript lines.
        self.assertGreaterEqual(top.winfo_height(), 160)



if __name__ == '__main__':
    unittest.main()


class GroqCompatibilityTests(unittest.TestCase):
    def test_current_verse_model_uses_instruct_mode_with_bounded_answer(self):
        response = Mock()
        response.json.return_value = {'choices': [{'message': {'content': 'YES'}}]}
        with patch.object(engine.requests, 'post', return_value=response) as post:
            result = engine._GroqClient('FAKE-TEST-KEY').chat.completions.create(
                model=engine.GROQ_VERSE_MODEL, messages=[{'role': 'user', 'content': 'Test'}],
                temperature=0.0, max_tokens=48)
        self.assertEqual(result.choices[0].message.content, 'YES')
        body = post.call_args.kwargs['json']
        self.assertEqual(body['model'], 'qwen/qwen3.8-27b')
        self.assertEqual(body['reasoning_effort'], 'none')
        self.assertEqual(body['max_tokens'], 48)

    def test_semantic_match_routes_to_available_model_and_preserves_no_match(self):
        with patch.object(engine, 'groq_client', object()), patch.object(engine, 'cerebras_client', None), \
             patch.object(engine, 'LOCAL_LLM_ENABLED', False), \
             patch.object(engine, '_role_completion', side_effect=[engine._GroqResponse('YES'), engine._GroqResponse('NO')]) as completion:
            self.assertTrue(engine._llm_semantic_match('Verse text', 'Matching excerpt'))
            self.assertFalse(engine._llm_semantic_match('Verse text', 'Unrelated greeting'))
        for call in completion.call_args_list:
            self.assertEqual(call.kwargs['cloud_model'], engine.GROQ_VERSE_MODEL)
            self.assertEqual(call.kwargs['max_tokens'], 48)
