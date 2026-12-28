import unittest
from types import SimpleNamespace

from freepi_client import (FREEPI_BASE_URL, FreepiClient, FreepiSessionGate,
                           FreepiUnavailable, eligibility_reason)


def config(**overrides):
    value = {
        'terms_reviewed': True,
        'external_consent': True,
        'use_basis': 'personal',
        'authorization_ref': '',
        'api_key': 'synthetic-test-key',
        'model': 'deepseek-v4.1-flash',
        'freepi_watcher_data_ack': True,
        'freepi_outline_data_ack': True,
        'freepi_summary_data_ack': True,
    }
    value.update(overrides)
    return value


class FakeResponse:
    status_code = 200

    def __init__(self, content='Synthetic output'):
        self.content = content

    def json(self):
        return {'choices': [{'finish_reason': 'stop',
            'message': {'content': self.content}}]}


class FreepiClientTests(unittest.TestCase):
    def test_each_role_has_an_independent_acknowledgment(self):
        self.assertIn('watcher', eligibility_reason(config(freepi_watcher_data_ack=False), 'watcher'))
        self.assertIn('outline', eligibility_reason(config(freepi_outline_data_ack=False), 'outline'))
        self.assertIn('summary', eligibility_reason(config(freepi_summary_data_ack=False), 'summary'))
        self.assertEqual(eligibility_reason(config(), 'watcher'), '')

    def test_missing_global_terms_or_external_consent_blocks_before_probe(self):
        probes = []
        gate = FreepiSessionGate(probe=lambda *a, **k: probes.append((a, k)) or True)
        gate.begin_session('session-a')
        cfg = config(external_consent=False)
        client = FreepiClient('watcher', 'session-a', lambda: cfg, gate,
                              post=lambda *a, **k: self.fail('content request must not run'))
        with self.assertRaises(FreepiUnavailable):
            client.create(messages=[{'role': 'user', 'content': 'private sermon text'}])
        self.assertEqual(probes, [])

    def test_missing_authorization_reference_blocks_written_authorization(self):
        cfg = config(use_basis='written_authorization', authorization_ref='')
        self.assertIn('authorization', eligibility_reason(cfg, 'summary').lower())

    def test_one_synthetic_probe_is_shared_by_acknowledged_roles_in_one_session(self):
        probes, requests = [], []
        gate = FreepiSessionGate(probe=lambda *a, **k: probes.append((a, k)) or True)
        gate.begin_session('session-a')
        cfg = config()
        def post(url, **kwargs):
            requests.append((url, kwargs))
            return FakeResponse('Role output')
        watcher = FreepiClient('watcher', 'session-a', lambda: cfg, gate, post=post)
        outline = FreepiClient('outline', 'session-a', lambda: cfg, gate, post=post)
        self.assertEqual(watcher.create(messages=[{'role': 'user', 'content': 'short bounded window'}],
                                        max_tokens=220).choices[0].message.content, 'Role output')
        outline.create(messages=[{'role': 'user', 'content': 'current notes and transcript'}], max_tokens=1500)
        self.assertEqual(len(probes), 1)
        self.assertEqual(len(requests), 2)
        self.assertEqual(probes[0][0][0], FREEPI_BASE_URL)

    def test_new_provider_session_requires_a_fresh_probe(self):
        probes = []
        gate = FreepiSessionGate(probe=lambda *a, **k: probes.append(1) or True)
        cfg = config()
        for session in ('live-session', 'post-stop-summary'):
            gate.begin_session(session)
            client = FreepiClient('summary', session, lambda: cfg, gate,
                                  post=lambda *a, **k: FakeResponse())
            client.create(messages=[{'role': 'user', 'content': 'synthetic fixture transcript'}])
            gate.end_session(session)
        self.assertEqual(probes, [1, 1])

    def test_failed_probe_is_sticky_for_session_and_sends_no_content(self):
        probes, requests = [], []
        gate = FreepiSessionGate(probe=lambda *a, **k: probes.append(1) or False)
        gate.begin_session('session-a')
        cfg = config()
        client = FreepiClient('summary', 'session-a', lambda: cfg, gate,
                              post=lambda *a, **k: requests.append(1))
        for _ in range(2):
            with self.assertRaises(FreepiUnavailable):
                client.create(messages=[{'role': 'user', 'content': 'synthetic fixture only'}])
        self.assertEqual(probes, [1])
        self.assertEqual(requests, [])

    def test_http_request_is_bounded_non_streaming_and_never_follows_redirects(self):
        gate = FreepiSessionGate(probe=lambda *a, **k: True)
        gate.begin_session('session-a')
        cfg = config()
        calls = []
        def post(url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()
        client = FreepiClient('summary', 'session-a', lambda: cfg, gate, post=post)
        client.create(messages=[{'role': 'user', 'content': 'synthetic fixture'}],
                      max_tokens=9000, timeout=500)
        url, kwargs = calls[0]
        self.assertEqual(url, FREEPI_BASE_URL + '/chat/completions')
        self.assertFalse(kwargs['allow_redirects'])
        self.assertFalse(kwargs['json']['stream'])
        self.assertEqual(kwargs['json']['max_tokens'], 6000)
        self.assertEqual(kwargs['timeout'], 90)
        self.assertNotIn('synthetic-test-key', str(kwargs['json']))

    def test_oversized_input_is_rejected_before_provider_request(self):
        gate = FreepiSessionGate(probe=lambda *a, **k: True)
        gate.begin_session('session-a')
        cfg = config()
        client = FreepiClient('summary', 'session-a', lambda: cfg, gate,
                              post=lambda *a, **k: self.fail('oversized input must not be sent'))
        with self.assertRaisesRegex(FreepiUnavailable, 'request-size limit'):
            client.create(messages=[{'role': 'user', 'content': 'x' * 2_000_001}])

    def test_consent_or_sponsored_challenge_disables_all_roles_for_session(self):
        gate = FreepiSessionGate(probe=lambda *a, **k: True)
        gate.begin_session('session-a')
        cfg = config()
        watcher = FreepiClient('watcher', 'session-a', lambda: cfg, gate,
            post=lambda *a, **k: FakeResponse('Please reply "I agree" to continue.'))
        with self.assertRaisesRegex(FreepiUnavailable, 'disabled for this session'):
            watcher.create(messages=[{'role': 'user', 'content': 'synthetic fixture'}])
        later = FreepiClient('outline', 'session-a', lambda: cfg, gate,
            post=lambda *a, **k: self.fail('challenge must stop later role calls'))
        with self.assertRaisesRegex(FreepiUnavailable, 'disabled for this session'):
            later.create(messages=[{'role': 'user', 'content': 'synthetic fixture'}])

    def test_tool_calls_and_unsupported_responses_fail_closed(self):
        gate = FreepiSessionGate(probe=lambda *a, **k: True)
        gate.begin_session('session-a')
        cfg = config()
        class ToolResponse(FakeResponse):
            def json(self):
                return {'choices': [{'finish_reason': 'tool_calls',
                    'message': {'content': '', 'tool_calls': [{'id': 'fixture'}]}}]}
        client = FreepiClient('outline', 'session-a', lambda: cfg, gate,
                              post=lambda *a, **k: ToolResponse())
        with self.assertRaisesRegex(FreepiUnavailable, 'unsupported response'):
            client.create(messages=[{'role': 'user', 'content': 'synthetic fixture'}])


if __name__ == '__main__':
    unittest.main()
