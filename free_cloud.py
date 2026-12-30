"""Opt-in, fail-closed cloud routing with a bounded explicit Auto fallback.

The local ledger is shared by streams, roles and processes using this profile.
It contains numeric usage only, never prompts, replies, keys or account IDs.
Published limits are ceilings, not entitlement checks: activation also requires
an explicit confirmation of a recurring free account in private settings.
"""
from collections import OrderedDict
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import threading
import time
from types import SimpleNamespace

import certifi
import requests

log = logging.getLogger(__name__)
GROQ_MODEL = 'qwen/qwen3.8-27b'
CF_WATCHER_MODEL = '@cf/ibm-granite/granite-4.0-h-micro'
RETIRED_MODELS = {
    ('cloudflare', '@cf/qwen/qwen3-30b-a3b-fp8'):
        'Cloudflare retired this model (HTTP 410). Choose a current model in Cloud providers.',
    ('cloudflare', '@cf/meta/llama-3.1-8b-instruct-fp8-fast'):
        'Cloudflare retired this model (HTTP 410). Choose a current model in Cloud providers.',
}
DEFAULT_ROUTES = {
    'verse': ('groq', GROQ_MODEL),
    'onwards': ('groq', GROQ_MODEL),
    'watcher': ('cloudflare', CF_WATCHER_MODEL),
    'outline': ('gemini', 'gemini-3.5-flash-lite'),
    'summary': ('gemini', 'gemini-3.5-flash-lite'),
    'translation': ('groq', GROQ_MODEL),
}
AUTO_ROLES = frozenset({'verse', 'onwards', 'watcher', 'translation', 'outline', 'summary'})
AUTO_CATALOG = {
    ('local', 'configured'): ('', 'local'),
    ('groq', GROQ_MODEL): ('groq_api_key', 'chat'),
    ('groq', 'openai/gpt-oss-20b'): ('groq_api_key', 'chat'),
    ('cloudflare', CF_WATCHER_MODEL): ('cloudflare_api_token', 'chat'),
    ('cloudflare', '@cf/google/gemma-4-26b-a4b-it'): ('cloudflare_api_token', 'chat'),
    ('cloudflare', '@cf/openai/gpt-oss-20b'): ('cloudflare_api_token', 'chat'),
    ('gemini', 'gemini-3.5-flash-lite'): ('gemini_api_key', 'chat'),
    ('gemini', 'gemini-3.8-flash'): ('gemini_api_key', 'chat'),
    ('openrouter', 'google/gemma-4-26b-a4b-it:free'): ('openrouter_api_key', 'chat'),
}
# Source links and account observations: docs/FREE_CLOUD_API_AUDIT.md.
# (context, RPM, RPD, TPM, TPD, input/output neurons per million tokens)
MODELS = {
    # Groq's public free-plan ceiling; account-specific limits may be lower and
    # are therefore constrained further by user settings/response headers.
    ('groq', GROQ_MODEL): (131072, 10, 100, 8000, 200000, 0, 0),
    ('groq', 'openai/gpt-oss-20b'): (131072, 10, 100, 8000, 200000, 0, 0),
    # Cloudflare retired both prior default watcher candidates on 2026-11-20.
    # Granite 4.0 H Micro is currently listed and has a 131K context window.
    # Its neuron cost is used for the shared 10K/day free allocation estimate.
    ('cloudflare', CF_WATCHER_MODEL): (131000, 30, 2000, 100000, 1000000, 1542, 10158),
    ('cloudflare', '@cf/google/gemma-4-26b-a4b-it'): (256000, 30, 2000, 100000, 1000000, 9091, 27273),
    ('cloudflare', '@cf/openai/gpt-oss-20b'): (128000, 30, 2000, 100000, 1000000, 18182, 27273),
    ('gemini', 'gemini-3.5-flash-lite'): (1048576, 15, 500, 250000, 2000000, 0, 0),
    ('gemini', 'gemini-3.8-flash'): (1048576, 5, 20, 250000, 2000000, 0, 0),
    # Local safety ceilings only; actual OpenRouter account limits are dynamic.
    ('openrouter', 'google/gemma-4-26b-a4b-it:free'): (131072, 20, 50, 10000, 100000, 0, 0),
    ('openrouter', 'meta-llama/llama-3.3-70b-instruct:free'): (131072, 20, 50, 10000, 100000, 0, 0),
}
OUTPUT_CAPS = {'verse': 48, 'onwards': 180, 'watcher': 220, 'translation': 256,
               'outline': 1500, 'summary': 6000}
