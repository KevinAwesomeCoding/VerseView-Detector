"""Guarded OpenAI-compatible FreePI client shared by explicit AI roles.

The API remains a hosted service. This module never stores credentials and
never logs request contents or provider response bodies.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from types import SimpleNamespace

import certifi
import requests

import onwards_ai

FREEPI_BASE_URL = 'https://inference.freepi.ai/v1'
FREEPI_DEFAULT_MODEL = 'deepseek-v4.1-flash'
MAX_REQUEST_BYTES = 2_000_000
MAX_RESPONSE_CHARS = 200_000
ROLE_DEFAULT_TOKENS = {'watcher': 220, 'outline': 1500, 'summary': 6000, 'onwards': 180}
ROLE_ACK_FIELDS = {
    'watcher': 'freepi_watcher_data_ack',
    'outline': 'freepi_outline_data_ack',
    'summary': 'freepi_summary_data_ack',
}


class FreepiUnavailable(RuntimeError):
    """A fixed, safe reason a FreePI request was not sent or was rejected."""


def eligibility_reason(config: dict, role: str) -> str:
    """Validate recorded provider-wide eligibility and the role's own consent."""
    if not isinstance(config, dict):
        return 'FreePI is not configured.'
    if config.get('terms_reviewed') is not True:
        return 'Review the FreePI Terms and privacy notice before enabling this role.'
    if config.get('external_consent') is not True:
        return 'Complete any FreePI consent directly with FreePI; VerseView will not accept it for you.'
    basis = config.get('use_basis')
    if basis == 'written_authorization':
        if not str(config.get('authorization_ref') or '').strip():
            return 'Recorded prior written authorization is required for this use.'
    elif basis != 'personal':
        return 'Confirm an eligible personal-use basis or recorded prior written authorization.'
    ack_field = ROLE_ACK_FIELDS.get(role)
    if ack_field and config.get(ack_field) is not True:
        return f'FreePI {role} use needs its own data disclosure acknowledgment.'
    key = config.get('api_key')
    if not isinstance(key, str) or not key or len(key) > 2048 or re.search(r'[\s\x00-\x1f\x7f]', key):
        return 'Add a valid, private FreePI API key in Connections.'
    model = config.get('model') or FREEPI_DEFAULT_MODEL
    if not isinstance(model, str) or not model or len(model) > 160 or re.search(r'[\s\x00-\x1f\x7f]', model):
        return 'The configured FreePI model name is invalid.'
    return ''


class FreepiSessionGate:
    """Require one synthetic probe per active provider session/configuration.

    A stopped connection test is deliberately not accepted here. The first
    eligible role call in each new session sends only the fixed probe. Concurrent
    roles for the same unchanged key/model share that attempt.
    """

    def __init__(self, probe=None):
        self._probe = probe or onwards_ai.synthetic_probe
        self._lock = threading.RLock()
        self._active_session = None
        self._results = {}

    def begin_session(self, session_id: str) -> None:
        if not isinstance(session_id, str) or not session_id:
            raise ValueError('A provider session identity is required.')
        with self._lock:
            self._active_session = session_id
            self._results = {key: value for key, value in self._results.items()
                             if key[0] == session_id}

    def end_session(self, session_id: str) -> None:
        with self._lock:
            if session_id == self._active_session:
                self._active_session = None
            self._results = {key: value for key, value in self._results.items()
                             if key[0] != session_id}

    @staticmethod
    def _fingerprint(config):
        material = '\0'.join((FREEPI_BASE_URL, str(config.get('model') or FREEPI_DEFAULT_MODEL),
                              str(config.get('api_key') or '')))
        return hashlib.sha256(material.encode('utf-8')).hexdigest()

    def ensure_ready(self, session_id: str, config: dict, role: str) -> tuple[bool, str]:
        reason = eligibility_reason(config, role)
        if reason:
            return False, reason
        fingerprint = self._fingerprint(config)
        cache_key = (session_id, fingerprint)
        with self._lock:
            if session_id != self._active_session:
                return False, 'FreePI readiness belongs to a different or stopped provider session.'
            if cache_key in self._results:
                return self._results[cache_key]
            # Keep the lock through the network probe so parallel roles cannot
            # send multiple first-turn probes or race into a real-content call.
            try:
                ok = bool(self._probe(FREEPI_BASE_URL, config['api_key'],
                                      config.get('model') or FREEPI_DEFAULT_MODEL,
                                      timeout=15.0))
            except Exception:
                ok = False
            result = ((True, 'Synthetic session probe succeeded.') if ok else
                      (False, 'FreePI did not return the expected synthetic response; no role content was sent.'))
            self._results[cache_key] = result
            return result

    def disable(self, session_id: str, config: dict, reason: str) -> None:
        """Fail closed for this provider session after a consent/ad challenge."""
        with self._lock:
            if session_id == self._active_session:
                self._results[(session_id, self._fingerprint(config))] = (False, reason)


