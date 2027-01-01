"""Synthetic lifecycle and recovery primitives; no audio device or provider calls."""
import asyncio
import unittest
from unittest.mock import patch

from stt_providers.base import STTProvider
from stream_lifecycle import (capture_timeout_expired, stream_callback_is_current,
                              stream_generation_is_current, valid_stream_lifecycle_state)


class FakeProvider(STTProvider):
    async def stream_audio(self, mic_index, stop_event, on_transcript):
        await stop_event.wait()


class ProviderLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_capture_connection_and_silent_frames_are_distinct(self):
        provider = FakeProvider({})
        ready, states, levels = [], [], []
        provider._stream_ready_callback = lambda: ready.append(True)
        provider._stream_state_callback = lambda state, details: states.append((state, details))
        provider._audio_level_callback = levels.append

        provider.mark_stream_ready()
        self.assertEqual(ready, [True])
        self.assertEqual(states[-1][0], 'capture_ready')
        provider.mark_connecting()
        self.assertEqual(states[-1][0], 'connecting')
        provider.mark_connected()
        self.assertEqual(states[-1][0], 'connected')
        provider.report_audio_level(b'\x00\x00' * 128)
        self.assertEqual(states[-1][0], 'receiving_audio')
        self.assertEqual(levels[-1]['level_dbfs'], -90.0)

    async def test_backoff_caps_jitters_and_honors_retry_after(self):
        provider = FakeProvider({})
        stop = asyncio.Event()
        states = []
        provider._stream_state_callback = lambda state, details: states.append((state, details))
        with patch('stt_providers.base.random.uniform', return_value=1.0):
            delays = [provider.retry_delay() for _ in range(7)]
        self.assertEqual(delays, [2, 4, 8, 16, 30, 30, 30])
        self.assertGreaterEqual(provider.retry_delay(45), 45)
        stop.set()
        self.assertFalse(await provider.wait_before_retry(stop, retry_after=45))
        self.assertEqual(states[-1][1]['failure_count'], 9)
        self.assertTrue(states[-1][1]['degraded'])
        self.assertFalse(await provider.wait_before_retry(stop))
        provider._retry_failures = 5
        provider._connected_at = 10
        with patch('stt_providers.base.time.monotonic', return_value=50), \
             patch('stt_providers.base.random.uniform', return_value=1.0):
            self.assertEqual(provider.retry_delay(), 2)

    async def test_only_explicit_terminal_provider_errors_stop_retries(self):
        self.assertTrue(STTProvider.is_permanent_error('HTTP 403 authorization failed'))
        self.assertTrue(STTProvider.is_permanent_error('RESOURCE_EXHAUSTED'))
        self.assertFalse(STTProvider.is_permanent_error('socket closed'))


class StreamLifecyclePolicyTests(unittest.TestCase):
    def test_state_and_generation_policy_accept_only_current_stream_callbacks(self):
        generations = {'primary': 3, 'secondary': 8}
        self.assertTrue(valid_stream_lifecycle_state('primary', 'receiving_audio'))
        self.assertFalse(valid_stream_lifecycle_state('other', 'connected'))
        self.assertFalse(valid_stream_lifecycle_state('primary', 'provider_exception'))
        self.assertTrue(stream_generation_is_current('secondary', 8, generations))
        self.assertFalse(stream_generation_is_current('secondary', 7, generations))
        self.assertFalse(stream_generation_is_current('other', 8, generations))

        class Stop:
            stopped = False
            def is_set(self): return self.stopped

        stop = Stop()
        self.assertTrue(stream_callback_is_current('primary', 3, generations, stop))
        stop.stopped = True
        self.assertFalse(stream_callback_is_current('primary', 3, generations, stop))
        self.assertFalse(stream_callback_is_current('primary', 3, generations, None))

    def test_capture_timeout_policy_keeps_pending_stream_and_requires_all_active_stale(self):
        self.assertFalse(capture_timeout_expired(20, 0, ['primary'],
            {'primary': 'receiving_audio'}, {'primary': 19}, 10))
        self.assertTrue(capture_timeout_expired(20, 0, ['primary'],
            {'primary': 'receiving_audio'}, {'primary': 9}, 10))
        self.assertFalse(capture_timeout_expired(200, 0, ['primary'],
            {'primary': 'reconnecting'}, {'primary': None}, 10))
        self.assertFalse(capture_timeout_expired(20, 0, ['primary', 'secondary'],
            {'primary': 'receiving_audio', 'secondary': 'connected'},
            {'primary': 9, 'secondary': 19}, 10))


class EngineLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import logging
        import threading
        cls._patches = [
            patch('logging.FileHandler', return_value=logging.NullHandler()),
            patch.object(threading.Thread, 'start'),
        ]
        for item in cls._patches:
            item.start()
        import vv_streaming_master as engine
        cls.engine = engine
        engine.logger.disabled = True

    @classmethod
    def tearDownClass(cls):
        for item in reversed(cls._patches):
            item.stop()

    def test_capture_timeout_requires_stale_frames_and_connected_state(self):
        expired = self.engine._capture_timeout_expired
        self.assertFalse(expired(20, 0, ['primary'], {'primary': 'receiving_audio'}, {'primary': 19}, 10))
        self.assertTrue(expired(20, 0, ['primary'], {'primary': 'receiving_audio'}, {'primary': 9}, 10))
        self.assertFalse(expired(200, 0, ['primary'], {'primary': 'reconnecting'}, {'primary': None}, 10))
        self.assertFalse(expired(200, 0, ['primary'], {'primary': 'failed'}, {'primary': None}, 10))
        self.assertFalse(expired(200, 0, ['primary'], {'primary': 'connected'}, {'primary': None}, 0))

    def test_generation_guard_drops_stale_lifecycle_callbacks(self):
        engine = self.engine
        role, old = 'primary', engine._stream_generations.get('primary', 0)
        events = []
        try:
            engine._stream_generations['primary'] = old + 1
            with patch.object(engine, '_observer_emit', side_effect=lambda *args, **kwargs: events.append((args, kwargs))):
                self.assertFalse(engine._emit_stream_lifecycle(role, old, 'failed', {'permanent': True}))
                self.assertTrue(engine._emit_stream_lifecycle(role, old + 1, 'failed', {'permanent': True}))
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0][1]['permanent'], True)
        finally:
            engine._stream_generations['primary'] = old

    def test_unexpected_provider_end_retries_only_that_task_and_stop_interrupts(self):
        async def scenario():
            engine = self.engine
            old_stop = engine.stop_event
            old_generation = engine._stream_generations['primary']
            engine.stop_event = asyncio.Event()
            engine._stream_generations['primary'] = old_generation + 1
            class IntermittentProvider(FakeProvider):
                attempts = 0
                retries = 0
                async def stream_audio(self, mic_index, stop_event, on_transcript):
                    self.attempts += 1
                    if self.attempts == 1: raise ConnectionError('synthetic outage')
                    self.mark_stream_ready(); self.mark_connecting(); self.mark_connected()
                    await stop_event.wait()
                async def wait_before_retry(self, stop_event, retry_after=None):
                    self.retries += 1
                    self.mark_reconnecting(failure_count=self.retries, retry_in=2,
                                           degraded=self.retries >= 5)
                    return not stop_event.is_set()
            provider = IntermittentProvider({})
            events = []
            try:
                with patch.object(engine, '_observer_emit', side_effect=lambda *args, **kwargs: events.append((args, kwargs))):
                    task = engine.launch_stt_task(object(), prepared_provider=provider,
                                                  generation=old_generation + 1)
                    await engine._await_stream_ready(task, 'primary', timeout=.5)
                    self.assertEqual(provider.attempts, 2)
                    self.assertTrue(any(item[1].get('state') == 'reconnecting' for item in events))
                    engine.stop_event.set()
                    await asyncio.wait_for(task, timeout=.5)
                self.assertEqual(provider.attempts, 2)
                self.assertTrue(any(item[1].get('state') == 'stopped' for item in events))
            finally:
                engine.stop_event = old_stop
                engine._stream_generations['primary'] = old_generation
        asyncio.run(scenario())

    def test_macos_teardown_aborts_before_close_and_terminates_audio(self):
        from stt_providers import utils
        calls = []
        class Stream:
            def abort_stream(self): calls.append('abort')
            def stop_stream(self): calls.append('stop')
            def close(self): calls.append('close')
        class Audio:
            def terminate(self): calls.append('terminate')
        with patch.object(utils.sys, 'platform', 'darwin'), patch('time.sleep'):
            utils.teardown_microphone(Audio(), Stream(), 4096, 16000)
        self.assertEqual(calls, ['abort', 'close', 'terminate'])

    def test_stream_readiness_waits_for_capture_and_provider_and_stop(self):
        async def scenario():
            engine = self.engine
            old_stop = engine.stop_event
            engine.stop_event = asyncio.Event()
            try:
                task = asyncio.create_task(asyncio.Event().wait())
                task._verseview_stream_ready = asyncio.Event()
                task._verseview_stream_connected = asyncio.Event()
                waiter = asyncio.create_task(engine._await_stream_ready(task, 'primary', timeout=.5))
                await asyncio.sleep(0)
                task._verseview_stream_ready.set()
                await asyncio.sleep(0)
                self.assertFalse(waiter.done())
                task._verseview_stream_connected.set()
                await waiter
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

                task3 = asyncio.create_task(asyncio.Event().wait())
                task3._verseview_stream_ready = asyncio.Event()
                task3._verseview_stream_connected = asyncio.Event()
                task3._verseview_stream_ready.set()
                with self.assertRaisesRegex(RuntimeError, 'provider did not connect'):
                    await engine._await_stream_ready(task3, 'primary', timeout=.01)
                task3.cancel()
                await asyncio.gather(task3, return_exceptions=True)

                task2 = asyncio.create_task(asyncio.Event().wait())
                task2._verseview_stream_ready = asyncio.Event()
                task2._verseview_stream_connected = asyncio.Event()
                waiter2 = asyncio.create_task(engine._await_stream_ready(task2, 'secondary', timeout=1))
                engine.stop_event.set()
                with self.assertRaisesRegex(RuntimeError, 'stopped'):
                    await waiter2
                task2.cancel()
                await asyncio.gather(task2, return_exceptions=True)
            finally:
                engine.stop_event = old_stop

        asyncio.run(scenario())


if __name__ == '__main__':
    unittest.main()