ROLE_DAILY_CAPS = {'verse': 1000, 'onwards': 1000, 'watcher': 1200, 'translation': 300,
                   'outline': 120, 'summary': 20}
LIVE_PRIORITY_ROLES = frozenset({'verse', 'onwards'})
LIVE_RESERVE_FRACTION = 0.10


class CloudError(RuntimeError):
    """Only constructed from safe fixed text; raw HTTP exceptions never escape."""
    def __init__(self, kind, detail):
        self.kind = kind
        super().__init__(detail)


def response(content, usage=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
                           usage=usage or {})


def input_bound(messages):
    """Conservative UTF-8 byte bound, including chat framing; not a tokenizer.

    Deliberately less permissive for Malayalam than chars/4. Gemini summaries
    additionally use countTokens; complete transcripts are never truncated.
    """
    return 32 + sum(32 + len(m['content'].encode('utf-8')) for m in messages)


@dataclass(frozen=True)
class Limits:
    rpm: int
    rpd: int
    tpm: int
    tpd: int
    neurons: float = 9000  # leave 10% of Cloudflare's 10K allocation unused


def reserved_capacity(limits, role):
    """Return (requests/day, tokens/day, requests/minute, tokens/minute) held for live work."""
    if role in LIVE_PRIORITY_ROLES:
        return (0, 0, 0, 0)
    fraction = LIVE_RESERVE_FRACTION
    return (math.ceil(limits.rpd * fraction), math.ceil(limits.tpd * fraction),
            math.ceil(limits.rpm * fraction), math.ceil(limits.tpm * fraction))