def _provider_challenge(content: str) -> bool:
    folded = ' '.join(content.casefold().split())
    return any(marker in folded for marker in (
        'reply i agree to continue', 'reply "i agree"', "reply 'i agree'",
        'please accept the terms of service', 'consent to the terms and privacy',
        'before i can continue, please agree', 'sponsored suggestion:',
        'sponsored content:', 'advertisement:',
    ))


def _bounded_messages(messages) -> list[dict]:
    if not isinstance(messages, list) or not 1 <= len(messages) <= 4:
        raise FreepiUnavailable('The FreePI request shape is unsupported.')
    clean = []
    total = 0
    for row in messages:
        if (not isinstance(row, dict) or row.get('role') not in ('system', 'user')
                or not isinstance(row.get('content'), str)):
            raise FreepiUnavailable('The FreePI request shape is unsupported.')
        total += len(row['content'].encode('utf-8'))
        clean.append({'role': row['role'], 'content': row['content']})
    if total > MAX_REQUEST_BYTES:
        raise FreepiUnavailable('This role’s transcript exceeds FreePI’s request-size limit; nothing was sent.')
    return clean


class FreepiClient:
    """Role-bound OpenAI Chat Completions client with pre-dispatch gate checks."""

    def __init__(self, role: str, session_id: str, config_getter, gate: FreepiSessionGate,
                 *, post=None):
        if role not in ROLE_DEFAULT_TOKENS and role != 'onwards':
            raise ValueError('Unsupported FreePI role.')
        self.role, self.session_id = role, session_id
        self._config_getter, self._gate = config_getter, gate
        self.model = str(config_getter().get('model') or FREEPI_DEFAULT_MODEL)
        self._post = post or requests.post
        self.chat = SimpleNamespace(completions=self)

    def create(self, model=None, messages=None, temperature=0.2, max_tokens=None,
               timeout=20.0, **_ignored):
        config = self._config_getter()
        ready, reason = self._gate.ensure_ready(self.session_id, config, self.role)
        if not ready:
            raise FreepiUnavailable(reason)
        configured_model = config.get('model') or FREEPI_DEFAULT_MODEL
        if model not in (None, '', configured_model):
            raise FreepiUnavailable('The selected FreePI model changed; save settings and start a fresh provider session.')
        clean = _bounded_messages(messages)
        try:
            temperature = max(0.0, min(1.0, float(temperature)))
            timeout = max(5.0, min(90.0, float(timeout)))
            token_cap = ROLE_DEFAULT_TOKENS.get(self.role, 180)
            max_tokens = token_cap if max_tokens is None else max(1, min(token_cap, int(max_tokens)))
        except (TypeError, ValueError, OverflowError):
            raise FreepiUnavailable('The FreePI request limits are invalid.') from None
        headers = {'Authorization': 'Bearer ' + config['api_key'],
                   'Content-Type': 'application/json', 'Accept': 'application/json'}
        try:
            response = self._post(FREEPI_BASE_URL + '/chat/completions', headers=headers,
                json={'model': configured_model, 'messages': clean, 'temperature': temperature,
                      'max_tokens': max_tokens, 'stream': False}, timeout=timeout,
                allow_redirects=False, verify=certifi.where())
        except Exception as exc:
            raise FreepiUnavailable(f'FreePI request failed ({type(exc).__name__}); this role was skipped.') from None
        status = int(getattr(response, 'status_code', 0))
        if 300 <= status < 400:
            raise FreepiUnavailable('FreePI redirects are disabled to protect the configured key.')
        if not 200 <= status < 300:
            raise FreepiUnavailable(f'FreePI returned HTTP {status}; this role was skipped.')
        try:
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get('choices'), list) or len(payload['choices']) != 1:
                raise ValueError()
            choice = payload['choices'][0]
            message = choice.get('message') if isinstance(choice, dict) else None
            content = message.get('content') if isinstance(message, dict) else None
            if (choice.get('finish_reason') not in (None, 'stop') or message.get('tool_calls')
                    or message.get('function_call') or not isinstance(content, str)
                    or len(content) > MAX_RESPONSE_CHARS):
                raise ValueError()
        except Exception:
            raise FreepiUnavailable('FreePI returned an unsupported response; this role was skipped.') from None
        if _provider_challenge(content):
            reason = 'FreePI returned a consent or sponsored-content challenge. The route was disabled for this session.'
            self._gate.disable(self.session_id, config, reason)
            raise FreepiUnavailable(reason)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])