class UsageLedger:
    def __init__(self, path, clock=time.time):
        self.path, self.clock = str(path), clock
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS calls '
                       '(id INTEGER PRIMARY KEY, ts REAL, provider TEXT, model TEXT, '
                       'role TEXT, inp INTEGER, out INTEGER, neurons REAL, requests INTEGER NOT NULL DEFAULT 1)')
            columns = {row[1] for row in db.execute('PRAGMA table_info(calls)')}
            if 'requests' not in columns:
                db.execute('ALTER TABLE calls ADD COLUMN requests INTEGER NOT NULL DEFAULT 1')
            db.execute('CREATE TABLE IF NOT EXISTS holds '
                       '(provider TEXT, model TEXT, until REAL, kind TEXT, '
                       'PRIMARY KEY(provider,model))')
            db.execute('CREATE TABLE IF NOT EXISTS remaining '
                       '(provider TEXT PRIMARY KEY, ts REAL, requests INTEGER, tokens INTEGER)')

    def connect(self):
        return sqlite3.connect(self.path, timeout=5)

    def reserve(self, provider, model, role, inp, out, neurons, limits, watcher_gap=10, requests=1):
        requests = max(1, int(requests))
        now = self.clock()
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('DELETE FROM calls WHERE ts < ?', (now - 172800,))
            hold = db.execute('SELECT until,kind FROM holds WHERE provider=? AND model=?',
                              (provider, model)).fetchone()
            if hold and hold[0] > now:
                raise CloudError(hold[1], f'{provider}: {hold[1]} hold; check account or wait '
                                 f'{math.ceil(hold[0]-now)} seconds before another attempt.')
            rows = db.execute('SELECT ts,provider,model,role,inp+out,neurons,requests FROM calls '
                              'WHERE ts > ?', (now - 86400,)).fetchall()
            pool = [r for r in rows if r[1] == provider and
                    (provider in ('groq', 'cloudflare', 'openrouter') or r[2] == model)]
            minute = [r for r in pool if r[0] > now - 60]
            # These are rolling 24h caps, intentionally conservative across each
            # provider's differing calendar reset time. Stops/starts don't refill.
            reserve_req, reserve_tok, reserve_rpm, reserve_tpm = reserved_capacity(limits, role)
            remote = db.execute('SELECT ts,requests,tokens FROM remaining WHERE provider=?', (provider,)).fetchone()
            if remote:
                # Groq headers report RPD remaining and TPM remaining. Keep the
                # observation for 24h / 60s respectively, including other apps'
                # consumption. Deduct subsequent local reservations as well.
                after = [r for r in pool if r[0] >= remote[0]]
                if (now - remote[0] < 86400 and remote[1] is not None and
                        remote[1] - sum(r[6] for r in after) < reserve_req + requests):
                    raise CloudError('quota', f'{provider}: server-reported daily capacity is reserved or exhausted.')
                if (now - remote[0] < 60 and remote[2] is not None and
                        remote[2] - sum(r[4] for r in after) < inp + out + reserve_tpm):
                    raise CloudError('rate', f'{provider}: server-reported minute capacity is reserved or exhausted.')
            if (sum(r[6] for r in pool) + requests > limits.rpd - reserve_req or
                    sum(r[4] for r in pool) + inp + out > limits.tpd - reserve_tok or
                    (provider == 'cloudflare' and sum(r[5] for r in pool) + neurons > limits.neurons)):
                raise CloudError('quota', f'{provider}: daily free budget reached; optional work paused. '
                                 'Wait for usage to age out; do not add billing or rotate keys.')
            if (sum(r[6] for r in minute) + requests > limits.rpm - reserve_rpm or
                    sum(r[4] for r in minute) + inp + out > limits.tpm - reserve_tpm):
                raise CloudError('rate', f'{provider}: minute budget reached; wait for capacity. '
                                 'Verse capacity is reserved before optional work.')
            if sum(r[6] for r in rows if r[3] == role) + requests > ROLE_DAILY_CAPS[role]:
                raise CloudError('quota', f'{role}: daily feature cap reached; wait before generating more.')
            if role == 'watcher' and any(r[3] == 'watcher' and r[0] > now - watcher_gap for r in rows):
                raise CloudError('rate', 'Watcher global dispatch limit: wait for the next slot across both streams.')
            cur = db.execute('INSERT INTO calls(ts,provider,model,role,inp,out,neurons,requests) '
                             'VALUES(?,?,?,?,?,?,?,?)', (now, provider, model, role, inp, out, neurons, requests))
            return cur.lastrowid

    def reconcile(self, reservation, inp, out, neurons):
        with closing(self.connect()) as db, db:
            db.execute('UPDATE calls SET inp=?,out=?,neurons=? WHERE id=?',
                       (inp, out, neurons, reservation))

    def hold(self, provider, model, seconds, kind):
        with closing(self.connect()) as db, db:
            db.execute('INSERT OR REPLACE INTO holds VALUES(?,?,?,?)',
                       (provider, model, self.clock() + seconds, kind))

    def observe_groq(self, headers):
        def integer(name):
            try: return max(0, int(headers[name]))
            except (ValueError, TypeError, KeyError): return None
        remaining_requests = integer('x-ratelimit-remaining-requests')
        tokens = integer('x-ratelimit-remaining-tokens')
        if remaining_requests is not None or tokens is not None:
            with closing(self.connect()) as db, db:
                db.execute('INSERT OR REPLACE INTO remaining VALUES(?,?,?,?)',
                           ('groq', self.clock(), remaining_requests, tokens))

    def budget_snapshot(self, provider, model, limits):
        now = self.clock()
        with closing(self.connect()) as db:
            rows = db.execute('SELECT ts,inp+out,requests FROM calls WHERE provider=? AND ts>? '
                              + ('' if provider in ('groq', 'cloudflare', 'openrouter') else 'AND model=? ')
                              + 'ORDER BY ts', (provider, now - 86400) if provider in ('groq', 'cloudflare', 'openrouter')
                              else (provider, now - 86400, model)).fetchall()
            report = db.execute('SELECT ts,requests,tokens FROM remaining WHERE provider=?', (provider,)).fetchone()
        req_reserve, tok_reserve, _, _ = reserved_capacity(limits, 'optional')
        local_requests = max(0, limits.rpd - req_reserve - sum(row[2] for row in rows))
        local_tokens = max(0, limits.tpd - tok_reserve - sum(row[1] for row in rows))
        return {'basis': 'estimated', 'requests_remaining': local_requests,
                'tokens_remaining': local_tokens,
                'rolling_reset_at': rows[0][0] + 86400 if rows else None,
                'reported_requests_remaining': report[1] if report and now-report[0] < 86400 else None,
                'reported_tokens_remaining': report[2] if report and now-report[0] < 60 else None,
                'reported_at': report[0] if report else None}


class FreeCloudRouter:
    def __init__(self, config, credentials, ledger, post=requests.post, clock=time.time, local_complete=None):
        self.config, self.credentials, self.ledger = config or {}, credentials, ledger
        self.post, self.clock = post, clock
        self.local_complete = local_complete
        self.lock, self.cache = threading.RLock(), OrderedDict()
        self.role_locks = {role: threading.Lock() for role in DEFAULT_ROUTES}
        self.last_status = {}

    def handles(self, role):
        return (self.config.get('free_profile', True) is True or
                role in self.config.get('auto_roles', []))

    def _auto_candidates(self, role, language):
        raw = self.config.get('auto_routes', {}).get(role, [])
        if not isinstance(raw, list):
            raise CloudError('config', 'Auto route list is invalid; review saved provider priorities.')
        result = []
        for pair in raw:
            if not isinstance(pair, str) or '|' not in pair:
                continue
            provider, model = pair.split('|', 1)
            item = (provider, model)
            if item not in AUTO_CATALOG or (provider != 'local' and item not in MODELS):
                continue
            if item in RETIRED_MODELS:
                continue
            if item not in result:
                result.append(item)
        if not result:
            raise CloudError('config', f'{role}: Auto has no reviewed free model for this language. Choose a fixed route or update priorities.')
        return result

    def route(self, role, language=''):
        if role not in DEFAULT_ROUTES:
            raise CloudError('config', 'Unknown AI feature route.')
        auto = role in self.config.get('auto_roles', []) and self.config.get('free_profile') is not True
        if auto:
            candidates = self._auto_candidates(role, language)
            provider, model = candidates[0]
        else:
            candidates = None
            malayalam_watcher = role == 'watcher' and str(language).lower().startswith('ml')
            route_key = 'watcher_malayalam' if malayalam_watcher else role
            route = self.config.get('routes', {}).get(route_key, {})
            provider, model = ('groq', GROQ_MODEL) if malayalam_watcher else DEFAULT_ROUTES[role]
            provider, model = route.get('provider', provider), route.get('model', model)
        return self._validate_route(role, provider, model, auto)

    def _validate_route(self, role, provider, model, auto=False):
        if (provider, model) in RETIRED_MODELS:
            raise CloudError('retired', RETIRED_MODELS[(provider, model)])
        if (provider, model) not in MODELS and provider != 'local':
            raise CloudError('model', 'This provider/model is outside the reviewed recurring-free allowlist.')
        if auto and f'{role}|{provider}' not in self.config.get('auto_permissions', []):
            raise CloudError('consent', f'{role}: confirm this provider may receive this feature’s text before enabling its Auto route.')
        if auto and provider != 'local' and role in self.config.get('local_only_roles', []):
            raise CloudError('local_only', f'{role}: a saved local-only choice blocks cloud Auto routes for this feature.')
        if provider == 'local':
            if not auto or model != 'configured':
                raise CloudError('model', 'Local Auto routing requires the configured local model.')
            return provider, model
        if auto and provider == 'gemini' and role not in self.config.get('gemini_eligible_roles', []):
            raise CloudError('consent', f'{role}: Gemini requires an explicit confirmation that this text is eligible under the selected account terms.')
        if provider not in self.config.get('verified_free_providers', []):
            raise CloudError('entitlement', f'{provider}: confirm recurring free plan, project/model quotas '
                             'and credential ownership before enabling this route.')
        credential_name = AUTO_CATALOG.get((provider, model), (provider,))[0]
        if not self.credentials.get(provider) and not self.credentials.get(credential_name):
            raise CloudError('auth', f'{provider}: configure the private API credential before enabling this route.')
        if provider == 'cloudflare' and not re.fullmatch('[0-9a-fA-F]{32}',
                str(self.credentials.get('cloudflare_account_id', ''))):
            raise CloudError('auth', 'Cloudflare: configure the correct account ID and a Workers AI scoped token.')
        return provider, model

    def available(self, role):
        if not self.handles(role):
            return False
        try:
            self.route(role)
            return True
        except CloudError as exc:
            self.status(role, exc)
            return False

    def status(self, role, exc):
        value = {'kind': exc.kind, 'message': str(exc)}
        with self.lock:
            changed = self.last_status.get(role) != value
            self.last_status[role] = value
        if changed:
            log.warning('Free cloud %s: %s', role, exc)

    def snapshot(self):
        with self.lock:
            return {role: dict(value) for role, value in self.last_status.items()}

    def _json(self, provider, model, url, headers, body, timeout):
        operation = 'token count' if url.endswith(':countTokens') else 'completion'
        try:
            result = self.post(url, headers=headers, json=body, timeout=timeout,
                               verify=certifi.where(), allow_redirects=False)
        except requests.RequestException:
            raise CloudError('transport', f'{provider} {operation}: connection failed; check network/TLS and try manually.') from None
        if result.status_code != 200:
            code = result.status_code
            kind = {401: 'auth', 403: 'permission', 402: 'quota', 404: 'model',
                    410: 'retired', 429: 'rate'}.get(code, 'transport')
            # Only inspect provider text for classification; never include it in logs.
            if code == 429 and any(t in result.text.lower() for t in ('quota', 'daily', 'per day', 'exhausted')):
                kind = 'quota'
            try:
                delay = max(60, min(86400, float(result.headers.get('retry-after', '60'))))
            except (ValueError, TypeError):
                delay = 60
            if kind in ('auth', 'permission', 'model', 'retired', 'quota'):
                delay = 86400
            self.ledger.hold(provider, model, delay, kind)
            hint = {'auth': 'check the credential', 'permission': 'check project/model permissions',
                    'model': 'check current model availability', 'retired': 'choose a current model in Cloud providers',
                    'quota': 'wait for the free quota reset',
                    'rate': 'wait for the rate limit reset'}.get(kind, 'check provider/network status')
            raise CloudError(kind, f'{provider} {operation}: HTTP {code}; {hint}. No provider-specific retry was made.')
        if provider == 'groq':
            self.ledger.observe_groq(result.headers)
        try:
            return result.json()
        except (ValueError, TypeError):
            raise CloudError('invalid', f'{provider}: response was not valid JSON.') from None

    def complete(self, role, messages, temperature=0.1, max_tokens=None, cache_key=None, language='', request_timeout=None,
                 cancellation_check=None):
        deadline = time.monotonic() + max(1.0, min(90.0, float(request_timeout or (90 if role == 'summary' else 30))))
        acquired = False
        try:
            # A timed-out watcher executor may still be finishing its HTTP call.
            # Do not queue another cloud call behind it (or issue it after Stop).
            remaining = deadline - time.monotonic()
            if cancellation_check and cancellation_check():
                raise CloudError('cancelled', f'{role}: request became stale before dispatch.')
            acquired = (self.role_locks[role].acquire(blocking=False) if role == 'watcher'
                        else self.role_locks[role].acquire(timeout=max(0.0, remaining)))
            if not acquired:
                raise CloudError('busy', f'{role}: previous request is still finishing; this cycle was skipped.')
            return self._complete(role, messages, temperature, max_tokens, cache_key, language, deadline,
                                  cancellation_check)
        except CloudError as exc:
            self.status(role, exc)
            raise
        except (sqlite3.Error, OSError):
            exc = CloudError('budget', 'Free usage ledger unavailable; repair the profile before making cloud calls.')
            self.status(role, exc)
            raise exc from None
        finally:
            if acquired:
                self.role_locks[role].release()

    def _complete(self, role, messages, temperature, max_tokens, cache_key, language, deadline, cancellation_check=None):
        auto = role in self.config.get('auto_roles', []) and self.config.get('free_profile') is not True
        candidates = self._auto_candidates(role, language) if auto else [self.route(role, language)]
        last_error = None
        fallback_reason = None
        for index, (candidate_provider, candidate_model) in enumerate(candidates[:2] if auto else candidates):
            try:
                if cancellation_check and cancellation_check():
                    raise CloudError('cancelled', f'{role}: session changed; no further provider request was sent.')
                if time.monotonic() >= deadline:
                    raise CloudError('timeout', 'AI request deadline expired before dispatch; no fallback was attempted.')
                result = self._complete_route(role, messages, temperature, max_tokens, cache_key, language,
                                              candidate_provider, candidate_model, auto, deadline)
                if fallback_reason:
                    with self.lock:
                        self.last_status[role]['fallback_reason'] = fallback_reason
                        self.last_status[role]['fallback_from'] = f'{candidates[0][0]}/{candidates[0][1]}'
                return result
            except CloudError as exc:
                last_error = exc
                # A single fallback is allowed only for a transient/service or
                # model-specific failure. Consent, auth, quota, malformed output,
                # negative results and other safety outcomes never switch routes.
                if (not auto or index != 0 or exc.kind not in ('rate', 'transport', 'model')
                        or (cancellation_check and cancellation_check())
                        or len(candidates) < 2 or time.monotonic() >= deadline):
                    raise
                next_provider = candidates[1][0]
                if next_provider == candidate_provider and exc.kind != 'model':
                    raise
                fallback_reason = exc.kind
                log.warning('AI Auto %s route skipped: %s/%s (%s); one explicit fallback will be tried.',
                            role, candidate_provider, candidate_model, exc.kind)
        raise last_error or CloudError('route', 'No eligible AI route was available.')

    def _complete_route(self, role, messages, temperature, max_tokens, cache_key, language,
                        candidate_provider, candidate_model, auto, deadline):
        provider, model = self._validate_route(role, candidate_provider, candidate_model, auto)
        cap = min(OUTPUT_CAPS[role], max_tokens or OUTPUT_CAPS[role])
        signature = hashlib.sha256(json.dumps([provider, model, role, temperature, cap,
                    cache_key if cache_key is not None else messages], sort_keys=True).encode()).hexdigest()
        # Calls for a role share a lock across streams. Verse has its own lock.
        # Cached content is memory-only and bounded to 64 results.
        with self.lock:
            cached = self.cache.get(signature)
            ttl = 86400 if role == 'summary' else 40
            if cached and self.clock() - cached[0] < ttl:
                return response(cached[1], {'cached': True})
        if provider == 'local':
            if self.local_complete is None:
                raise CloudError('local', f'{role}: configured local model is unavailable; no cloud route was selected.')
            try:
                result = self.local_complete(role, messages, temperature, cap, deadline)
                content = result.choices[0].message.content
            except CloudError:
                raise
            except Exception:
                raise CloudError('transport', f'{role}: local model request failed; check its configured endpoint/model.') from None
            if not isinstance(content, str) or not content.strip():
                raise CloudError('invalid', f'{role}: local model returned no usable text.')
            with self.lock:
                self.last_status[role] = {'kind':'ok','provider':'local','model':getattr(result,'model','configured'),
                                          'usage_basis':'local','message':f'Local model completed for {role}.'}
                self.cache[signature] = (self.clock(), content)
            return response(content, {'local':True})
        context, rpm, rpd, tpm, tpd, ni, no = MODELS[(provider, model)]
        # A user can lower ceilings, never raise the reviewed free limits.
        limits = self.config.get('limits', {}).get(provider, {})
        limit = Limits(*(min(v, max(1, int(limits.get(k, v)))) for k, v in
                         [('rpm', rpm), ('rpd', rpd), ('tpm', tpm), ('tpd', tpd)]))
        inp = input_bound(messages)
        counted_summary = provider == 'gemini' and role == 'summary'
        if not counted_summary and (inp + cap > context or inp + cap > limit.tpm):
            raise CloudError('context', f'{provider}: complete input exceeds the conservative context/minute '
                             'budget. Shorten the input or explicitly select another verified free route; no text was dropped.')
        if counted_summary:
            # Reserve the entire permissible input budget while countTokens is
            # in flight. An actual token count can admit a long bilingual input
            # that the UTF-8 byte bound alone would conservatively reject.
            reserve_tpm = reserved_capacity(limit, role)[3]
            inp = min(inp, max(0, min(context, limit.tpm - reserve_tpm) - cap))
        neurons = (inp * ni + cap * no) / 1000000
        reservation = self.ledger.reserve(provider, model, role, inp, cap, neurons, limit,
                                         max(10, float(self.config.get('watcher_min_gap', 20))),
                                         requests=2 if counted_summary else 1)
        credential_name = AUTO_CATALOG.get((provider, model), (None,))[0]
        key = self.credentials.get(provider) or self.credentials.get(credential_name)
        headers = {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
        body = {'model': model, 'messages': messages, 'temperature': temperature, 'max_tokens': cap}
        timeout = max(0.1, min(90 if role == 'summary' else 30, deadline - time.monotonic()))
        if provider == 'gemini':
            headers = {'x-goog-api-key': key, 'Content-Type': 'application/json'}
            root = 'https://generativelanguage.googleapis.com/v1beta/models/' + model
            contents = [{'role': 'user' if m['role'] != 'assistant' else 'model',
                         'parts': [{'text': m['content']}]} for m in messages if m['role'] != 'system']
            system = '\n'.join(m['content'] for m in messages if m['role'] == 'system')
            native = {'contents': contents}
            if system:
                native['systemInstruction'] = {'parts': [{'text': system}]}
            if role == 'summary':
                counted = self._json(provider, model, root + ':countTokens', headers,
                                     {'generateContentRequest': {'model': 'models/' + model, **native}},
                                     max(0.1, min(timeout, deadline - time.monotonic())))
                total = counted.get('totalTokens')
                if type(total) is not int or total + cap > min(context, limit.tpm):
                    raise CloudError('context', 'Gemini: token count missing or complete transcript exceeds limits.')
                self.ledger.reconcile(reservation, total, cap, 0)
            native['generationConfig'] = {'temperature': temperature, 'maxOutputTokens': cap,
                'thinkingConfig': {'thinkingLevel': 'MINIMAL' if model.endswith('flash-lite') else 'LOW'}}
            if time.monotonic() >= deadline:
                raise CloudError('timeout', 'AI request deadline expired before generation; no fallback was attempted.')
            data = self._json(provider, model, root + ':generateContent', headers, native,
                              max(0.1, min(timeout, deadline - time.monotonic())))
            actual_model, actual_endpoint = model, None
            try:
                candidate = data['candidates'][0]
                if candidate.get('finishReason') != 'STOP':
                    raise CloudError('incomplete', 'Gemini: blocked or truncated output; result was not accepted.')
                content = ''.join(p.get('text', '') for p in candidate['content']['parts'] if not p.get('thought'))
                usage = data.get('usageMetadata', {})
                actual_in = usage.get('promptTokenCount')
                actual_out = usage.get('candidatesTokenCount', 0) + usage.get('thoughtsTokenCount', 0)
            except (KeyError, IndexError, TypeError):
                raise CloudError('invalid', 'Gemini: no usable text completion.') from None
        else:
            if provider == 'groq':
                url = 'https://api.groq.com/openai/v1/chat/completions'
                body['reasoning_effort'] = 'none'
            elif provider == 'cloudflare':
                account = self.credentials['cloudflare_account_id']
                url = f'https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions'
                if model == '@cf/qwen/qwen3-30b-a3b-fp8':
                    # Cloudflare's Qwen chat template supports /no_think.
                    body['messages'] = [*messages, {'role': 'user', 'content': '/no_think'}]
            else:
                url = 'https://openrouter.ai/api/v1/chat/completions'
                body['provider'] = {'data_collection': 'deny', 'zdr': True, 'allow_fallbacks': False}
            data = self._json(provider, model, url, headers, body,
                              max(0.1, min(timeout, deadline - time.monotonic())))
            actual_model = data.get('model', model) if isinstance(data, dict) else model
            actual_endpoint = data.get('provider_name') if provider == 'openrouter' and isinstance(data, dict) else None
            try:
                choice = data['choices'][0]
                if choice.get('finish_reason') != 'stop':
                    raise CloudError('incomplete', f'{provider}: truncated output; result was not accepted.')
                content = choice['message']['content']
                usage = data.get('usage', {})
                actual_in, actual_out = usage.get('prompt_tokens'), usage.get('completion_tokens')
            except (KeyError, IndexError, TypeError):
                raise CloudError('invalid', f'{provider}: no usable text completion.') from None
        if not isinstance(content, str) or not content.strip():
            raise CloudError('invalid', f'{provider}: empty completion; result was not accepted.')
        if type(actual_in) is int and actual_in >= 0 and type(actual_out) is int and actual_out >= 0:
            self.ledger.reconcile(reservation, actual_in, actual_out,
                                  (actual_in * ni + actual_out * no) / 1000000)
        with self.lock:
            self.last_status[role] = {'kind': 'ok', 'provider': provider, 'model': actual_model,
                                      'endpoint': actual_endpoint,
                                      'usage_basis': ('reported' if type(actual_in) is int and type(actual_out) is int else 'estimated'),
                                      'budget': self.ledger.budget_snapshot(provider, model, limit),
                                      'message': f'{provider}/{model}: completed'}
            self.cache[signature] = (self.clock(), content)
            while len(self.cache) > 64:
                self.cache.popitem(last=False)
        return response(content, usage)

    def watcher_client(self):
        router = self
        class Completions:
            def create(self, model, messages, **kwargs):
                return router.complete('watcher', messages, **kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=Completions()), free_cloud=True)
