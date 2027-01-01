# -*- coding: utf-8 -*-
import sys, os
import certifi

# macOS SSL Certificate Fix — ensure all SDK-managed connections (AssemblyAI,
# Sarvam, Google Cloud, etc.) use the bundled certifi CA bundle.
os.environ["SSL_CERT_FILE"] = certifi.where()
os.environ["REQUESTS_CA_BUNDLE"] = certifi.where()

import contextvars

IS_WINDOWS = sys.platform.startswith("win")

import asyncio
import time
import re
import logging
import requests
import certifi
import threading
import datetime as _dt
import json
import uuid
import hashlib
from free_cloud import FreeCloudRouter, UsageLedger, CloudError
from observer_feed import begin as _observer_begin, emit as _observer_emit
from collections import deque
import subprocess
import shutil
import glob as _glob
from urllib.parse import urlsplit as _urlsplit

# ── Bot Bridge (Discord → Selenium) ──────────────────────────────────────────
try:
    from vv_bot_bridge import start_bot_bridge as _start_bot_bridge
except ImportError:
    _start_bot_bridge = None

# ── Contextual Verse Watcher (Part 1 module) ─────────────────────────────────
# Guarded so the engine still runs if the module is absent; when missing the
# whole feature stays dormant and the Suggestions panel simply stays empty.
try:
    from contextual_watcher import ContextualVerseWatcher, WatcherStatus, WatcherConfig
except ImportError:
    ContextualVerseWatcher = None
    WatcherStatus = None
    WatcherConfig = None

from parse_reference_eng import (parse_references as parse_eng,
                                 normalize_numbers_only as norm_eng, resolve_book as resolve_book_eng,
                                 set_spoken_numeral_mode, BOOK_CHAPTER_COUNTS)
from parse_reference_hindi import parse_references as parse_hindi, normalize_numbers_only as norm_hindi
from parse_reference_ml import (parse_references as parse_ml, normalize_numbers_only as norm_ml,
                                BOOKS_ML, normalize_chillu, normalize_romanized_ml,
                                parse_verse_jump)
from bible_fetcher import fetch_verse as multi_fetch, fetch_chapter as _fetch_chapter_raw

from stt_providers.deepgram_provider import DeepgramProvider
from stt_providers.assemblyai_provider import AssemblyAIProvider
from stt_providers.sarvam_provider import SarvamProvider
from stt_providers.gladia_provider import GladiaProvider
from stt_providers.google_cloud_provider import GoogleCloudProvider
from stt_providers.local_whisper_provider import LocalWhisperProvider
from stt_providers.azure_provider import AzureSpeechProvider
from stt_providers.ai4bharat_provider import AI4BharatProvider

def fetch_chapter_verses(book: str, chapter: str) -> list:
    """GUI-callable: returns [{num, text}] for the current translation."""
    return _fetch_chapter_raw(book, chapter, BIBLE_TRANSLATION)

# Default to English normalizer until set_language() is called
normalize_numbers_only = norm_eng


# ── GROQ CLIENT ───────────────────────────────────────────────────────────
# One model for Groq verse detection/semantic checks and existing Groq fallbacks.
# Qwen instruct mode keeps the bounded 48-token verse response free of reasoning.
GROQ_VERSE_MODEL = "qwen/qwen3.8-27b"
_free_cloud_router = None
_ai_auto_router = None
_freepi_gate = None
_freepi_session_id = ''
_freepi_config = {}
FREEPI_WATCHER_CLIENT = FREEPI_OUTLINE_CLIENT = FREEPI_SUMMARY_CLIENT = None
WATCHER_PROVIDER = 'groq'
FREEPI_OUTLINE_PROVIDER = FREEPI_SUMMARY_PROVIDER = 'inherit'


def _freepi_role_client(role, session_id=None):
    """Build a role-bound client for the current provider session."""
    if _cloud_router_for(role) or _freepi_gate is None:
        return None
    from freepi_client import FreepiClient
    active = session_id or _freepi_session_id
    return FreepiClient(role, active, lambda: dict(_freepi_config), _freepi_gate)


def _cloud_router_for(role):
    if _free_cloud_router:
        return _free_cloud_router
    if _ai_auto_router and _ai_auto_router.handles(role):
        return _ai_auto_router
    return None


def update_ai_auto(config, credentials):
    """Atomically replace prospective Auto settings without reconfiguring the sermon session."""
    global _ai_auto_router
    if _free_cloud_router:
        raise CloudError('session', 'The Free-only cloud profile is active. Stop before changing its shared routes.')
    prepared = dict(config or {})
    prepared['free_profile'] = False
    prepared['local_only_roles'] = ([role for role in ('verse','outline','summary')
                                    if _local_llm_active_for(role) and LOCAL_LLM_ON_FAILURE != 'fallback']
                                   + (['onwards'] if _local_llm_active_for('verse') and LOCAL_LLM_ON_FAILURE != 'fallback' else [])
                                   + (['watcher'] if WATCHER_PROVIDER == 'local' and LOCAL_LLM_ON_FAILURE != 'fallback' else []))
    if _ai_auto_router is None:
        _ai_auto_router = FreeCloudRouter(prepared, dict(credentials),
            UsageLedger(os.path.join(os.path.dirname(_log_file_path()), 'free-cloud-usage.sqlite3')),
            local_complete=_auto_local_completion)
    else:
        with _ai_auto_router.lock:
            _ai_auto_router.credentials = dict(credentials)
            _ai_auto_router.config = prepared
    if _verse_watcher is not None:
        primary, _, fallback, _ = _watcher_clients_for_provider(WATCHER_PROVIDER)
        _verse_watcher.set_clients(primary, fallback)
        if _verse_watcher._cfg is not None:
            _verse_watcher._cfg.global_dispatch_gap_sec = (
                max(10, float(prepared.get('watcher_min_gap', 20)))
                if _cloud_router_for('watcher') else 0)
    return True


def _auto_local_completion(role, messages, temperature, max_tokens, deadline):
    local_role = 'verse' if role == 'onwards' else role
    if not _local_llm_active_for(local_role):
        raise CloudError('local', f'{role}: local LLM is not enabled for this role.')
    client = _local_client_for(local_role)
    if client is None:
        raise CloudError('local', f'{role}: configured local model is unavailable.')
    remaining = max(0.1, deadline - time.monotonic())
    return client.chat.completions.create(model=client.model, messages=messages,
                                          temperature=temperature, max_tokens=max_tokens,
                                          timeout=remaining)


def free_cloud_status():
    status = _free_cloud_router.snapshot() if _free_cloud_router else {}
    if _ai_auto_router:
        status.update(_ai_auto_router.snapshot())
    return status


def _free_cloud_completion(role, **kwargs):
    router = _cloud_router_for(role)
    if not router:
        raise CloudError('configuration', 'Free cloud routing is not enabled.')
    return router.complete(role, **kwargs)
class _GroqResponse:
    class _Choice:
        class _Msg:
            def __init__(self, content): self.content = content
        def __init__(self, content): self.message = self._Msg(content)
    def __init__(self, content): self.choices = [self._Choice(content)]

class _GroqCompletions:
    def __init__(self, api_key): self._key = api_key

    def create(self, model, messages, temperature=0.2, max_tokens=None, **kw):
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        body    = {"model": model, "messages": messages, "temperature": temperature}
        if model == GROQ_VERSE_MODEL:
            body["reasoning_effort"] = "none"
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        for attempt in range(3):
            r = requests.post(  # type: ignore
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers, json=body, timeout=30, verify=certifi.where(),  # type: ignore
            )
            if r.status_code == 429:
                wait = min(2 ** attempt * 2, 8)
                logger.warning(f"⚠️ Groq rate limited (429) — retrying in {wait}s...")
                time.sleep(wait)
                continue
            r.raise_for_status()
            return _GroqResponse(r.json()["choices"][0]["message"]["content"])  # type: ignore
        raise RuntimeError("Groq API rate limit exceeded after 3 retries")

class _GroqChat:
    def __init__(self, api_key): self.completions = _GroqCompletions(api_key)

class _GroqClient:
    """Groq — ONLY used for extract_verse_with_llm (fast, fires every few seconds)."""
    def __init__(self, api_key): self.chat = _GroqChat(api_key)


# ── CEREBRAS CLIENT  (live outline + sermon summary fallback — gpt-oss-120b) ─
# Global circuit breaker for Cerebras to prevent flooding after a 429 error
_cerebras_circuit_breaker_until = 0.0
# Proactive throttle: minimum gap between Cerebras calls (5 req/min → 12s apart)
_cerebras_last_call_time        = 0.0
_CEREBRAS_MIN_INTERVAL          = 12.0  # seconds between calls
# Bug 2: lock so concurrent threads cannot both pass the throttle check before updating the timestamp
_cerebras_call_lock             = threading.Lock()
_live_outline_last_dispatch     = 0.0    # Bug 2: min gap between consecutive outline dispatches
_LIVE_OUTLINE_COOLDOWN          = 20.0   # Bug 2: seconds
_groq_outline_call_times: list  = []     # Bug 3: timestamps of recent Groq outline calls
_GROQ_OUTLINE_RPM_LIMIT         = 5      # Bug 3: suppress outline after 5 Groq calls within 60s

class _CerebrasCompletions:
    def __init__(self, api_key): self._key = api_key

    def create(self, model, messages, temperature=0.2, max_tokens=None, **kw):
        global _cerebras_circuit_breaker_until, _cerebras_last_call_time

        # Bug 2: Atomic slot reservation — acquire lock, check circuit breaker, reserve timestamp,
        # then sleep OUTSIDE the lock so other threads can compute their own wait.
        with _cerebras_call_lock:
            now = time.time()
            if now < _cerebras_circuit_breaker_until:
                remaining = int(_cerebras_circuit_breaker_until - now)
                raise RuntimeError(f"Cerebras circuit breaker active (retry in {remaining}s)")
            # Reserve the next available call slot atomically
            next_slot = max(now, _cerebras_last_call_time + _CEREBRAS_MIN_INTERVAL)
            _cerebras_last_call_time = next_slot
        gap = next_slot - time.time()
        if gap > 0:
            logger.debug(f"Cerebras throttle: sleeping {gap:.1f}s to stay under rate limit")
            time.sleep(gap)

        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        body    = {"model": model, "messages": messages, "temperature": temperature}
        if max_tokens is not None:
            body["max_completion_tokens"] = max_tokens

        for attempt in range(5):
            try:
                _cerebras_last_call_time = time.time()
                r = requests.post(
                    "https://api.cerebras.ai/v1/chat/completions",
                    headers=headers, json=body, timeout=60, verify=certifi.where(),
                )
                if r.status_code == 429:
                    # Respect Retry-After header if provided
                    retry_after = r.headers.get("Retry-After") or r.headers.get("retry-after")
                    if retry_after:
                        try:
                            wait = min(float(retry_after), 120)
                        except ValueError:
                            wait = min(5 * (2 ** attempt), 60)
                    else:
                        wait = min(5 * (2 ** attempt), 60)  # 5→10→20→40→60s
                    logger.warning(
                        f"⚠️ Cerebras rate limited (429) — "
                        f"{'Retry-After=' + str(retry_after) + 's' if retry_after else 'backoff=' + str(int(wait)) + 's'} "
                        f"(attempt {attempt+1}/5)"
                    )
                    if attempt == 4:
                        # All retries exhausted — set circuit breaker and give up
                        _cerebras_circuit_breaker_until = time.time() + wait
                        break
                    time.sleep(wait)  # sleep full backoff then retry
                    continue
                r.raise_for_status()
                return _GroqResponse(r.json()["choices"][0]["message"]["content"])
            except RuntimeError:
                raise
            except Exception as e:
                if attempt == 4:
                    raise e
                backoff = min(2 ** attempt, 8)
                logger.debug(f"Cerebras transient error (attempt {attempt+1}): {e} — retrying in {backoff}s")
                time.sleep(backoff)
        raise RuntimeError("Cerebras API failed after retries")

class _CerebrasChat:
    def __init__(self, api_key): self.completions = _CerebrasCompletions(api_key)

class _CerebrasClient:
    """Cerebras — live_points_loop outline + sermon summary fallback."""
    def __init__(self, api_key): self.chat = _CerebrasChat(api_key)


# ── MISTRAL CLIENT  (sermon summary primary — mistral-large-latest) ──────────
class _MistralCompletions:
    def __init__(self, api_key): self._key = api_key

    def create(self, model, messages, temperature=0.2, max_tokens=None, **kw):
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        body    = {"model": model, "messages": messages, "temperature": temperature}
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        r = requests.post(
            "https://api.mistral.ai/v1/chat/completions",
            headers=headers, json=body, timeout=90, verify=certifi.where(),
        )
        r.raise_for_status()
        return _GroqResponse(r.json()["choices"][0]["message"]["content"])

class _MistralChat:
    def __init__(self, api_key): self.completions = _MistralCompletions(api_key)

class _MistralClient:
    """Mistral — ONLY used for generate_sermon_summary (mistral-large-latest)."""
    def __init__(self, api_key): self.chat = _MistralChat(api_key)


# ── LOCAL LLM CLIENT  (Ollama / any OpenAI-compatible local server) ──────────
# Same surface as _GroqClient / _CerebrasClient / _MistralClient above:
#     client.chat.completions.create(model=, messages=, temperature=, max_tokens=)
#         → object with .choices[0].message.content
# so it drops into ANY existing routing point (verse extraction, live outline,
# sermon summary, contextual watcher) with no special-casing.
#
# Two differences from the cloud clients, both deliberate:
#   • There is no API key — the connection is host/port/model/timeout instead.
#   • The `model` argument passed by a call site is IGNORED. Call sites pass
#     cloud model ids ("qwen/qwen3.8-27b", "gpt-oss-120b", …) which mean
#     nothing to a local server, so the client always uses the model name the
#     user configured in Advanced Settings. This is what makes it drop-in.
#
# Wire protocol: Ollama serves BOTH an OpenAI-compatible endpoint
# (/v1/chat/completions) and its own native one (/api/chat). The OpenAI dialect
# is tried first; on 404/405/501 the native dialect is tried, and whichever
# answered is cached so later calls are a single request. That also means a
# non-Ollama OpenAI-compatible server (llama.cpp, LM Studio, vLLM…) works.
#
# ── ONE HOST, MANY CLIENTS ───────────────────────────────────────────────────
# The endpoint is a full URL rather than a host/port pair, because the model host
# and the machines that use it are not always the same computer:
#
#   on the model host       http://127.0.0.1:11434        (no auth — loopback)
#   on a remote VerseView   https://ollama.example.com    (Cloudflare Tunnel /
#                                                          reverse proxy + auth)
#
# Everything else is identical: same roles, same models, same failure policy.
# Ollama's own port is never exposed to the internet; the tunnel is.

DEFAULT_LOCAL_LLM_ENDPOINT = "http://127.0.0.1:11434"

# Internal role id → the name used in Local Ollama log lines.
LOCAL_LLM_ROLE_LOG_NAMES = {
    "verse":   "verse_detection",
    "outline": "live_outline",
    "summary": "sermon_summary",
    "watcher": "contextual_watcher",
}

# Mirrors settings.get_recommended_local_model(). Duplicated deliberately: the
# engine must not import settings.py (which pulls in tkinter dialogs), and this
# is only the last-resort fallback for a settings file saved before the per-role
# model fields existed. Keep the two in sync if the recommendations change.
LOCAL_LLM_RECOMMENDED_MODELS = {
    "verse":   "gemma3:4b",     # fast / small — fires on nearly every utterance
    "outline": "gemma3:12b",    # balanced     — every ~90s in the background
    "summary": "qwen3:14b",     # strongest    — once, at the end of the sermon
}

# Dialect ("openai" | "native") discovered per endpoint, shared by every role's
# client so only the FIRST request of a session can pay the extra round-trip.
_LOCAL_DIALECT_CACHE: dict = {}

# Header names whose VALUES must never reach a log or the GUI. Anything matching
# is reported by name only.
_SENSITIVE_HEADER_HINTS = ("authorization", "token", "secret", "key",
                           "cookie", "password", "credential")


def normalize_ollama_endpoint(value, default_port: int = 11434) -> str:
    """Turn whatever the user typed into a usable "scheme://host[:port][/path]".

    Accepts a bare host ("127.0.0.1"), a host:port pair ("192.168.1.50:11500"),
    or a full URL ("https://ollama.example.com/", "http://box:11434").

    Rules:
      • blank / unparseable      → the local default (backward compatible: a
        settings file with no endpoint at all still talks to localhost)
      • no scheme                → http://
      • http:// with no port     → :11434 appended (loopback and LAN hosts)
      • https:// with no port    → left alone. 443 is what a tunnel or reverse
        proxy listens on; appending 11434 here is what breaks a remote endpoint.
      • trailing slashes trimmed; an explicit path prefix ("/ollama") preserved
      • query, fragment and any user:pass@ prefix are dropped — Ollama uses none
        of them, and credentials belong in headers where they are never logged.
    """
    raw = str(value or "").strip().strip('"').strip("'").strip()
    if not raw:
        return DEFAULT_LOCAL_LLM_ENDPOINT
    if "://" not in raw:
        raw = "http://" + raw.lstrip("/")
    try:
        parts = _urlsplit(raw)
        host   = parts.hostname or ""
        port   = parts.port          # raises ValueError on a non-numeric port
        scheme = (parts.scheme or "http").lower()
        path   = (parts.path or "").rstrip("/")
    except Exception:
        return DEFAULT_LOCAL_LLM_ENDPOINT
    if not host:
        return DEFAULT_LOCAL_LLM_ENDPOINT
    if scheme not in ("http", "https"):
        scheme = "http"
    if ":" in host and not host.startswith("["):   # urlsplit unwraps IPv6 literals
        host = f"[{host}]"
    if port is None and scheme == "http":
        port = default_port
    netloc = f"{host}:{port}" if port else host
    return f"{scheme}://{netloc}{path}"


def local_llm_endpoint_kind(base_url: str) -> str:
    """"local" for a loopback endpoint, "remote" for anything else.

    Safe to log: it says which SIDE of the tunnel we are on without printing the
    host name of a private endpoint.
    """
    try:
        host = (_urlsplit(base_url).hostname or "").lower()
    except Exception:
        return "remote"
    return "local" if host in ("127.0.0.1", "localhost", "::1", "0.0.0.0", "") else "remote"


def parse_local_llm_headers(value) -> tuple:
    """Parse the "extra request headers" setting → (headers: dict, error: str).

    Never raises and never logs a value. Accepts a JSON object as text (what the
    GUI stores) or an already-parsed dict. A non-empty error means the setting is
    unusable and should be reported to the user, not silently applied.
    """
    if isinstance(value, dict):
        obj = value
    else:
        raw = str(value or "").strip()
        if not raw:
            return ({}, "")
        try:
            obj = json.loads(raw)
        except Exception:
            return ({}, 'not valid JSON — expected an object like '
                        '{"CF-Access-Client-Id": "…", "CF-Access-Client-Secret": "…"}')
        if not isinstance(obj, dict):
            return ({}, "must be a JSON object of header-name → value")
    out = {}
    for k, v in obj.items():
        name = str(k).strip()
        if not name or v is None:
            continue
        if isinstance(v, (dict, list, tuple)):
            return ({}, f"header '{name}' must be a plain string value")
        text = str(v).strip()
        # A newline in either half would let a malformed paste inject a second
        # header; refuse rather than send something the user did not intend.
        if "\n" in name or "\r" in name or "\n" in text or "\r" in text:
            return ({}, f"header '{name[:32]}' contains a line break")
        out[name] = text
    return (out, "")


def build_local_llm_headers(auth_token: str = "", extra_headers=None) -> tuple:
    """Compose the headers for every Local LLM request → (headers, error).

    Both inputs are optional and blank by default, so a loopback endpoint works
    with no authentication settings at all. The bearer token wins over an
    Authorization header supplied through the extra-headers JSON, because it is
    the more explicit field.
    """
    headers = {"Content-Type": "application/json"}
    extra, err = parse_local_llm_headers(extra_headers)
    if err:
        return (headers, err)
    headers.update(extra)
    token = str(auth_token or "").strip()
    if token:
        # Accept a full "Bearer …" / "Basic …" paste as well as a bare token.
        headers["Authorization"] = (
            token if token.lower().startswith(("bearer ", "basic ", "token "))
            else f"Bearer {token}"
        )
    return (headers, "")


def describe_local_llm_headers(headers: dict) -> str:
    """Header NAMES only, for logs and the Test Connection panel. Values of
    anything that looks like a credential never leave this process."""
    names = [k for k in (headers or {}) if k.lower() != "content-type"]
    if not names:
        return "none"
    return ", ".join(sorted(names))


def local_llm_role_timeout(base_timeout: float, role: str) -> float:
    """Shape the ONE configured timeout into a sensible per-role budget.

    Verse detection runs on the live path and a slow answer is worthless by the
    time it arrives; the sermon summary runs once, on a long transcript, and is
    worth waiting for. Derived rather than three more settings fields so there is
    still a single knob in the UI.
    """
    try:
        base = max(3.0, min(600.0, float(base_timeout or 45.0)))
    except (TypeError, ValueError):
        base = 45.0
    if role in ("verse", "watcher"):
        return max(5.0, min(base, 20.0))        # short  — live path
    if role == "summary":
        return max(base, min(600.0, base * 4))  # longer — one long final pass
    return base                                  # medium — live outline


# Ollama `keep_alive` per role — how long a model stays resident in memory
# after a reply before Ollama evicts it. Configurable via settings (see
# settings.DEFAULTS); these are the fallback when a setting is missing/blank,
# e.g. an older settings file written before this feature existed.
LOCAL_LLM_KEEP_ALIVE_DEFAULTS = {
    "verse": "30m", "watcher": "30m", "outline": "15m", "summary": "10m",
}


def local_llm_role_keep_alive(role: str, overrides: dict = None) -> str:
    """Resolve the `keep_alive` string Ollama should use for `role`.

    `overrides` is the role→value map built from settings in configure();
    None/blank falls back to LOCAL_LLM_KEEP_ALIVE_DEFAULTS so an old settings
    file (or a role not in the map, e.g. "watcher") always gets a sane value.
    """
    val = (overrides or {}).get(role)
    val = str(val or "").strip()
    return val or LOCAL_LLM_KEEP_ALIVE_DEFAULTS.get(role, "5m")


# ── Per-role production request parameters ──────────────────────────────────
# The SINGLE source of truth for what a REAL request for this role sends, so
# warmup can reproduce it exactly. This matters because Ollama reloads a model
# into memory whenever `num_ctx` (or another loading-time option) differs from
# the last request — so a warmup that used a different num_ctx than the real
# request would leave the model reloading anyway on the first real call,
# defeating the entire point of warming it up first. Both the verse-role call
# sites (extract_verse_with_llm, _llm_semantic_match) and the warmup functions
# below read this table rather than hardcoding their own values.
LOCAL_LLM_ROLE_REQUEST_PARAMS = {
    "verse":   {"temperature": 0.0, "max_tokens": 48,   "num_ctx": 2048},
    "outline": {"temperature": 0.2, "max_tokens": None, "num_ctx": None},
    "summary": {"temperature": 0.2, "max_tokens": None, "num_ctx": None},
}
LOCAL_LLM_ROLE_REQUEST_PARAMS["watcher"] = LOCAL_LLM_ROLE_REQUEST_PARAMS["verse"]


def local_llm_role_request_params(role: str) -> dict:
    """The {temperature, max_tokens, num_ctx} a REAL request for `role` uses.
    Unknown role → the verse/fast-role params (the safest generic default —
    low temperature, small cap, restrained context)."""
    return dict(LOCAL_LLM_ROLE_REQUEST_PARAMS.get(
        role, LOCAL_LLM_ROLE_REQUEST_PARAMS["verse"]))


def _local_completion_kwargs(role: str) -> dict:
    """Build the temperature/max_tokens/local_only_kwargs trio for
    `_role_completion` from LOCAL_LLM_ROLE_REQUEST_PARAMS, so a production
    call site can never drift from what warmup reproduces (or vice versa)."""
    p = local_llm_role_request_params(role)
    return {
        "temperature": p["temperature"],
        "max_tokens": p["max_tokens"],
        "local_only_kwargs": {"num_ctx": p["num_ctx"]} if p.get("num_ctx") else None,
    }


class LocalLLMError(RuntimeError):
    """A local-LLM call failed. `kind` classifies it so the GUI Test Connection
    button (and the logs) can say WHY rather than just "it broke":
        "refused"  — nothing listening at that endpoint
        "timeout"  — reachable but no answer within the configured timeout
        "dns"      — host name could not be resolved
        "network"  — other transport-level failure (unreachable, reset, TLS…)
        "auth"     — rejected or bounced to a login page by the proxy in front
        "model"    — the server is up but that model is not installed on it
        "http"     — the server answered with some other error status
        "invalid"  — the server answered, but not with a usable completion
    """
    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind   = kind
        self.detail = detail


class LocalLLMSkipped(RuntimeError):
    """Raised instead of falling back when a role is routed to the local LLM,
    the local LLM fails, and the failure policy is "skip". Call sites already
    treat any exception as "no result this cycle", so this degrades gracefully;
    the distinct type just lets us log a clear, non-alarming message."""


def _classify_local_llm_exception(exc: Exception) -> tuple:
    """Map a requests exception onto (kind, human message)."""
    text = str(exc)
    low  = text.lower()
    # Order matters: ConnectTimeout subclasses BOTH ConnectionError and Timeout.
    if isinstance(exc, requests.exceptions.Timeout):
        return ("timeout", "no response before the timeout expired")
    if isinstance(exc, requests.exceptions.ConnectionError):
        if ("getaddrinfo" in low or "name or service not known" in low
                or "nodename nor servname" in low or "failed to resolve" in low
                or "name resolution" in low):
            return ("dns", "host name could not be resolved")
        if "refused" in low:            # incl. Windows "actively refused"
            return ("refused", "connection refused — nothing is listening there")
        if "unreachable" in low:
            return ("network", "host unreachable — check the IP / network")
        return ("network", f"network error: {text[:160]}")
    return ("network", f"{type(exc).__name__}: {text[:160]}")


class _LocalLLMCompletions:
    def __init__(self, base_url: str, model: str, timeout: float,
                 headers: dict = None, role: str = "", keep_alive: str = ""):
        self._base       = (base_url or "").rstrip("/")
        self._model      = model or ""
        self._timeout    = timeout
        self._headers    = dict(headers or {"Content-Type": "application/json"})
        self._role       = role or ""
        self._kind       = local_llm_endpoint_kind(self._base)
        self._keep_alive = str(keep_alive or "").strip()

    @property
    def _style(self):
        """Dialect for this endpoint, shared across every role's client."""
        return _LOCAL_DIALECT_CACHE.get(self._base)

    def _post(self, path: str, payload: dict):
        url = f"{self._base}{path}"
        kw  = {"timeout": self._timeout}
        # A LAN box is plain http; only pay for cert verification if it is https.
        if url.lower().startswith("https://"):
            kw["verify"] = certifi.where()
        # Do NOT follow redirects: an access proxy that has not authenticated the
        # request answers 302 → its own login page, and following that would hand
        # us an HTML page to parse as JSON instead of a clear "not authenticated".
        return requests.post(
            url, headers=self._headers, json=payload, allow_redirects=False, **kw
        )

    def _role_tag(self) -> str:
        return LOCAL_LLM_ROLE_LOG_NAMES.get(self._role, self._role or "llm")

    def create(self, model=None, messages=None, temperature=0.2, max_tokens=None,
               num_ctx=None, **kw):
        """`model` is accepted for interface parity and intentionally ignored —
        the configured local model name is always used (see class comment).
        `num_ctx` restrains the context window on servers/dialects that support
        it (native /api/chat only — silently ignored on the openai-compat
        dialect, which has no standard field for it)."""
        if not self._model:
            raise LocalLLMError("invalid", "no local model name configured")
        role_tag = self._role_tag()
        t0 = time.time()
        logger.info(
            f"🖥️ Local Ollama request: role={role_tag} model={self._model} "
            f"endpoint={self._kind} timeout={self._timeout:g}s "
            f"keep_alive={self._keep_alive or '(server default)'}"
        )
        style_hint = self._style
        order = ["native", "openai"] if style_hint == "native" else ["openai", "native"]
        last_http = ""
        for style in order:
            try:
                if style == "openai":
                    body = {"model": self._model, "messages": messages,
                            "temperature": temperature, "stream": False}
                    if max_tokens is not None:
                        body["max_tokens"] = max_tokens
                    if self._keep_alive:
                        body["keep_alive"] = self._keep_alive
                    r = self._post("/v1/chat/completions", body)
                else:
                    opts = {"temperature": temperature}
                    if max_tokens is not None:
                        opts["num_predict"] = max_tokens
                    if num_ctx:
                        opts["num_ctx"] = num_ctx
                    body = {"model": self._model, "messages": messages,
                            "stream": False, "options": opts}
                    if self._keep_alive:
                        body["keep_alive"] = self._keep_alive
                    r = self._post("/api/chat", body)
            except Exception as e:
                elapsed = time.time() - t0
                kind, msg = _classify_local_llm_exception(e)
                _tag = "TIMED OUT" if kind == "timeout" else "failed"
                logger.warning(
                    f"🖥️ Local Ollama request {_tag}: role={role_tag} model={self._model} "
                    f"status={kind} endpoint={self._kind} elapsed={elapsed:.2f}s "
                    f"timeout_budget={self._timeout:g}s"
                )
                raise LocalLLMError(kind, f"{self._base} — {msg}") from e

            body_txt = ""
            if r.status_code >= 300:
                body_txt = (r.text or "")[:200].replace("\n", " ")
                logger.warning(
                    f"🖥️ Local Ollama request failed: role={role_tag} "
                    f"status={r.status_code} endpoint={self._kind} "
                    f"elapsed={time.time() - t0:.2f}s"
                )

            # An access proxy in front of Ollama bounces an unauthenticated call
            # to its login page (3xx) or rejects it outright (401/403). Report
            # that as an auth problem, not as "the model is broken".
            if r.status_code in (301, 302, 303, 307, 308):
                raise LocalLLMError(
                    "auth",
                    f"{self._base} redirected to a login page (HTTP {r.status_code}) — "
                    f"the request is not authenticated for this endpoint",
                )
            if r.status_code in (401, 403):
                raise LocalLLMError(
                    "auth",
                    f"{self._base} rejected the request (HTTP {r.status_code}) — "
                    f"check the token / access headers for this endpoint",
                )
            # Ollama answers 404 for BOTH "wrong dialect" and "model not pulled";
            # only the body tells them apart. Match narrowly — a plain "404 Not
            # Found" from a server that simply lacks this path must still fall
            # through to the other dialect below, not be reported as a missing
            # model. Ollama's own wording is:
            #   model "gemma3:4b" not found, try pulling it first
            _low = body_txt.lower()
            if r.status_code == 404 and (
                    "try pulling" in _low
                    or (self._model.lower() in _low and "not found" in _low)):
                raise LocalLLMError(
                    "model",
                    f"model '{self._model}' is not installed on {self._base} — "
                    f"`ollama pull {self._model}` on the model host",
                )
            # Wrong dialect for this server → try the other one.
            if r.status_code in (404, 405, 501) and style != order[-1]:
                last_http = f"HTTP {r.status_code} on {style} endpoint"
                continue
            if r.status_code >= 400:
                raise LocalLLMError("http", f"HTTP {r.status_code} — {body_txt}")

            try:
                j = r.json()
                if style == "openai":
                    _choice   = j["choices"][0]
                    _msg      = _choice["message"]
                    _stop     = str(_choice.get("finish_reason") or "")
                    _thinking = _msg.get("reasoning_content") or _msg.get("reasoning") or ""
                else:
                    _msg      = j["message"]
                    _stop     = str(j.get("done_reason") or "")
                    _thinking = _msg.get("thinking") or ""
                content = _msg.get("content")
            except Exception as e:
                raise LocalLLMError(
                    "invalid",
                    f"unexpected response shape from {self._base} ({type(e).__name__})",
                ) from e
            if not content or not str(content).strip():
                # A reasoning model (qwen3, deepseek-r1, …) emits its chain of
                # thought into a separate field first. If the token budget runs
                # out mid-thought the answer is empty — which is NOT "the server
                # is broken", so say what actually happened.
                if str(_thinking).strip() or _stop == "length":
                    raise LocalLLMError(
                        "invalid",
                        f"'{self._model}' is a reasoning model and used its whole "
                        f"token budget thinking before it answered — raise the "
                        f"token limit or choose a non-reasoning model for this role",
                    )
                raise LocalLLMError("invalid", "server returned an empty completion")
            _LOCAL_DIALECT_CACHE[self._base] = style

            elapsed = time.time() - t0
            if style == "native":
                # Ollama's native dialect returns real load/inference timing in
                # nanoseconds — use it to say whether THIS request paid a cold
                # model-load cost or was already warm, rather than just "it was
                # slow." Not available on the openai-compat dialect.
                _ld  = j.get("load_duration")
                _ped = j.get("prompt_eval_duration")
                _ed  = j.get("eval_duration")
                _td  = j.get("total_duration")
                _pec = j.get("prompt_eval_count")
                _ec  = j.get("eval_count")
                if _td is not None:
                    _ld_s  = (_ld or 0) / 1e9
                    _ped_s = (_ped or 0) / 1e9
                    _ed_s  = (_ed or 0) / 1e9
                    _td_s  = _td / 1e9
                    # Half a second of load time is well above the noise floor
                    # for an already-resident model, so treat that as "cold."
                    _state = "COLD (model loaded)" if _ld_s > 0.5 else "warm (already resident)"
                    logger.info(
                        f"🖥️ Local Ollama reply: role={role_tag} model={self._model} "
                        f"state={_state} elapsed={elapsed:.2f}s — "
                        f"load={_ld_s:.2f}s prompt_eval={_ped_s:.2f}s(n={_pec or 0}) "
                        f"generate={_ed_s:.2f}s ollama_total={_td_s:.2f}s "
                        f"eval_count={_ec or 0} keep_alive={self._keep_alive or '(server default)'}"
                    )
                else:
                    logger.info(
                        f"🖥️ Local Ollama reply: role={role_tag} model={self._model} "
                        f"elapsed={elapsed:.2f}s (server returned no timing fields) "
                        f"keep_alive={self._keep_alive or '(server default)'}"
                    )
            else:
                _usage = j.get("usage") or {}
                logger.info(
                    f"🖥️ Local Ollama reply: role={role_tag} model={self._model} "
                    f"endpoint={self._kind} elapsed={elapsed:.2f}s "
                    f"prompt_tokens={_usage.get('prompt_tokens', '?')} "
                    f"completion_tokens={_usage.get('completion_tokens', '?')} "
                    f"keep_alive={self._keep_alive or '(server default)'} "
                    f"(openai-compat endpoint — no load/eval timing available; "
                    f"a slow reply here may still be a cold load)"
                )
            return _GroqResponse(content)

        raise LocalLLMError(
            "http",
            f"neither /v1/chat/completions nor /api/chat accepted the request ({last_http})",
        )


class _LocalLLMChat:
    def __init__(self, base_url, model, timeout, headers=None, role="", keep_alive=""):
        self.completions = _LocalLLMCompletions(
            base_url, model, timeout, headers, role, keep_alive)


class _LocalLLMClient:
    """Locally-hosted LLM (Ollama by default) — opt-in, per-role.

    Built ONLY when the master "Use Local LLM" toggle is on; stays None
    otherwise so not a single line of this class executes in the default
    configuration.

    One instance per role: same endpoint and headers, but the role's own model
    and its own timeout budget. `host`/`port` are still accepted so any older
    caller keeps working; `endpoint` supersedes them when given.
    """
    def __init__(self, endpoint="", model="", timeout=45.0, headers=None, role="",
                 host="", port=11434, keep_alive=""):
        raw = str(endpoint or "").strip()
        if not raw and str(host or "").strip():
            raw = _legacy_host_port_endpoint(host, port)
        self.base_url = normalize_ollama_endpoint(raw)
        self.model    = (model or "").strip()
        self.role     = role or ""
        try:
            self.timeout = float(timeout or 45.0)
        except (TypeError, ValueError):
            self.timeout = 45.0
        self.keep_alive     = str(keep_alive or "").strip() or local_llm_role_keep_alive(self.role)
        self.headers        = dict(headers or {"Content-Type": "application/json"})
        self.endpoint_kind  = local_llm_endpoint_kind(self.base_url)
        self.chat = _LocalLLMChat(self.base_url, self.model, self.timeout,
                                  self.headers, self.role, self.keep_alive)

    def __repr__(self):
        # Header NAMES only — a token value must never reach a repr or a log.
        return (f"<LocalLLM {self.base_url} ({self.endpoint_kind}) role={self.role!r} "
                f"model={self.model!r} timeout={self.timeout}s keep_alive={self.keep_alive!r} "
                f"headers=[{describe_local_llm_headers(self.headers)}]>")


def _legacy_host_port_endpoint(host: str, port) -> str:
    """Join a legacy host + port pair into one endpoint string.

    Only reached for settings files written before the endpoint field existed,
    and for any caller still passing host/port. The result goes through
    normalize_ollama_endpoint() like every other endpoint.
    """
    h = str(host or "").strip().rstrip("/")
    if not h:
        return DEFAULT_LOCAL_LLM_ENDPOINT
    try:
        p = int(port or 11434)
    except (TypeError, ValueError):
        p = 11434
    # A full URL, or a "host:port" pair typed into the host box, already carries
    # its own port; the separate port field was ignored then and is ignored now.
    if "://" in h or (":" in h and not h.endswith("]")):
        return h
    return f"{h}:{p}"


def _local_llm_base_url(host: str, port) -> str:
    """Back-compat wrapper: bare host/IP, host:port pair or full URL → base URL."""
    return normalize_ollama_endpoint(_legacy_host_port_endpoint(host, port))


# ── LOGGING ──────────────────────────────────────────────────────────────────
import io
session_log_stream = io.StringIO()
session_log_handler = logging.StreamHandler(session_log_stream)
session_log_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s %(message)s"))

# ── Log file location ─────────────────────────────────────────────────────────
# Must be an ABSOLUTE path in a writable per-user directory. A relative
# "verseview.log" is created in the process working directory — which is the
# folder you launch from in Terminal (writable, so the raw Unix binary works),
# but is "/" when the .app is double-clicked via Finder/LaunchServices. Creating
# /verseview.log raises PermissionError inside the FileHandler constructor at
# import time, which propagates out of `import vv_streaming_master` and kills the
# app ~1s after launch. Reuse the same per-user app-data dir as settings.py.
def _log_file_path() -> str:
    try:
        if os.getenv("VERSEVIEW_PROFILE_DIRECTORY"):
            base = os.environ["VERSEVIEW_PROFILE_DIRECTORY"]
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library",
                                "Application Support", "VerseView")
        elif os.name == "nt":
            base = os.path.join(os.getenv("APPDATA", os.path.expanduser("~")),
                                "VerseView")
        else:
            base = os.path.join(os.path.expanduser("~"), ".verseview")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "verseview.log")
    except Exception:
        # Last resort: temp dir is always writable. Never let logging setup
        # crash the app on launch.
        import tempfile
        return os.path.join(tempfile.gettempdir(), "verseview.log")

_log_handlers = [logging.StreamHandler(), session_log_handler]
try:
    _log_handlers.insert(0, logging.FileHandler(_log_file_path(), encoding="utf-8"))
except Exception:
    # If even the fallback fails, run without a file handler rather than dying.
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-5s %(message)s",
    handlers=_log_handlers,
)
logger = logging.getLogger(__name__)
logger.info(f"🔒 SSL CA bundle: {certifi.where()}")


def _structured_discord_session_log(log_text: str, include_transcripts: bool = False) -> str:
    """Keep structured detector records, with transcript events only by opt-in.

    The general session stream also contains raw transcripts and operational
    messages. The upload includes decision evidence and, only after explicit
    opt-in, structured final transcript events. It never includes free-form logs.
    """
    decision_line = re.compile(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3} [A-Z]+\s+"
        + (r"(?:VERSE_DELIVERY|SESSION_DECISION|SESSION_TRANSCRIPT) \{" if include_transcripts
           else r"(?:VERSE_DELIVERY|SESSION_DECISION) \{")
    )
    return "\n".join(
        line for line in str(log_text or "").splitlines()
        if decision_line.match(line)
    )

# Safe delivery metadata only: never include transcript text or exception messages.
_delivery_events = deque(maxlen=300)
_delivery_events_lock = threading.Lock()


def _delivery_event(candidate_id, ref, source, stream, stage, outcome, reason, **context):
    transcript_id = ACTIVE_TRANSCRIPT_ID.get() if 'ACTIVE_TRANSCRIPT_ID' in globals() else None
    event = {
        "candidate_id": candidate_id, "reference": ref,
        "source": source, "stream": stream or "unknown",
        "language": (SECONDARY_LANGUAGE if stream == "secondary" else
                     PRIMARY_LANGUAGE if stream == "primary" else "unknown"),
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "stage": stage, "outcome": outcome, "reason": reason, **context,
    }
    if isinstance(transcript_id, str) and transcript_id:
        event['transcript_id'] = transcript_id
    with _delivery_events_lock:
        _delivery_events.append(event)
    _observer_emit("delivery", event=event)
    logger.info("VERSE_DELIVERY %s", json.dumps(event, ensure_ascii=False),
                extra={"vv_delivery_event": True})


def get_delivery_events() -> list:
    """Bounded, read-only snapshot for the GUI and support diagnostics."""
    with _delivery_events_lock:
        return [dict(event) for event in _delivery_events]


def _delivery_candidate(ref, source, stream, candidate_id=None, **evidence):
    if candidate_id is None:
        candidate_id = uuid.uuid4().hex[:12]
        evidence.setdefault("matched_evidence", "parser_returned_candidate")
        evidence.setdefault("normalized_reference", _normalize_delivery_reference(ref))
        _delivery_event(candidate_id, ref, source, stream, "candidate", "DETECTED",
                        "Reference candidate produced for delivery", **evidence)
    return candidate_id


def _model_decision_event(outcome, reason, *, stream=None, decision_id=None, **evidence):
    """Write a structured model gate/result without transcript text or settings."""
    return _delivery_event(
        decision_id or uuid.uuid4().hex[:12], None, "LLM", stream or _safe_stream_role(),
        "model", outcome, reason, **evidence,
    )


def _session_decision(kind, outcome, reason, *, candidate_id=None, ref=None,
                      source=None, stream=None, **evidence):
    """Write structured session evidence without changing delivery diagnostics."""
    transcript_id = ACTIVE_TRANSCRIPT_ID.get() if 'ACTIVE_TRANSCRIPT_ID' in globals() else None
    row = {
        "decision_id": candidate_id or uuid.uuid4().hex[:12],
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "kind": kind,
        "reference": ref,
        "source": source or "SYSTEM",
        "stream": stream or _safe_stream_role() or "unknown",
        "outcome": outcome,
        "reason": reason,
        "evidence": evidence,
    }
    if isinstance(transcript_id, str) and transcript_id:
        row["transcript_id"] = transcript_id
    logger.info("SESSION_DECISION %s", json.dumps(row, ensure_ascii=False),
                extra={"vv_decision_event": True})


def _normalize_delivery_reference(ref):
    match = re.fullmatch(r"(.+?)\s+(\d+)(?::(\d+))?", str(ref or "").strip())
    if not match:
        return None
    book = resolve_book_eng(match[1])
    if not book or int(match[2]) < 1 or (match[3] and int(match[3]) < 1):
        return None
    return f"{book} {int(match[2])}" + (f":{int(match[3])}" if match[3] else "")


# ── DISCORD LIVE LOG ──────────────────────────────────────────────────────────
class _DiscordLiveLog:
    """Paged structured Discord session log, batched every 5 seconds."""
    MAX_CHARS = 1900

    def __init__(self):
        self._worker_generation = 1
        self._msg_id        = None
        self._page_ids      = []
        self._page_content  = ""
        self._transcript_epoch = 0
        self._lines         = []  # pending structured records, drained by the worker
        self._dirty         = False
        self._lock          = threading.Lock()
        self._publish_lock  = threading.Lock()
        self._stop_evt      = threading.Event()
        self._close_message = ""   # Feature 7: custom caption when app closes without Stop
        threading.Thread(target=self._flush_loop, args=(self._worker_generation,), daemon=True).start()

    def _url(self):
        return DISCORD_LOG_WEBHOOK_URL.strip() if DISCORD_LOG_WEBHOOK_URL else ""

    def _build(self, body=None):
        body = self._page_content if body is None else body
        return "**\U0001f3d9\ufe0f VerseView Live Log**\n```\n" + body + "\n```"

    @staticmethod
    def _request_with_retry(method, url, **kwargs):
        response = None
        for attempt in range(3):
            try:
                response = method(url, **kwargs)
            except Exception as ex:
                if attempt == 2:
                    logger.debug("Discord log request failed (%s)", type(ex).__name__)
                    return None
                time.sleep(.5 * (attempt + 1))
                continue
            if response.status_code in (200, 204):
                return response
            if response.status_code != 429 and not 500 <= response.status_code <= 599:
                return response
            if attempt < 2:
                retry_after = getattr(response, "headers", {}).get("Retry-After", "")
                try:
                    delay = min(10.0, max(.5, float(retry_after))) if response.status_code == 429 else .5 * (attempt + 1)
                except (TypeError, ValueError):
                    delay = .5 * (attempt + 1)
                time.sleep(delay)
        return response

    def _create(self, body=None, generation=None):
        url = self._url()
        if not url:
            return False
        try:
            r = self._request_with_retry(
                requests.post, url + "?wait=true", json={"content": self._build(body)},
                timeout=10, verify=certifi.where())
            if r is None:
                return False
            if r.status_code in (200, 204):
                created_id = r.json().get("id")
                with self._lock:
                    current = generation is None or generation == self._worker_generation
                    if created_id and current:
                        self._msg_id = created_id
                        self._page_ids.append(created_id)
                        return True
                if created_id:
                    stale_id = created_id
                    def discard_stale_message():
                        try:
                            requests.delete(f"{url}/messages/{stale_id}", timeout=10,
                                            verify=certifi.where())
                        except Exception as ex:
                            logger.debug("Stale Discord page cleanup failed (%s)", type(ex).__name__)
                    threading.Thread(target=discard_stale_message, daemon=True).start()
        except Exception as ex:
            logger.debug("Discord log create failed (%s)", type(ex).__name__)
        return False

    def _edit(self, body=None):
        url = self._url()
        if not url or not self._msg_id:
            return False
        try:
            r = self._request_with_retry(
                requests.patch,
                f"{url}/messages/{self._msg_id}",
                json={"content": self._build(body)}, timeout=10, verify=certifi.where(),
            )
            if r is None:
                return False
            return r.status_code in (200, 204)
        except Exception as ex:
            logger.debug("Discord log edit failed (%s)", type(ex).__name__)
            return False

    def append(self, line: str):
        with self._lock:
            self._lines.append(line)
            self._dirty = True

    def _flush_loop(self, generation=None):
        generation = self._worker_generation if generation is None else generation
        while not self._stop_evt.is_set() and generation == self._worker_generation:
            self._stop_evt.wait(5)
            with self._lock:
                if not self._dirty:
                    continue
                self._dirty = False
                lines, self._lines = self._lines, []
            with self._publish_lock:
                self._publish_lines(lines, generation)

    def _publish_lines(self, lines, generation=None):
        generation = self._worker_generation if generation is None else generation
        epoch = self._transcript_epoch
        for index, line in enumerate(lines):
            if generation != self._worker_generation:
                return
            is_transcript = str(line).startswith("TRANSCRIPT ")
            if is_transcript and (not DISCORD_LOG_INCLUDE_TRANSCRIPTS
                                  or epoch != self._transcript_epoch):
                continue
            # A single recognized utterance can be large. Keep every character,
            # divided at Python character boundaries, below Discord's message cap.
            remaining = str(line)
            while remaining:
                if generation != self._worker_generation:
                    return
                if (is_transcript and (not DISCORD_LOG_INCLUDE_TRANSCRIPTS
                                       or epoch != self._transcript_epoch)):
                    break
                room = self.MAX_CHARS - len(self._build("")) - 2
                if room < 1:
                    room = 1
                piece, remaining = remaining[:room], remaining[room:]
                candidate = (self._page_content + "\n" + piece).strip()
                if len(self._build(candidate)) > self.MAX_CHARS:
                    if not self._create(piece, generation):
                        if generation != self._worker_generation:
                            return
                        with self._lock:
                            self._lines[0:0] = lines[index:]
                            self._dirty = True
                        return
                    with self._lock:
                        if generation != self._worker_generation:
                            return
                        self._page_content = piece
                elif self._msg_id is None:
                    if not self._create(candidate, generation):
                        if generation != self._worker_generation:
                            return
                        with self._lock:
                            self._lines[0:0] = lines[index:]
                            self._dirty = True
                        return
                    with self._lock:
                        if generation != self._worker_generation:
                            return
                        self._page_content = candidate
                elif self._edit(candidate):
                    if generation != self._worker_generation:
                        return
                    with self._lock:
                        if generation != self._worker_generation:
                            return
                        self._page_content = candidate
                else:
                    # A stale/expired message ID starts a new retained page.
                    self._msg_id = None
                    if not self._create(candidate, generation):
                        if generation != self._worker_generation:
                            return
                        with self._lock:
                            self._lines[0:0] = lines[index:]
                            self._dirty = True
                        return
                    self._page_content = candidate

    def _delete(self):
        url = self._url()
        if not url or not self._msg_id:
            return
        try:
            requests.delete(f"{url}/messages/{self._msg_id}", timeout=10, verify=certifi.where())
            self._msg_id = None
        except Exception as ex:
            logger.debug("Discord log delete failed (%s)", type(ex).__name__)

    def _upload_log_file(self, log_text=None, url=None, include_transcripts=None):
        url = self._url() if url is None else url
        if not url:
            return
        try:
            import datetime as _dt
            label   = _dt.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            caption = self._close_message or f"📋 **VerseView Session Log** — {label}"
            
            # Upload only structured decision records and opted-in transcript
            # records. The general stream also contains private operational data.
            log_content = _structured_discord_session_log(
                session_log_stream.getvalue() if log_text is None else log_text,
                include_transcripts=(DISCORD_LOG_INCLUDE_TRANSCRIPTS
                                     if include_transcripts is None else include_transcripts),
            ).encode("utf-8")
            if not log_content.strip():
                return

            # Stay below conservative Discord attachment limits, and split only
            # on valid UTF-8 boundaries. No raw logger or provider payload is used.
            max_bytes = 7 * 1024 * 1024
            parts = self._split_utf8(log_content, max_bytes)
            for index, part in enumerate(parts, 1):
                payload = caption if len(parts) == 1 else f"{caption} (part {index}/{len(parts)})"
                response = self._request_with_retry(
                    requests.post, url,
                    data={"content": payload},
                    files={"file": (f"verseview_{label}_{index:02d}.log", part, "text/plain")},
                    timeout=30,
                    verify=certifi.where(),
                )
                if response is None or response.status_code not in (200, 204):
                    code = response.status_code if response is not None else "network"
                    logger.warning("Discord session log upload failed (%s); local log retained.", code)
                    return
        except Exception as ex:
            logger.debug("Discord log upload failed (%s)", type(ex).__name__)

    def set_close_message(self, msg: str):
        """Feature 7: override the upload caption (e.g. app closed without Stop)."""
        self._close_message = msg

    def stop(self):
        self._stop_evt.set()
        # Webhook I/O must not block audio shutdown or Stop responsiveness.
        snapshot = session_log_stream.getvalue()
        url, include_transcripts = self._url(), DISCORD_LOG_INCLUDE_TRANSCRIPTS
        threading.Thread(target=self._finalize_upload,
                         args=(snapshot, url, include_transcripts), daemon=True).start()

    def _finalize_upload(self, log_text=None, url=None, include_transcripts=None):
        with self._lock:
            self._lines = []
            self._dirty = False
        self._upload_log_file(log_text, url, include_transcripts)

    @staticmethod
    def _split_utf8(data: bytes, max_bytes: int):
        text = data.decode("utf-8")
        chunks, current, size = [], [], 0
        for char in text:
            encoded_size = len(char.encode("utf-8"))
            if current and size + encoded_size > max_bytes:
                chunks.append("".join(current).encode("utf-8"))
                current, size = [], 0
            current.append(char)
            size += encoded_size
        if current:
            chunks.append("".join(current).encode("utf-8"))
        return chunks

    def revoke_transcript_sharing(self):
        """Stop future transcript posts and best-effort remove live pages."""
        with self._lock:
            self._lines = [line for line in self._lines if not line.startswith("TRANSCRIPT ")]
            self._dirty = bool(self._lines)
            self._transcript_epoch += 1

        def remove_pages():
            with self._publish_lock:
                with self._lock:
                    page_ids = list(self._page_ids)
                    self._page_ids = []
                    self._msg_id = None
                    self._page_content = ""
                url = self._url()
                if not url:
                    return
                for message_id in page_ids:
                    try:
                        requests.delete(f"{url}/messages/{message_id}", timeout=10,
                                        verify=certifi.where())
                    except Exception as ex:
                        logger.debug("Discord transcript-page removal failed (%s)", type(ex).__name__)

        threading.Thread(target=remove_pages, daemon=True).start()

    def pause(self):
        """Emergency-quit pause: stop the flush loop but leave the Discord message
        alive (no delete, no log upload).  Appends a visible pause notice to the
        live embed so channel viewers know the operator will return.
        """
        self._stop_evt.set()
        with self._lock:
            self._lines.append("⏸️  Session paused — operator will resume shortly")
            self._dirty = True
            lines, self._lines = self._lines, []
            generation = self._worker_generation
        def publish_pause():
            with self._publish_lock:
                self._publish_lines(lines, generation)
        threading.Thread(target=publish_pause, daemon=True).start()

    def resume(self, msg_id: str | None = None):
        """Resume on a fresh page while retaining the prior page from a snapshot."""
        with self._lock:
            self._worker_generation += 1
            if msg_id:
                if msg_id not in self._page_ids:
                    self._page_ids.append(msg_id)
                # Restored snapshots lack the complete body; preserve the old
                # message and continue on a fresh page.
                self._msg_id = None
                self._page_content = ""
            self._lines.append("▶️  Session resumed")
            self._dirty = True
            self._close_message = ""
        self._stop_evt.clear()
        t = threading.Thread(target=self._flush_loop, args=(self._worker_generation,), daemon=True)
        t.daemon = True
        t.start()

    def reset(self):
        """Re-arm for a new session: clear state and restart the flush thread."""
        with self._lock:
            self._worker_generation += 1
            self._msg_id        = None
            self._page_ids      = []
            self._page_content  = ""
            self._lines         = []
            self._dirty         = False
            self._close_message = ""
        self._stop_evt.clear()
        t = threading.Thread(target=self._flush_loop, args=(self._worker_generation,), daemon=True)
        t.start()


class _DiscordLogHandler(logging.Handler):
    def __init__(self, live_log):
        super().__init__()
        self._live = live_log

    @staticmethod
    def _is_garbage_line(msg: str) -> bool:
        """Return True if this log line should be kept out of the Discord live feed.
        Criteria: the message body contains a large proportion of Malayalam Unicode
        characters, indicating an untranslated / garbled transcript blob that would
        appear as random script to Discord viewers.  The full log file still keeps
        every line."""
        # Strip the leading timestamp prefix ("HH:MM:SS ") before measuring
        body = msg[9:] if len(msg) > 9 else msg
        ml_chars = sum(1 for c in body if '\u0D00' <= c <= '\u0D7F')
        total    = len(body.replace(' ', ''))
        return total > 0 and (ml_chars / total) > 0.35

    def emit(self, record):
        # Only known structured records cross the webhook boundary. Never use
        # ordinary log text, exception messages, provider output, or settings.
        try:
            is_decision = bool(getattr(record, "vv_delivery_event", False)
                               or getattr(record, "vv_decision_event", False))
            is_transcript = (bool(getattr(record, "vv_transcript_event", False))
                             and DISCORD_LOG_INCLUDE_TRANSCRIPTS)
            if not is_decision and not is_transcript:
                return
            message = record.getMessage()
            prefix = "TRANSCRIPT " if is_transcript else "DECISION "
            self._live.append(prefix + message)
        except Exception:
            # Logging must never affect STT or delivery.
            return


def send_sermon_notes_to_discord(notes: str):
    """Post sermon notes to DISCORD_NOTES_WEBHOOK_URL, chunked for Discord's 2000-char limit."""
    url = DISCORD_NOTES_WEBHOOK_URL.strip() if DISCORD_NOTES_WEBHOOK_URL else ""
    if not url:
        return
    LIMIT   = 1900
    header  = "📋 **Sermon Notes**\n"
    chunks  = []
    current = header
    for line in notes.splitlines():
        seg = line + "\n"
        if len(current) + len(seg) > LIMIT:
            chunks.append(current)
            current = seg
        else:
            current += seg
    if current.strip():
        chunks.append(current)
    for chunk in chunks:
        try:
            requests.post(url, json={"content": chunk}, timeout=10, verify=certifi.where())
            if len(chunks) > 1:
                import time as _t
                _t.sleep(0.5)
        except Exception as ex:
            logger.debug("Discord notes failed (%s)", type(ex).__name__)


_discord_live_log = _DiscordLiveLog()
logger.addHandler(_DiscordLogHandler(_discord_live_log))


# ── DEFAULTS ─────────────────────────────────────────────────────────────────
USE_XPATH             = sys.platform == "darwin"
USE_SARVAM            = False
show_malayalam_raw    = False
MALAYALAM_TRANSLITERATION = False
DEEPGRAM_LANGUAGE     = "en"
# Canonical session language as a short code ("en" | "hi" | "ml" | "multi").
# Engines that need the *actually selected* language (e.g. Google Cloud STT)
# read this rather than DEEPGRAM_LANGUAGE, which is a Deepgram-specific proxy
# that is intentionally not set in the Malayalam branch.
PRIMARY_LANGUAGE      = "en"
DISCORD_LOG_INCLUDE_TRANSCRIPTS = False
DEEPGRAM_MODEL        = "nova-3"
SARVAM_LANGUAGE       = "ml-IN"
PRIMARY_PARSER        = parse_eng
MIC_INDEX             = 1
RATE                  = 16000
CHUNK                 = 4096
REMOTE_URL            = "http://localhost:50010/control.html"
DEDUP_WINDOW          = 60
COOLDOWN              = 3.0
LLM_ENABLED           = True
LLM_CALL_COUNT           = 0
_llm_in_flight           = False
_llm_last_key            = None
_llm_last_time           = 0.0
_llm_last_dispatch_len   = 0    # Bug 5: track transcript length at last LLM dispatch
_last_explicit_ref_time  = 0.0  # Bug 3: timestamp of last explicitly-anchored ref delivery
_EXPLICIT_REF_EXPIRY     = 90.0 # seconds — thematic-only LLM hits require a recent explicit ref
_last_book_context_book  = None  # Bug 3+4: dedup — last book set by _apply_book_context_if_mentioned
_last_book_context_hash  = None  # Bug 4: hash of matched phrase to detect re-fires from same text
_last_book_context_time  = 0.0   # Bug 3: timestamp of last book context update
_BOOK_CONTEXT_STALE_SEC  = 120.0 # warn if context hasn't been refreshed in this many seconds
_BOOK_CONTEXT_CASUAL_RE  = re.compile(
    r'\b(?:taking\s+(?:it\s+)?from|reminded?\s+(?:me|us)\s+of'
    r'|you\s+know[\s,]+like|like\s+in|as\s+in|in\s+the\s+story\s+of'
    r'|(?:the\s+|a\s+)?[a-z]+\s+(?:who|that|which)\s+(?:said|told|spoke|wrote|taught|preached|proclaimed|declared|killed|was))\b',
    re.IGNORECASE,
)

# Bug 1 fix: Narrative / third-person reading guard.
# Phrases like "he was reading Isaiah 53" or "the Ethiopian found reading the book of Isaiah"
# are story narration — the current PREACHER is not announcing a passage switch.
# If one of these phrases precedes a book name we should NOT update context or present a verse.
# Extended: also catches person-title constructions like "Joel the prophet spoke about..."
# or "Matthew the tax collector" which are biographical references, not book anchors.
_NARRATIVE_READING_RE = re.compile(
    r'\b(?:'
    r'(?:he|she|they|the\s+\w+)\s+was\s+reading'       # "he was reading Isaiah"
    r'|(?:he|she|they)\s+were\s+reading'
    r'|(?:found|finds|seeing|saw)\s+(?:him|her|them|the\s+\w+)\s+reading'
    r'|(?:was|were)\s+(?:found\s+)?reading\s+from'
    r'|had\s+been\s+reading'
    r'|reading\s+from\s+the\s+(?:scroll|book|passage)\s+of'  # "reading from the scroll of Isaiah"
    r'|the\s+(?:scroll|passage|section|text|portion)\s+(?:he|she|they)\s+was\s+reading'
    # Person-title constructions that identify a name as a person, not a book:
    r'|(?:john|matthew|mark|luke|james|ruth|joel|job|amos|jonah|micah|peter|'
    r'jude|hosea|nahum|philemon|timothy|titus)\s+the\s+'
    r'(?:baptist|prophet(?:ess)?|apostle|disciple|evangelist|elder|'
    r'tax\s+collector|zealot|righteous|beloved|just)'
    r'|(?:the\s+)?(?:prophet|apostle|disciple|evangelist|elder)\s+'
    r'(?:john|matthew|mark|luke|james|joel|amos|jonah|micah|peter|jude|hosea|nahum)'
    r')\b',
    re.IGNORECASE,
)


def _get_contextual_anchor() -> tuple:
    """Return (book, chapter, verse) to use for contextual 'verse N' resolution.

    While a cross-reference overlay is active (within _XREF_ANCHOR_TTL seconds),
    contextual phrases like 'verse nine' should resolve against the *sermon* anchor,
    not the cross-reference that was just presented.  Once the TTL expires the xref
    overlay is considered gone and we fall back to current_book/chapter/verse.

    Logs the decision so operators can see why a particular anchor was chosen.
    """
    global _xref_anchor_book, _xref_anchor_chapter, _xref_anchor_verse, _xref_anchor_time
    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time

    explicit_chapter_age = (time.time() - _explicit_chapter_anchor_time
                            if _explicit_chapter_anchor_time else float('inf'))
    if (_explicit_chapter_anchor_book and _explicit_chapter_anchor_chapter
            and explicit_chapter_age < _XREF_ANCHOR_TTL):
        logger.debug(
            f"🎯 ANCHOR: using newer explicit chapter "
            f"{_explicit_chapter_anchor_book} {_explicit_chapter_anchor_chapter} "
            f"(age={explicit_chapter_age:.0f}s) over sermon/xref context"
        )
        return _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, None
    if _explicit_chapter_anchor_time and explicit_chapter_age >= _XREF_ANCHOR_TTL:
        _explicit_chapter_anchor_book = None
        _explicit_chapter_anchor_chapter = None
        _explicit_chapter_anchor_time = 0.0

    xref_age = time.time() - _xref_anchor_time if _xref_anchor_time else float('inf')
    xref_active = (
        _xref_anchor_book is not None
        and xref_age < _XREF_ANCHOR_TTL
        and _sermon_anchor_book is not None
    )

    if xref_active:
        logger.debug(
            f"🎯 ANCHOR: using SERMON ANCHOR {_sermon_anchor_book} {_sermon_anchor_chapter}:"
            f"{_sermon_anchor_verse or '?'} "
            f"(xref {_xref_anchor_book} {_xref_anchor_chapter}:{_xref_anchor_verse or '?'} "
            f"active, age={xref_age:.0f}s — contextual 'verse N' stays on sermon)"
        )
        return _sermon_anchor_book, _sermon_anchor_chapter, _sermon_anchor_verse

    if _xref_anchor_book is not None and xref_age >= _XREF_ANCHOR_TTL:
        # TTL expired — quietly drop the xref overlay
        _xref_anchor_book    = None
        _xref_anchor_chapter = None
        _xref_anchor_verse   = None
        _xref_anchor_time    = 0.0
        logger.debug("📎 XREF ANCHOR expired — reverting to current context")

    logger.debug(
        f"🎯 ANCHOR: using CURRENT CONTEXT {current_book} {current_chapter}:{current_verse or '?'}"
    )
    return current_book, current_chapter, current_verse


def _is_narrative_reading_context(text: str, book_name: str) -> bool:
    """Return True if 'book_name' appears in 'text' as part of a narrative
    description of *someone else* reading (e.g. 'he was reading Isaiah 53')
    rather than the preacher directly announcing a passage.

    When True, callers should skip any context switch or verse presentation
    that would result from the detected book reference.
    """
    m_narr = _NARRATIVE_READING_RE.search(text)
    if not m_narr:
        return False
    # The narrative phrase must appear BEFORE the book name in the sentence.
    m_book = re.search(rf'\b{re.escape(book_name)}\b', text, re.IGNORECASE)
    if not m_book:
        return False
    if m_narr.start() < m_book.start():
        logger.info(
            f"📖 NARRATIVE reading guard triggered: "
            f"'{m_narr.group(0).strip()}' precedes '{book_name}' — skipping context switch"
        )
        return True
    return False
# Bug 5: self-correction marker — discard text before the marker when parsing references
_CORRECTION_RE = re.compile(
    r'\b(sorry|i mean|i meant|excuse me)\b',
    re.IGNORECASE,
)
BIBLE_TRANSLATION     = "web"
DEEPGRAM_API_KEY      = ""
GROQ_API_KEY          = ""
GEMINI_API_KEY        = ""
CEREBRAS_API_KEY      = ""
MISTRAL_API_KEY       = ""
DISCORD_WEBHOOK_URL         = ""
DISCORD_LOG_WEBHOOK_URL     = ""
DISCORD_NOTES_WEBHOOK_URL   = ""
SARVAM_API_KEY        = ""
SARVAM_API_KEY_BACKUP = ""        # backup/personal key — used after primary hits a quota error
_sarvam_using_backup  = False     # per-session flag: True once we fall back to the backup key
ASSEMBLYAI_API_KEY    = ""
GLADIA_API_KEY        = ""
GLADIA_REGION         = "eu1"
AZURE_SPEECH_KEY      = ""
AZURE_SPEECH_REGION   = ""
AI4BHARAT_MODEL_PATH  = ""
GCP_CREDENTIALS_PATH  = ""
LOCAL_WHISPER_ENDPOINT = ""
STT_ENGINE            = "deepgram"   # "deepgram" | "assemblyai"
AAI_LANGUAGE          = "en"         # "en" | "hi" | "ml" | "multi"
AAI_TURN_CUTOFF_SEC   = 5            # force_endpoint interval in seconds (3–11)
GCP_INTERIM_FLUSH_SEC = 4            # GCP Malayalam soft-final flush interval (0 = off)

CONFIDENCE_THRESHOLD   = 0.75
REQUIRE_MANUAL_CONFIRM = True
CONFIRM_CALLBACK       = None
CONFIRM_REQUEST_CALLBACK = None
ASK_BEFORE_SENDING = False
REQUIRE_VERIFY         = True
_vtc_pending_ref     = None
_vtc_trigger_words   = []
_vtc_timer          = None
_vtc_source          = "UNKNOWN"
_vtc_stream          = None   # STT stream role that triggered the pending VTC
_vtc_candidate_id    = None
_vtc_lock = threading.RLock()
PANIC_KEY              = "esc"

LIVE_POINTS_PROMPT         = ""
LIVE_POINTS_CALLBACK       = None
LIVE_POINTS_GET_CURRENT_CB = None
LIVE_POINTS_STATUS_CALLBACK = None

SMART_AMEN_ENABLED  = True
AUTO_CLEAR_VERSE_ENABLED = True
AUTO_CLEAR_VERSE_SECONDS = 60
SMART_AMEN_KEYWORDS = [
    "let us pray",
    "let's pray",
    "please be seated",
    "bow our heads",
    "thank you jesus",
]
# Bug 4 fix: Smart Amen debounce timer (cancelled by panic key or new speech)
_smart_amen_timer: threading.Timer | None = None

VERSE_INTERRUPT_ENABLED  = False
SPOKEN_NUMERAL_MODE      = False
WORSHIP_MODE             = False
WORSHIP_SUPPRESSED_COUNT = 0
DELIVERY_HOLD            = False
_delivery_epoch          = 0
_verse_history: list     = []

# ── SCRIPTURE-READ MODE ───────────────────────────────────────────────────────
# Activated when the speaker signals a live bilingual / line-by-line Bible
# reading (e.g. "open your Bibles", "let's read", "I will read in English").
# While active the engine locks to the current book+chapter anchor and only
# accepts:
#   • the current verse
#   • the next verse in sequence
#   • an explicitly-requested verse in the same passage
# All stray numerals (sermon point counts, timestamps, crowd noise) and
# paraphrase fragments are suppressed unless they carry a clear verse signal.
SCRIPTURE_READ_MODE:          bool = False
_sr_locked_book:              str  = None   # book locked at entry
_sr_locked_chapter:           str  = None   # chapter locked at entry
_sr_expected_verse:           int  = None   # next verse the engine expects
_sr_entry_time:               float = 0.0   # when SCRIPTURE-READ was entered
_sr_last_language_hint:       str  = None   # "en" | "ml" | "hi" — current read language

# Phrases that trigger entry into SCRIPTURE-READ mode (case-insensitive)
_SR_ENTRY_PATTERNS = re.compile(
    r'\b(?:'
    r'open\s+your\s+bibles?'
    r'|let[\'s]*\s+(?:now\s+)?read'
    r'|(?:I|we)\s+(?:will|shall|am\s+going\s+to)\s+read'
    r'|read(?:ing)?\s+(?:from|in)\s+(?:english|malayalam|hindi|tamil|kannada|telugu|the\s+bible)'
    r'|I\s+(?:will|shall)\s+read\s+in\s+(?:english|malayalam|hindi|tamil|kannada|telugu)'
    r'|read\s+(?:together\s+)?(?:from\s+)?verse'
    r'|reading\s+(?:together|aloud|now)'
    r')\b',
    re.IGNORECASE,
)

# Stray-numeral patterns suppressed while SCRIPTURE-READ is active:
#   • timestamps  (12:30, 9:45 am/pm)
#   • sermon point numbers  (point 1, point one, first point, 1.)
#   • percentage/statistics  (50%, 30 percent)
#   • year references  (in 2024, year 1948)
_SR_STRAY_NUMERAL_RE = re.compile(
    r'(?:'
    r'\b\d{1,2}:\d{2}\s*(?:am|pm|a\.m\.|p\.m\.)\b'       # timestamps
    r'|\bpoint\s+(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b'  # sermon points
    r'|\b(?:first|second|third)\s+point\b'
    r'|\b\d+\.\s+(?=[A-Z])'                               # "1. Next idea"
    r'|\b\d+\s*%'                                         # percentages
    r'|\b\d+\s+percent\b'
    r'|\b(?:in\s+the\s+year|in|around|about|since|before|after)\s+\d{3,4}\b'  # year context
    r')',
    re.IGNORECASE,
)

# Exit signals — clear topic shift away from reading (e.g. sermon application)
_SR_EXIT_PATTERNS = re.compile(
    r'\b(?:'
    r'let\s+(?:me|us|\'s)\s+(?:now\s+)?(?:pray|preach|look\s+at|turn\s+to|talk\s+about)'
    r'|(?:sermon\s+)?(?:point|outline)\s+(?:number\s+)?\d+'
    r'|in\s+conclusion'
    r'|in\s+summary'
    r'|let\s+me\s+explain'
    r'|(?:this\s+(?:morning|evening|night)\s+)?'
    r'(?:we\s+(?:are\s+going\s+to|are|will|shall)|I\s+(?:am\s+going\s+to|will|shall))\s+'
    r'(?:study|preach|teach|discuss)'
    r'|(?:^|[.!?]\s*)(?:study|preach|teach|discuss)\b'
    r')\b',
    re.IGNORECASE,
)


def _enter_scripture_read_mode(language_hint: str = None) -> None:
    """Enter SCRIPTURE-READ mode, locking to the current book+chapter anchor."""
    global SCRIPTURE_READ_MODE, _sr_locked_book, _sr_locked_chapter
    global _sr_expected_verse, _sr_entry_time, _sr_last_language_hint
    if SCRIPTURE_READ_MODE:
        return  # already active
    anchor_book, anchor_chapter, anchor_verse = _get_contextual_anchor()
    if not anchor_book or not anchor_chapter:
        logger.info("📖 SCRIPTURE-READ: no anchor set — mode NOT entered (no book/chapter context)")
        return
    SCRIPTURE_READ_MODE     = True
    _sr_locked_book         = anchor_book
    _sr_locked_chapter      = anchor_chapter
    _sr_expected_verse      = (int(anchor_verse) if anchor_verse else None)
    _sr_entry_time          = time.time()
    _sr_last_language_hint  = language_hint
    logger.info(
        f"📖 SCRIPTURE-READ MODE ENTERED — locked to {_sr_locked_book} {_sr_locked_chapter}"
        f" (next expected v{_sr_expected_verse or '?'}) lang={language_hint or 'auto'}"
    )
    _session_decision("scripture_read_lock", "ENTERED", "Reading-intent phrase detected",
                      ref=f"{_sr_locked_book} {_sr_locked_chapter}", source="SCRIPTURE-READ",
                      expected_verse=_sr_expected_verse, language_hint=language_hint or "auto")


def _exit_scripture_read_mode(reason: str = "manual") -> None:
    """Exit SCRIPTURE-READ mode and clear locked state."""
    global SCRIPTURE_READ_MODE, _sr_locked_book, _sr_locked_chapter
    global _sr_expected_verse, _sr_entry_time, _sr_last_language_hint
    if not SCRIPTURE_READ_MODE:
        return
    old_book, old_chapter, old_expected = _sr_locked_book, _sr_locked_chapter, _sr_expected_verse
    SCRIPTURE_READ_MODE    = False
    _sr_locked_book        = None
    _sr_locked_chapter     = None
    _sr_expected_verse     = None
    _sr_entry_time         = 0.0
    _sr_last_language_hint = None
    logger.info(f"📖 SCRIPTURE-READ MODE EXITED ({reason})")
    _session_decision("scripture_read_lock", "EXITED", reason,
                      ref=f"{old_book} {old_chapter}" if old_book and old_chapter else None,
                      source="SCRIPTURE-READ", previous_expected_verse=old_expected)


def _scripture_read_check_entry_exit(text: str) -> None:
    """
    Inspect a raw transcript sentence for SCRIPTURE-READ entry/exit signals.
    Called early in _process_transcript_blob so the mode flag is up-to-date
    before the verse-detection layers run.
    """
    global _sr_expected_verse, _sr_last_language_hint

    # ── Entry detection ───────────────────────────────────────────────────────
    if not SCRIPTURE_READ_MODE:
        m_entry = _SR_ENTRY_PATTERNS.search(text)
        if m_entry:
            # Detect language hint if present
            lang_hint = None
            if re.search(r'\bmalayalam\b', text, re.IGNORECASE):
                lang_hint = "ml"
            elif re.search(r'\bhindi\b', text, re.IGNORECASE):
                lang_hint = "hi"
            elif re.search(r'\benglish\b', text, re.IGNORECASE):
                lang_hint = "en"
            _enter_scripture_read_mode(language_hint=lang_hint)
        return

    # ── Already in SCRIPTURE-READ — check for exit signals ───────────────────

    # 1. Language-switch hint update (bilingual reading — no exit, just update)
    if re.search(r'\b(?:now\s+)?(?:in|I\s+will\s+read\s+in)\s+(english|malayalam|hindi|tamil|kannada|telugu)\b',
                 text, re.IGNORECASE):
        m_lang = re.search(r'\b(english|malayalam|hindi|tamil|kannada|telugu)\b', text, re.IGNORECASE)
        if m_lang:
            new_lang = {"english": "en", "malayalam": "ml", "hindi": "hi",
                        "tamil": "ta", "kannada": "kn", "telugu": "te"}.get(m_lang.group(1).lower())
            if new_lang and new_lang != _sr_last_language_hint:
                _sr_last_language_hint = new_lang
                logger.info(f"📖 SCRIPTURE-READ: language hint updated → {new_lang}")
        return  # Never exit on a language-switch mid-reading

    # 2. Clear new anchor in a DIFFERENT book or chapter → exit
    # (handled externally in set_context / deliver_verse — see deliver_verse patch below)

    # 3. Explicit exit keywords (topic shift)
    if _SR_EXIT_PATTERNS.search(text):
        _exit_scripture_read_mode(reason="topic-shift keyword")
        return


def _scripture_read_filter(text: str) -> str:
    """
    When SCRIPTURE-READ is active, scrub stray numerals that are NOT verse
    signals before handing the text to the detection layers.
    Returns the cleaned text (may be unchanged if nothing was scrubbed).
    """
    if not SCRIPTURE_READ_MODE:
        return text
    cleaned = _SR_STRAY_NUMERAL_RE.sub("", text)
    if cleaned != text:
        logger.debug(f"📖 SR-FILTER: scrubbed stray numerals → '{cleaned.strip()}'")
    return cleaned


def _scripture_read_verse_allowed(ref: str, *, explicit_reference: bool = False) -> bool:
    """
    Returns True if *ref* is admissible while SCRIPTURE-READ is active.
    Admissible means:
      • Same locked book and chapter   AND
      • Verse is the expected next verse, the current verse, or at most 2 ahead
        (to handle minor mis-transcriptions), OR
      • The caller has already established explicit verse or full-reference
        evidence in the current transcript excerpt.
    """
    if not SCRIPTURE_READ_MODE:
        return True  # no restriction outside the mode
    if not _sr_locked_book or not _sr_locked_chapter:
        return True  # guard: mode entered without anchor — be permissive

    if explicit_reference:
        return True

    parts = ref.split()
    if ":" not in parts[-1]:
        # Chapter-only ref — allow if same locked book/chapter
        ref_book    = " ".join(parts)
        ref_chapter = None
    else:
        ref_chapter = parts[-1].split(":")[0]
        ref_book    = " ".join(parts[:-1])
        verse_str   = parts[-1].split(":")[1]

    # Book must match
    if ref_book.lower() != _sr_locked_book.lower():
        logger.debug(f"📖 SR-BLOCK: {ref} — wrong book (locked={_sr_locked_book})")
        return False

    # Chapter must match
    if ref_chapter and ref_chapter != _sr_locked_chapter:
        logger.debug(f"📖 SR-BLOCK: {ref} — wrong chapter (locked={_sr_locked_chapter})")
        return False

    # Verse window check
    if ref_chapter:
        try:
            v = int(verse_str)
            if _sr_expected_verse is not None:
                # Allow: expected, expected-1 (current), expected+1, expected+2
                if not (_sr_expected_verse - 1 <= v <= _sr_expected_verse + 2):
                    logger.debug(
                        f"📖 SR-BLOCK: {ref} — verse {v} outside window "
                        f"[{max(1,_sr_expected_verse-1)}..{_sr_expected_verse+2}] "
                        f"(expected={_sr_expected_verse})"
                    )
                    return False
        except ValueError:
            pass  # non-numeric verse — let through

    return True


def scripture_read_advance_expected(verse_num: int) -> None:
    """Called by deliver_verse when a verse is shown during SCRIPTURE-READ mode
    to advance the expected-next-verse pointer."""
    global _sr_expected_verse
    if SCRIPTURE_READ_MODE and verse_num is not None:
        _sr_expected_verse = verse_num + 1
        logger.debug(f"📖 SR: expected verse advanced → {_sr_expected_verse}")

# ── LLM CLIENTS (initialised in configure()) ─────────────────────────────────
groq_client     = None   # verse extraction only            (Groq verse model)
cerebras_client = None   # live outline + summary fallback  (Cerebras gpt-oss-120b)
mistral_client  = None   # sermon summary primary           (Mistral mistral-large-latest)

# ── LOCAL LLM (Ollama) — opt-in, per-role, OFF by default ────────────────────
# local_llm_client stays None unless the master toggle is on, so every guard
# below short-circuits on the first term and NOTHING local-LLM-related runs in
# the default configuration.
LOCAL_LLM_ENABLED    = False
LOCAL_LLM_ENDPOINT   = DEFAULT_LOCAL_LLM_ENDPOINT
LOCAL_LLM_HOST       = "127.0.0.1"   # legacy mirror, kept for external readers
LOCAL_LLM_PORT       = 11434         # legacy mirror, kept for external readers
LOCAL_LLM_MODEL      = ""            # shared fallback model (also the watcher's)
LOCAL_LLM_TIMEOUT    = 45.0          # base timeout; per-role budgets derive from it
LOCAL_LLM_ON_FAILURE = "fallback"    # "fallback" (use the cloud tier) | "skip"
LOCAL_LLM_ROLES: dict = {}           # role → "cloud" | "local"; empty when disabled
LOCAL_LLM_MODELS: dict = {}          # role → effective model name; empty when disabled
LOCAL_LLM_KEEP_ALIVE: dict = {}      # role → keep_alive string; empty when disabled
local_llm_clients: dict = {}         # role → _LocalLLMClient; empty when disabled
local_llm_client     = None          # legacy alias → the verse-role client

# Role ids used by the per-role selector. The Contextual Watcher is deliberately
# NOT in this map: it already has its own provider dropdown, and "local" is now
# one of that dropdown's values (see _watcher_clients_for_provider).
LOCAL_LLM_ROLE_IDS = ("verse", "outline", "summary")


def _local_llm_available() -> bool:
    """True when the master toggle is on AND at least one client was built."""
    return bool(LOCAL_LLM_ENABLED) and bool(local_llm_clients)


def _local_client_for(role: str):
    """The client that serves `role` — its own model and its own timeout budget.

    Falls back to the verse client (the small/fast one) for any role that was not
    given a client of its own, e.g. the Contextual Watcher.
    """
    return local_llm_clients.get(role) or local_llm_clients.get("verse")


def _local_llm_active_for(role: str) -> bool:
    """True when `role` should be served by the local LLM this session.

    First term is the master toggle, so when the feature is off this is a single
    boolean read — no dict lookup, no client attribute access, no network."""
    return bool(LOCAL_LLM_ENABLED) and LOCAL_LLM_ROLES.get(role) == "local" \
        and local_llm_clients.get(role) is not None


def _log_local_llm_failure(role: str, exc: Exception) -> None:
    kind = getattr(exc, "kind", "error")
    client = local_llm_clients.get(role)
    where  = client.endpoint_kind if client is not None else "unknown"
    hint = {
        "refused": "is Ollama running on the model host?  `ollama serve`",
        "timeout": "raise the Local LLM timeout, or use a smaller model",
        "dns":     "check the Local Ollama Endpoint in Advanced Settings",
        "auth":    "set the token / access headers for this remote endpoint",
        "model":   "`ollama list` on the model host shows what is installed",
        "http":    "check the model name — `ollama list` shows what is pulled",
        "invalid": "the endpoint answered but not with a chat completion",
    }.get(kind, "")
    logger.error(
        f"🖥️ Local Ollama request failed: role={LOCAL_LLM_ROLE_LOG_NAMES.get(role, role)} "
        f"status={kind} endpoint={where} — {exc}"
        + (f"  →  {hint}" if hint else "")
    )


def _role_completion(role: str, messages: list, cloud_client, cloud_model: str,
                     *, temperature: float = 0.2, max_tokens=None,
                     local_only_kwargs: dict = None, request_timeout=None,
                     cancellation_check=None):
    """The ONE routing point for a per-role LLM call.

    • Role left on "Cloud (default)" → identical to the pre-existing call:
      cloud_client.chat.completions.create(model=cloud_model, messages=…).
    • Role switched to "Local LLM"   → the local client is tried first; on
      failure the behaviour follows LOCAL_LLM_ON_FAILURE:
          "fallback" → transparently retry on the cloud client for that role
          "skip"     → raise LocalLLMSkipped so the caller's existing
                       except-branch treats it as "no result this cycle"
      (never a crash, never a retry storm — one local attempt per cycle).

    `local_only_kwargs` (e.g. {"num_ctx": 2048}) is forwarded ONLY to the local
    client — cloud providers don't accept Ollama-specific options and would
    error on an unknown kwarg.

    Callers are already on daemon threads / executors, so a slow local model
    delays only that background task, never the STT pipeline.
    """
    if _cloud_router_for(role):
        return _free_cloud_completion(role, messages=messages, temperature=temperature,
                                      max_tokens=max_tokens, request_timeout=request_timeout,
                                      cancellation_check=cancellation_check)
    if _local_llm_active_for(role):
        _client = _local_client_for(role)
        try:
            return _client.chat.completions.create(
                model=_client.model, messages=messages,
                temperature=temperature, max_tokens=max_tokens,
                **({'timeout': request_timeout} if request_timeout is not None else {}),
                **(local_only_kwargs or {}),
            )
        except Exception as e:
            _log_local_llm_failure(role, e)
            if LOCAL_LLM_ON_FAILURE != "fallback" or cloud_client is None:
                raise LocalLLMSkipped(
                    f"local LLM unavailable for '{role}' — skipping this cycle"
                ) from e
            logger.warning(
                f"🔁 Local LLM [{role}] unavailable — falling back to cloud ({cloud_model})"
            )
    if cloud_client is None:
        raise LocalLLMSkipped(f"no LLM client available for '{role}'")
    return cloud_client.chat.completions.create(
        model=cloud_model, messages=messages,
        temperature=temperature, max_tokens=max_tokens,
        **({'timeout': request_timeout} if request_timeout is not None else {}),
    )


def _role_has_llm(role: str, *cloud_clients) -> bool:
    """True when `role` can produce a result at all — either it is routed to a
    live local client, or at least one cloud client exists for it."""
    router = _cloud_router_for(role)
    if router:
        return router.available(role)
    if role == 'outline' and FREEPI_OUTLINE_PROVIDER == 'freepi': return FREEPI_OUTLINE_CLIENT is not None
    if role == 'summary' and FREEPI_SUMMARY_PROVIDER == 'freepi': return FREEPI_SUMMARY_CLIENT is not None
    if role == 'watcher' and WATCHER_PROVIDER == 'freepi': return FREEPI_WATCHER_CLIENT is not None
    return _local_llm_active_for(role) or any(c is not None for c in cloud_clients)


def test_local_llm_connection(endpoint: str = "", model: str = "",
                              timeout: float = 10.0,
                              auth_token: str = "", extra_headers="",
                              host: str = "", port=11434) -> tuple:
    """GUI-callable one-shot probe of a local OR remote Ollama endpoint.

    Returns (ok: bool, message: str). Never raises, never touches any engine
    state, works with the engine stopped, and never puts a credential value in
    its message — the GUI calls it from a daemon thread behind the
    "Test Connection" button.

    `host`/`port` remain accepted so an older caller still works; `endpoint`
    supersedes them.
    """
    raw = str(endpoint or "").strip()
    if not raw:
        raw = _legacy_host_port_endpoint(host, port)
    base  = normalize_ollama_endpoint(raw)
    kind  = local_llm_endpoint_kind(base)
    model = (model or "").strip()
    try:
        timeout = max(5.0, min(180.0, float(timeout or 45.0)))
    except (TypeError, ValueError):
        timeout = 45.0

    if not model:
        return (False, "No model name set. Enter e.g. llama3.1:8b (see `ollama list`).")

    headers, hdr_err = build_local_llm_headers(auth_token, extra_headers)
    if hdr_err:
        return (False, f"Extra request headers: {hdr_err}")
    hdr_names = describe_local_llm_headers(headers)

    # Best-effort informational probe: Ollama lists installed models here. A
    # server that is not Ollama simply 404s and we fall through to the chat test.
    # Lightweight and short-timeout by design — this is the "is the endpoint/
    # auth even reachable" check, separate from the (possibly slow) model test
    # below, so a cold-loading model never gets blamed for an auth failure.
    available = []
    _probe_t0 = time.time()
    try:
        vkw = {"timeout": min(timeout, 8.0)}
        if base.lower().startswith("https://"):
            vkw["verify"] = certifi.where()
        tr = requests.get(f"{base}/api/tags", headers=headers,
                          allow_redirects=False, **vkw)
        _probe_elapsed = time.time() - _probe_t0
        if tr.status_code == 200:
            available = [m.get("name", "") for m in (tr.json().get("models") or [])]
            logger.info(f"Local LLM endpoint/auth probe: {_probe_elapsed:.2f}s — "
                        f"{base} reachable, auth headers accepted [{hdr_names}]")
        elif tr.status_code in (301, 302, 303, 307, 308, 401, 403):
            logger.warning(f"Local LLM endpoint/auth probe: {_probe_elapsed:.2f}s — "
                           f"{base} rejected the request (HTTP {tr.status_code})")
            return (False,
                    f"{base} did not authenticate the request (HTTP {tr.status_code}).\n"
                    f"Sent headers: {hdr_names}\n"
                    f"A protected endpoint needs a service token / bearer token — see "
                    f"docs/LOCAL_LLM_REMOTE_ACCESS.md.")
    except Exception:
        pass   # not fatal — the chat call below is the actual test

    if available and model not in available:
        # Ollama also resolves "llama3.1" → "llama3.1:latest"; accept that.
        if not any(a.split(":")[0] == model.split(":")[0] for a in available):
            return (False,
                    f"Connected to {base}, but model '{model}' is not installed there.\n"
                    f"Available: {', '.join(available[:8]) or '(none)'}\n"
                    f"On the model host run:  ollama pull {model}")

    logger.info(f"Local LLM model test: model={model!r}, timeout={timeout:g}s, "
                f"endpoint={base}")
    t0 = time.time()
    try:
        client = _LocalLLMClient(endpoint=base, model=model, timeout=timeout,
                                 headers=headers, role="")
        resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Reply with the single word: OK"}],
            # Generous on purpose. A reasoning model (qwen3, deepseek-r1, …)
            # spends tokens thinking BEFORE it answers, so a tight cap here made
            # a perfectly healthy model look broken.
            temperature=0.0, max_tokens=256,
        )
        reply = (resp.choices[0].message.content or "").strip()
    except LocalLLMError as e:
        elapsed = time.time() - t0
        if e.kind == "timeout":
            logger.warning(f"Local LLM model test: model={model!r} cold-load/inference "
                           f"timeout — no answer within {timeout:g}s configured timeout "
                           f"({elapsed:.2f}s elapsed)")
        else:
            logger.warning(f"Local LLM model test: model={model!r} failed "
                           f"({e.kind}) after {elapsed:.2f}s")
        pretty = {
            "refused": f"Connection refused — nothing is listening on {base}.\n"
                       f"On the model host, Ollama should already be running "
                       f"(it starts with Windows).\n"
                       f"From another computer, point this at your protected HTTPS "
                       f"endpoint, not at port 11434.",
            "timeout": f"Model test timed out after {timeout:g}s (your configured "
                       f"Timeout (s)), endpoint may still be reachable.\n"
                       f"{base} was reachable — {model} likely needs more time to "
                       f"cold-load or finish answering.\n"
                       f"Raise Timeout (s) for large/cold models, or try a smaller one.",
            "dns":     f"Could not resolve the host in '{base}'. Check the "
                       f"Local Ollama Endpoint in Advanced Settings.",
            "auth":    f"{base} did not accept the request.\n"
                       f"Sent headers: {hdr_names}\n{e.detail}",
            "model":   f"{e.detail}",
            "network": f"Network error reaching {base}:\n{e.detail}",
            "http":    f"{base} answered with an error:\n{e.detail}",
            "invalid": f"{base} answered, but not with a usable chat completion:\n{e.detail}",
        }.get(e.kind, f"{base}: {e.detail}")
        return (False, pretty)
    except Exception as e:
        return (False, f"Unexpected error contacting {base}:\n{type(e).__name__}: {e}")

    took = time.time() - t0
    logger.info(f"Local LLM model test: model={model!r} succeeded in {took:.2f}s "
               f"(timeout budget {timeout:g}s)")
    return (True,
            f"Connected to {base}  ({kind} endpoint)\n"
            f"Model : {model}\n"
            f"Auth headers sent: {hdr_names}\n"
            f"Reply : {reply[:60]}\n"
            f"Round-trip: {took:.2f}s")


def warm_local_llm_model(endpoint: str = "", model: str = "", timeout: float = 45.0,
                         auth_token: str = "", extra_headers: str = "",
                         role: str = "", keep_alive: str = "",
                         host: str = "", port=11434) -> tuple:
    """GUI-callable one-shot warmup of a local OR remote Ollama endpoint.

    Sends ONE minimal request so the model loads into memory and Ollama begins
    honouring `keep_alive` for it — meant to be clicked before a service starts
    so the FIRST real request during the service is already warm.

    When `role` is given ("verse"/"outline"/"summary"/"watcher"), the warmup
    request reproduces that role's REAL production temperature/max_tokens/
    num_ctx (LOCAL_LLM_ROLE_REQUEST_PARAMS) and keep_alive
    (local_llm_role_keep_alive) — Ollama reloads a model whenever num_ctx
    differs from the last request, so warming with different options than
    production would leave the model reloading anyway on the first real call,
    defeating the point of warming it up first. `role` left blank ("") keeps
    the old generic probe behaviour: a small fixed token cap and no num_ctx —
    use this for an arbitrary model/endpoint check that isn't standing in for
    a specific role's live traffic. An explicit `keep_alive` always wins over
    the role's default.

    Mirrors test_local_llm_connection()'s endpoint/header/timeout handling,
    but never surfaces the model's reply text — only success/failure + timing.
    Returns (ok: bool, message: str). Never raises. Safe to call from a daemon
    thread with the engine stopped — same contract as test_local_llm_connection.
    """
    raw = str(endpoint or "").strip()
    if not raw:
        raw = _legacy_host_port_endpoint(host, port)
    base  = normalize_ollama_endpoint(raw)
    kind  = local_llm_endpoint_kind(base)
    model = (model or "").strip()
    try:
        timeout = max(5.0, min(180.0, float(timeout or 45.0)))
    except (TypeError, ValueError):
        timeout = 45.0

    role = str(role or "").strip().lower()
    if role:
        _p = local_llm_role_request_params(role)
        _temperature = _p["temperature"]
        # A generation cap of None (outline/summary's real production value)
        # is fine for a real prompt but risky for a synthetic warmup ping —
        # bound it modestly here. This does NOT affect whether the model
        # reloads: only num_ctx (matched below) does.
        _max_tokens = _p["max_tokens"] if _p["max_tokens"] is not None else 16
        _num_ctx    = _p.get("num_ctx")
        _keep_alive = str(keep_alive or "").strip() or local_llm_role_keep_alive(role)
    else:
        _temperature, _max_tokens, _num_ctx = 0.0, 8, None
        _keep_alive = str(keep_alive or "").strip() or "30m"

    if not model:
        return (False, "No model name set. Enter e.g. llama3.1:8b (see `ollama list`).")

    headers, hdr_err = build_local_llm_headers(auth_token, extra_headers)
    if hdr_err:
        return (False, f"Extra request headers: {hdr_err}")

    logger.info(
        f"Local LLM warmup role={role or 'generic'} model={model} "
        f"num_ctx={_num_ctx or '(server default)'} keep_alive={_keep_alive}"
    )
    t0 = time.time()
    try:
        client = _LocalLLMClient(endpoint=base, model=model, timeout=timeout,
                                 headers=headers, role=role, keep_alive=_keep_alive)
        _create_kwargs = {"temperature": _temperature, "max_tokens": _max_tokens}
        if _num_ctx:
            _create_kwargs["num_ctx"] = _num_ctx
        client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "Reply with the single word: OK"}],
            **_create_kwargs,
        )
    except LocalLLMError as e:
        elapsed = time.time() - t0
        logger.warning(f"🔥 Local LLM warmup failed: role={role or 'generic'} model={model!r} "
                       f"endpoint={kind} elapsed={elapsed:.2f}s status={e.kind} — {e.detail}")
        return (False, f"{base}: {e.detail}")
    except Exception as e:
        elapsed = time.time() - t0
        logger.warning(f"🔥 Local LLM warmup failed: role={role or 'generic'} model={model!r} "
                       f"endpoint={kind} elapsed={elapsed:.2f}s — {type(e).__name__}: {e}")
        return (False, f"Unexpected error: {type(e).__name__}: {e}")

    elapsed = time.time() - t0
    logger.info(f"🔥 Local LLM warmup succeeded: role={role or 'generic'} model={model!r} "
               f"endpoint={kind} elapsed={elapsed:.2f}s keep_alive={_keep_alive}")
    return (True, f"{model} warmed in {elapsed:.2f}s at {base} ({kind} endpoint) — "
                  f"role={role or 'generic'}, keep_alive={_keep_alive}")


def warm_all_local_llm_roles(clients=None, cancelled=None, on_result=None) -> list:
    """Warm every role currently routed to the local LLM, using the SAME
    already-built clients the live pipeline uses AND that role's REAL
    production temperature/max_tokens/num_ctx (LOCAL_LLM_ROLE_REQUEST_PARAMS).
    Reproducing the exact request shape matters because Ollama reloads a model
    whenever num_ctx changes — warming with different options than production
    would leave the model reloading anyway on the first real request.

    Meant for the opt-in "Warm Local Model at Service Start" setting: called
    once, right after Start, on a background thread — never on the asyncio
    event loop or the CustomTkinter main thread. A slow/cold model here delays
    nothing but this one warmup pass.

    Returns a list of (role, ok, message, elapsed_seconds). The desktop host
    can supply a captured client map, cancellation between roles and a result
    callback. The GUI's default no-argument behavior is unchanged.
    """
    results = []
    if clients is None:
        if not _local_llm_available():
            return results
        clients = dict(local_llm_clients)
    for role, client in sorted(clients.items()):
        if cancelled and cancelled():
            break
        _p = local_llm_role_request_params(role)
        _max_tokens = _p["max_tokens"] if _p["max_tokens"] is not None else 16
        _num_ctx    = _p.get("num_ctx")
        t0 = time.time()
        logger.info(
            f"Local LLM warmup role={role} model={client.model} "
            f"num_ctx={_num_ctx or '(server default)'} keep_alive={client.keep_alive}"
        )
        try:
            _create_kwargs = {"temperature": _p["temperature"], "max_tokens": _max_tokens}
            if _num_ctx:
                _create_kwargs["num_ctx"] = _num_ctx
            client.chat.completions.create(
                model=client.model,
                messages=[{"role": "user", "content": "Reply with the single word: OK"}],
                **_create_kwargs,
            )
            elapsed = time.time() - t0
            logger.info(f"🔥 Local LLM warmup succeeded: role={role} model={client.model!r} "
                       f"elapsed={elapsed:.2f}s keep_alive={client.keep_alive}")
            results.append((role, True,
                            f"{client.model} warmed in {elapsed:.2f}s", elapsed))
        except Exception as e:
            elapsed = time.time() - t0
            kind = getattr(e, "kind", "error")
            logger.warning(f"🔥 Local LLM warmup failed: role={role} model={client.model!r} "
                           f"elapsed={elapsed:.2f}s status={kind} — {e}")
            results.append((role, False, f"{client.model}: {e}", elapsed))
        if on_result:
            on_result(results[-1])
    return results


# Bug 4: track highest verse presented per chapter this session so returning to
# a chapter resumes from the last known verse instead of re-presenting bare chapter.
_session_verse_high_water: dict = {}  # "Book chapter" → highest verse int seen this session

# Bug ML-3 fix: track last-presented verse number so contextual detection can
# reject backward jumps (e.g. jumping back to v1 when sermon is at v17).
_last_presented_verse_num: int = 0        # ordinal of last verse sent to display
_last_presented_verse_book_chap: str = "" # "Book chapter" key matching the above

# ── HARD CONFIRMATION GATE ────────────────────────────────────────────────────
# The hard confirmation gate has been REMOVED.  Previously, inferred detections
# (PARSER, CONTEXTUAL, SEQUENTIAL, LLM, RANGE, READ-INTENT, etc.) were held in a
# 45-second confirmation window and required two independent hits before firing.
# This caused unacceptable latency — the preacher would say a verse and the
# display would not update until the second hit (or not at all).
#
# Now, all detections pass straight through.  The individual layers have their
# own internal guards (e.g. LLM has anchor-match suppression + hardened prompt).
# The gate variables below are kept as no-ops for backward compatibility with
# any external code that might reference them, but they are no longer used.
_GATE_WINDOW_SECS: float = 0.0    # DEPRECATED — gate removed
_gate_pending: dict = {}          # DEPRECATED — gate removed

# ── Contextual-floor bypass flags ──────────────────────────────────────────────
# CONTEXT_FLOOR_EXPLICIT_BYPASS: when True, the ML-3 backward-jump floor is
# skipped for any transcript that contains an explicit book + chapter + verse
# reference (e.g. "Daniel 11:5", "Acts chapter 9 verse 15").  Explicit refs are
# always allowed regardless of what verse was last presented.
CONTEXT_FLOOR_EXPLICIT_BYPASS: bool = True

# ── SYSTEM-ACTION QUARANTINE ──────────────────────────────────────────────────
# When the operator performs a manual context change, clicks the chapter browser,
# injects verse history, or restores a session snapshot, the engine enters a
# short quarantine window.  During that window all *inferred* detections
# (CONTEXTUAL, SEQUENTIAL, LLM, RANGE, READ-INTENT, PARSER, SIMPLE …) are
# suppressed unless fresh spoken evidence arrives — i.e. the live transcript has
# grown by at least _QUARANTINE_MIN_NEW_CHARS characters AND the new tail
# contains an explicit verse signal (full ref, or "verse N" keyword).
#
# This is the OPPOSITE of the old CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS behaviour.
# Previously set_context() LOWERED the contextual floor for 30 s (making it
# easier to fire inferred detections).  That caused system-side navigation to
# silently steer the parser.  The quarantine instead RAISES the bar: manual /
# system events are metadata only; spoken intent is still required.
#
# Sources that ALWAYS bypass the quarantine (no change):
#   FAST-PATH, TRANSLATION-PATH, QUEUE, NEXT VERSE, ONWARDS
# (These require either an explicit spoken ref or are already in locked mode.)
#
# The old flag is kept with its name so callers compile; its logic is inverted.
CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS: bool = True   # now means "quarantine on manual set"
_MANUAL_CONTEXT_BYPASS_WINDOW: float       = 45.0  # quarantine length in seconds
_manual_context_set_time: float            = 0.0   # timestamp of last quarantine-opening event
_quarantine_transcript_offset: int         = 0     # len(full_sermon_transcript) when quarantine opened
_QUARANTINE_MIN_NEW_CHARS: int             = 40    # chars of new speech needed to clear quarantine early
LIVE_POINTS_ENABLED  = False   # Bug 8: guard — True only when LLM outline is enabled
SILENCE_TIMEOUT      = 60      # Feature 6: auto-stop after N seconds without a transcript line
_last_transcript_time = 0.0    # Feature 6: timestamp of last received transcript line
# Bug 1: latch to prevent RANGE_DETECTED from re-firing on the same passage
_range_latch_active = False
_range_latch_ref = None  # Track which reference triggered the range latch
# Bug 2: track last presented book+chapter for deduplication
_last_presented_book_chapter = None
_last_presented_time = 0.0
# Bug 3: track last processed sentence to detect repetitions

# ── DUAL STT GLOBALS ──────────────────────────────────────────────────────────
DUAL_STT_ENABLED              = False
SECONDARY_LANGUAGE            = None   # "en" | "hi" | "ml"
SECONDARY_PARSER              = None   # parse_eng / parse_hindi / parse_ml
SECONDARY_DEEPGRAM_LANGUAGE   = "en"
SECONDARY_DEEPGRAM_MODEL      = "nova-3"
SECONDARY_USE_SARVAM          = False
SECONDARY_STT_ENGINE          = "deepgram"   # "deepgram" | "sarvam" | "assemblyai"
full_sermon_transcript_secondary = ""  # clean secondary-only buffer

# ── CONTEXTUAL VERSE WATCHER GLOBALS (Part 2 wiring) ──────────────────────────
# The watcher instance is (re)built fresh inside configure() for each session.
# WATCHER_SUGGESTION_CALLBACK is the GUI hook: the engine forwards every
# actionable suggestion (auto + passive) to it so the Suggestions panel can
# render. It is marshalled to the Tk thread on the GUI side — never called on it
# here. Both stay None (feature dormant) if the module failed to import or no GUI
# callback was supplied.
_verse_watcher: "ContextualVerseWatcher | None" = None
WATCHER_SUGGESTION_CALLBACK = None
WATCHER_REQUIRE_APPROVAL = False


def _watcher_clients_for_provider(provider: str):
    """Map the Part-3 provider setting to (primary_client, primary_model,
    fallback_client, fallback_model), reusing the SAME chat clients already built
    in configure() (groq_client / cerebras_client / mistral_client). The fallback
    is always a different provider so a single-provider outage still yields a
    result. Unknown/blank → Groq (the fast default). Missing clients just resolve
    to None and the watcher degrades gracefully (skips that attempt)."""
    watcher_router = _cloud_router_for('watcher')
    if watcher_router:
        return (watcher_router.watcher_client(), 'AI Auto' if watcher_router is _ai_auto_router else 'free-profile', None, '')
    p = (provider or "groq").lower().strip()
    if p == 'freepi':
        client = _freepi_role_client('watcher')
        return (client, getattr(client, 'model', 'deepseek-v4.1-flash'), None, '')
    if p == "local":
        # "Local LLM" chosen in the Watcher Provider dropdown. Honoured only when
        # the master toggle is on and the client built; otherwise we log once and
        # fall through to the Groq default so the watcher still works.
        _wc = _local_client_for("watcher")
        if _local_llm_available() and _wc is not None:
            if LOCAL_LLM_ON_FAILURE == "fallback":
                _fb, _fm = ((groq_client, GROQ_VERSE_MODEL) if groq_client
                            else (cerebras_client, "llama3.1-8b"))
            else:
                _fb, _fm = (None, "")
            return (_wc, _wc.model, _fb, _fm)
        logger.warning(
            "🔭 Watcher provider is 'Local LLM' but the local LLM is disabled or "
            "unconfigured — using Groq for the watcher instead."
        )
    if p == "cerebras":
        return (cerebras_client, "llama3.1-8b",
                groq_client,     GROQ_VERSE_MODEL)
    if p == "mistral":
        return (mistral_client,  "mistral-large-latest",
                groq_client,     GROQ_VERSE_MODEL)
    # default: Groq primary, Cerebras fallback (mirrors extract_verse_with_llm /
    # _llm_semantic_match model choices).
    return (groq_client,     GROQ_VERSE_MODEL,
            cerebras_client, "llama3.1-8b")


def _handle_watcher_suggestion(sug) -> None:
    """on_suggestion sink for the ContextualVerseWatcher (runs on the engine
    asyncio loop thread).

    • Desktop approval-only mode forwards all advice without presenting it.
    • Legacy AUTO_SUGGEST → present immediately through the SAME pathway the existing
      LLM fallback uses (deliver_verse → controller.send_verse). This is
      independent of the GUI, so auto-presentation still works even with no
      Suggestions panel attached.
    • Everything actionable (auto + passive) is then forwarded to the GUI panel
      callback for display. The watcher only ever emits AUTO/PASSIVE (DISCARD is
      dropped internally), so no filtering is needed here.
    """
    try:
        ref = getattr(sug, "suggested_reference", None)
        suggestion_epoch = getattr(sug, "delivery_epoch", None)
        if suggestion_epoch is not None and suggestion_epoch != _delivery_epoch: return

        if (WatcherStatus is not None
                and not WATCHER_REQUIRE_APPROVAL
                and sug.status == WatcherStatus.AUTO_SUGGEST
                and ref):
            ctrl = _controller
            # Present even without a controller so the delivery boundary records
            # the unavailable-controller outcome rather than silently losing it.
            if ref:
                # Present on a daemon thread, exactly like the LLM fallback path
                # (llm_task): deliver_verse → send_verse does a blocking Selenium
                # call, so keep it OFF the engine's asyncio loop thread.
                # source="WATCHER" is in _BYPASS_SOURCES, so this mirrors the LLM
                # auto-present behaviour (bypasses the confirmation gate /
                # quarantine just like source="LLM").
                _conf   = sug.confidence
                _stream = getattr(sug, "stream", None)   # "primary" | "secondary"
                dispatch_epoch = _delivery_epoch

                def _present(_ref=ref, _c=_conf, _ctrl=ctrl, _st=_stream):
                    try:
                        if dispatch_epoch != _delivery_epoch: return
                        deliver_verse(_ref, _ctrl, bypass_cooldown=False,
                                      confidence=_c, source="WATCHER", stream=_st, expected_epoch=dispatch_epoch)
                    except Exception as e:
                        logger.error(f"🔭 watcher auto-present failed: {e}")

                threading.Thread(target=_present, daemon=True).start()

        cb = WATCHER_SUGGESTION_CALLBACK
        if cb is not None:
            try:
                cb(sug)
            except Exception as e:
                logger.debug(f"🔭 watcher GUI callback error: {e}")
    except Exception as e:
        logger.debug(f"🔭 _handle_watcher_suggestion error: {e}")


def get_watcher_status() -> dict:
    """GUI-callable live status of the Contextual Verse Watcher, so the panel can
    show whether it's actually running/reading (vs the silent 'No suggestions
    yet' state). `active` is True only when the watcher was built this session
    (i.e. enabled in settings)."""
    w = _verse_watcher
    if w is None:
        return {
            "active": False, "enabled": False, "has_clients": False,
            "cycles": 0, "last_cycle_ts": 0.0, "suggested": 0,
            "discarded": 0, "last_status": "", "provider": "",
        }
    try:
        st = w.status()
        st["approval_only"] = WATCHER_REQUIRE_APPROVAL
        watcher_router = _cloud_router_for('watcher')
        st["effective_route"] = ("AI Auto" if watcher_router is _ai_auto_router else "free-profile") if watcher_router else st.get("provider", "")
        if watcher_router is not None:
            kind = watcher_router.snapshot().get("watcher", {}).get("kind")
            if kind in ("rate", "quota", "budget"): st["cycle_state"] = "rate_limited" if kind == "rate" else "budget_limited"
            elif kind in ("auth", "entitlement"): st["cycle_state"] = "configuration_required"
        st["active"] = True
        return st
    except Exception as e:
        logger.debug(f"🔭 get_watcher_status error: {e}")
        return {"active": False, "enabled": False, "has_clients": False,
                "cycles": 0, "last_cycle_ts": 0.0, "suggested": 0,
                "discarded": 0, "last_status": "", "provider": ""}


# ── Issue B: SEC-ML repetition / noise detector ───────────────────────────────
# Detects extreme token-loop degeneration (e.g. "I I I…", "go to go to…").
# Triggered independently for each stream via _is_degenerate_chunk().
#
# Tuning constants:
#   _REP_MIN_TOKEN_LOOP  – minimum distinct-token repetitions before a 1-token
#                          or 2-token loop is considered degenerate (default 6).
#   _REP_MIN_PHRASE_LOOP – same for 3-token phrases (default 4).
#   _REP_DROP_WINDOW_SEC – after a degenerate chunk is dropped, further chunks
#                          from the same tag are throttled for this many seconds.
#
_REP_MIN_TOKEN_LOOP  : int   = 6    # "I I I I I I" → drop
_REP_MIN_PHRASE_LOOP : int   = 4    # "go to go to go to go to" → drop
_REP_DROP_WINDOW_SEC : float = 3.0  # throttle window after a drop (per stream tag)
_rep_drop_until      : dict  = {}   # tag → timestamp; chunks silenced until then

_blocked_context_hashes = {}
_BLOCKED_DEDUP_SECS = 30.0
_MAX_VERSE_NUMBER = 200

# ── Discord send dedup (Bug 4: dual-STT duplicate posts) ─────────────────────
# Both AAI and SEC streams share the same VerseController and dedup window, but
# send_to_discord() is called inside send_verse() which IS protected by _send_lock.
# However the lock only serialises sends — if the two streams race and each passes
# the dedup checks before the other's history entry is written, both fire.
# Guard with a dedicated set + timestamp so the second send within 5 s is dropped.
_discord_sent: dict = {}       # ref → last sent timestamp
_DISCORD_DEDUP_SECS = 5.0      # window within which duplicate Discord posts are suppressed

# ── ATEM Chroma Key Overlay ──────────────────────────────────────────────────
ATEM_ENABLED      = False
ATEM_IP           = ""              # blank = auto-discover via mDNS/ARP
ATEM_KEY_DURATION = 5.0   # seconds the upstream keyer stays ON
_RANGE_INDICATOR_RE = re.compile(
    r'\b(?:through|thru|until)\b|മുതൽ|വരെ',
    re.IGNORECASE,
)

# BUG 2 (Auto-Stop Crash): Global shutdown flag — set before any resource teardown.
# All background threads (QUEUE, ONWARDS, VTC, LLM) check this at the top of every
# loop/task and exit immediately if set, preventing crashes on shared resource access.
_shutdown_flag = threading.Event()
_active_bg_threads: list = []  # Registry of all spawned background threading.Thread objects

# ── GLOBALS & SERMON BUFFER ──────────────────────────────────────────────────
stop_event             = None
_force_stopped         = False   # set by force_stop(); cleared in configure()
engine_loop            = None
_controller            = None
_stream_tasks          = {'primary': None, 'secondary': None}
_stream_generations    = {'primary': 0, 'secondary': 0}
_input_levels          = {'primary': None, 'secondary': None}
_input_levels_lock     = threading.Lock()
_stream_lifecycle_states = {'primary': 'configured', 'secondary': 'disabled'}
_stream_lifecycle_lock = threading.RLock()
_last_audio_frame_monotonic = {'primary': None, 'secondary': None}
full_sermon_transcript = ""
verses_cited           = []


# ── STOP & PANIC ─────────────────────────────────────────────────────────────
def request_stop():
    global stop_event, engine_loop
    _clear_split_range_pending('Listening session stopped')
    if engine_loop and stop_event:
        engine_loop.call_soon_threadsafe(stop_event.set)


def is_live_points_enabled() -> bool:
    """Bug 8: Returns True if the AI live outline feature is currently enabled."""
    return LIVE_POINTS_ENABLED


def trigger_panic():
    global _controller
    _cancel_smart_amen_timer()  # Bug 4: cancel any armed Smart Amen clear
    if _controller:
        _controller.close_presentation()


# ── SMART AMEN ───────────────────────────────────────────────────────────────
def _cancel_smart_amen_timer():
    """Cancel any pending Smart Amen clear (called by panic key or detect_verse_hybrid)."""
    global _smart_amen_timer
    if _smart_amen_timer:
        _smart_amen_timer.cancel()
        _smart_amen_timer = None


def check_smart_amen(text, controller):
    """Bug 4 fix: require end-of-text position, no following words, and 2.5s debounce."""
    global _smart_amen_timer
    if not SMART_AMEN_ENABLED:
        return False
    text_lower = text.lower().strip()
    text_len   = len(text_lower)

    for kw in SMART_AMEN_KEYWORDS:
        pos = text_lower.find(kw)
        if pos == -1:
            continue

        # Measure the phrase end, so a standalone "Let us pray" is eligible too.
        if text_len > 0 and pos + len(kw) < text_len * 0.60:
            logger.debug(f"🙏 Smart Amen suppressed: '{kw}' too early in text (pos {pos}/{text_len})")
            continue

        # (b) No-following-words guard: allow only punctuation/whitespace after keyword
        after_kw       = text_lower[pos + len(kw):].strip()
        after_stripped = re.sub(r'^[\.,!?;:\s]+', '', after_kw)
        trailing_words = [w for w in after_stripped.split() if len(w) > 2]
        if len(trailing_words) > 4:
            logger.debug(
                f"🙏 Smart Amen suppressed: '{kw}' followed by more speech: '{after_kw[:40]}'"
            )
            continue

        # (c) Debounce: schedule the clear 2.5s in the future so panic key can cancel it
        _cancel_smart_amen_timer()
        logger.info(f"🙏 Smart Amen armed (2.5s debounce) by phrase: '{kw}'")

        epoch = _delivery_epoch
        def _do_clear(ctrl=controller, keyword=kw):
            global _smart_amen_timer
            if _smart_amen_timer is not timer:
                return
            _smart_amen_timer = None
            if epoch != _delivery_epoch or _shutdown_flag.is_set() or not SMART_AMEN_ENABLED:
                return
            logger.info(f"🙏 Smart Amen triggered: closing presentation (keyword: '{keyword}')")
            ctrl.close_presentation()

        timer = threading.Timer(2.5, _do_clear)
        _smart_amen_timer = timer
        _smart_amen_timer.daemon = True
        _smart_amen_timer.start()
        return True

    return False


# ── LIVE POINTS LOOP  (Cerebras → Groq fallback) ─────────────────────────────
async def live_points_loop(interval=90):
    global full_sermon_transcript, LLM_ENABLED, groq_client, cerebras_client
    global LIVE_POINTS_PROMPT, LIVE_POINTS_CALLBACK, LIVE_POINTS_GET_CURRENT_CB
    global LIVE_POINTS_ENABLED, _live_outline_last_dispatch, _groq_outline_call_times

    last_processed_length = 0
    session_stop = stop_event
    publish = LIVE_POINTS_CALLBACK
    current_notes = LIVE_POINTS_GET_CURRENT_CB
    status_callback = LIVE_POINTS_STATUS_CALLBACK
    def report_status(status):
        if status_callback:
            try: status_callback(status)
            except Exception: logger.debug('Outline status callback failed', exc_info=True)

    while not session_stop.is_set():
        await asyncio.sleep(interval)
        if session_stop.is_set(): return

        # Bug 8: respect the Live Points enabled toggle — do nothing when it is off
        if not LIVE_POINTS_ENABLED:
            continue

        if (not LLM_ENABLED
                or not _role_has_llm("outline", cerebras_client, groq_client)
                or not publish):
            continue

        # Bug 2: minimum 20s between consecutive outline dispatches
        now_disp = time.time()
        if now_disp - _live_outline_last_dispatch < _LIVE_OUTLINE_COOLDOWN:
            continue

        current_transcript = full_sermon_transcript.strip()
        if len(current_transcript) < 150 or len(current_transcript) <= last_processed_length + 50:
            continue

        last_processed_length       = len(current_transcript)
        _live_outline_last_dispatch = time.time()

        current_display = current_notes().strip() if current_notes else ""
        if current_display:
            prompt = (
                f"{LIVE_POINTS_PROMPT}\n\n"
                f"Current Outline (may include manual edits — preserve and build on this):\n{current_display}\n\n"
                f"Full Transcript:\n{current_transcript}"
            )
        else:
            prompt = f"{LIVE_POINTS_PROMPT}\n\nTranscript:\n{current_transcript}"

        try:
            # Capture routing for this dispatch. Stop may leave a synchronous
            # provider call finishing, but it must not use a later session's
            # clients or start another fallback tier after cancellation.
            local_outline = _local_client_for('outline') if _local_llm_active_for('outline') else None
            outline_cerebras, outline_groq = cerebras_client, groq_client
            free_outline = _cloud_router_for('outline')
            freepi_outline = FREEPI_OUTLINE_CLIENT if FREEPI_OUTLINE_PROVIDER == 'freepi' and not free_outline else None
            failure_policy = LOCAL_LLM_ON_FAILURE
            report_status('generating')
            def fetch_points():
                # Local LLM tier — ONLY when the "Live Outline" role is set to
                # Local LLM. Runs inside run_in_executor (below), so a slow local
                # model delays only this 90s background loop.
                if session_stop.is_set(): return None
                if free_outline:
                    return free_outline.complete(
                        'outline', messages=[{'role': 'user', 'content': prompt}],
                        cancellation_check=session_stop.is_set,
                    ).choices[0].message.content.strip()
                if freepi_outline:
                    return freepi_outline.chat.completions.create(
                        model=freepi_outline.model,
                        messages=[{'role': 'user', 'content': prompt}], max_tokens=1500,
                        timeout=45).choices[0].message.content.strip()
                if local_outline:
                    _oc = local_outline
                    try:
                        response = _oc.chat.completions.create(
                            model=_oc.model,
                            messages=[{"role": "user", "content": prompt}],
                        )
                        return response.choices[0].message.content.strip()
                    except Exception as e:
                        _log_local_llm_failure("outline", e)
                        if failure_policy != "fallback" or session_stop.is_set():
                            logger.warning("⏭️ Live outline skipped this cycle (local LLM unreachable).")
                            return None
                        logger.warning("🔁 Local LLM outline failed — falling back to cloud...")

                # Cerebras live outline generation
                if session_stop.is_set(): return None
                if outline_cerebras:
                    try:
                        response = outline_cerebras.chat.completions.create(
                            model="gpt-oss-120b",
                            messages=[{"role": "user", "content": prompt}],
                        )
                        return response.choices[0].message.content.strip()
                    except Exception as e:
                        logger.warning(f"Live points generation via Cerebras failed: {e}. Falling back to Groq...")

                # Fallback to Groq — log explicitly for production tracking
                if session_stop.is_set(): return None
                if outline_groq:
                    _now_rpm = time.time()
                    _groq_outline_call_times[:] = [t for t in _groq_outline_call_times if _now_rpm - t < 60]
                    if len(_groq_outline_call_times) >= _GROQ_OUTLINE_RPM_LIMIT:
                        logger.warning("⚠️ Groq outline suppressed — RPM ceiling approached")
                        return None
                    _groq_outline_call_times.append(_now_rpm)
                    try:
                        import datetime as _dt_fb
                        logger.warning(
                            f"🔄 Groq FALLBACK — live outline — {_dt_fb.datetime.now().strftime('%H:%M:%S')}"
                        )
                        response = outline_groq.chat.completions.create(
                            model=GROQ_VERSE_MODEL,
                            messages=[{"role": "user", "content": prompt}],
                            max_tokens=1500,
                        )
                        return response.choices[0].message.content.strip()
                    except Exception as e:
                        logger.error(f"Live points generation via Groq fallback failed: {e}")

                return None

            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(None, fetch_points)
            if session_stop.is_set(): return
            if result:
                publish(result)
            else:
                report_status('failed')
        except Exception as e:
            logger.error(f"Live points loop execution error: {e}")
            report_status('failed')


# ── SERMON SUMMARY  (Mistral → Cerebras → Groq) ──────────────────────────────
def generate_sermon_summary(snapshot=None, *, notify=True, strict=False):
    global full_sermon_transcript, full_sermon_transcript_secondary, verses_cited, LLM_ENABLED
    global groq_client, cerebras_client, mistral_client

    primary, secondary, cited = (full_sermon_transcript,
                                 full_sermon_transcript_secondary, tuple(verses_cited))

    if snapshot is not None:
        primary, secondary, cited = snapshot['transcript'], snapshot['transcript_secondary'], tuple(snapshot['verses_cited'])
    def unavailable(message):
        if strict: raise ValueError('Sermon summary unavailable or failed')
        return message

    summary_router = _cloud_router_for('summary')
    use_freepi_summary = bool(not summary_router and FREEPI_SUMMARY_PROVIDER == 'freepi')
    if not LLM_ENABLED or not _role_has_llm("summary", mistral_client, cerebras_client, groq_client):
        if summary_router:
            return unavailable('⚠️ Summary unavailable: ' + summary_router.snapshot().get('summary', {}).get('message', 'Check AI provider settings.'))
        return unavailable("⚠️ LLM disabled — add a Mistral, Cerebras, or Groq API key to generate summaries.")

    if len((primary + secondary).strip()) < 100:
        return unavailable("⚠️ Transcript is too short to generate a meaningful summary.")

    import datetime
    today_str = datetime.datetime.now().strftime("%B %d, %Y  ·  %I:%M %p")

    verse_list = "\n".join([f"- {v}" for v in cited]) if cited else "None detected"

    languages = snapshot.get("stream_languages", {}) if snapshot is not None else {}
    # ── Dual-transcript prompt ──────────────────────────────────────────────
    has_secondary = bool(secondary.strip())
    if has_secondary:
        transcript_section = (
            f"PRIMARY TRANSCRIPT ({languages.get('primary') or (DEEPGRAM_LANGUAGE.upper() if not USE_SARVAM else 'Malayalam/translated')}):\n"
            f"{primary}\n\n"
            f"SECONDARY TRANSCRIPT ({languages.get('secondary') or (SECONDARY_LANGUAGE.upper() if SECONDARY_LANGUAGE else 'secondary')}):\n"
            f"{secondary}\n\n"
            "Both transcripts are from the SAME sermon captured by two parallel STT engines. "
            "Synthesize the most accurate notes by using the best of both transcripts — "
            "prefer whichever transcript has clearer verse references or speech for each section."
        )
    else:
        transcript_section = f"Transcript:\n{primary}"

    prompt = (
        "You are a precise sermon note-taker. Your ONLY job is to document what was ACTUALLY SAID "
        "in the transcript below. You must NOT invent, infer, assume, or add anything that was not "
        "explicitly spoken by the preacher. If a section was not covered in the transcript, write "
        "'Not covered' — do not fill it in.\n\n"
        "STRICT RULES:\n"
        "1. Every point, quote, illustration, and application MUST come directly from the transcript.\n"
        "2. DO NOT generate questions, reflection prompts, or action steps unless the preacher explicitly stated them.\n"
        "3. DO NOT paraphrase beyond what is necessary for clarity — stay as close to the speaker's words as possible.\n"
        "4. If the transcript contains Malayalam, Hindi, or other languages, translate those portions to English.\n"
        "5. The verses listed below were detected by the system — use EXACTLY these references in the Verses Cited "
        "section. Do not add or remove any.\n\n"
        "Detected Verses (use these exactly):\n"
        f"{verse_list}\n\n"
        "Output the notes in this exact format:\n\n"
        "---\n"
        f"## 📅 {today_str}\n"
        "**Title:** [Title if stated, otherwise: Not mentioned]\n"
        "**Speaker:** [Name if stated, otherwise: Not mentioned]\n\n"
        "### 📖 Scripture\n"
        "**Main Passage:** [Primary passage if stated]\n\n"
        "### 💡 Main Message\n"
        "• [One sentence — the core point the preacher made, in their own words]\n\n"
        "### 📝 Points Covered\n"
        "[Bullet points — ONLY what the preacher explicitly stated. Each bullet is one clear idea from the sermon.]\n"
        "• \n"
        "• \n\n"
        "### 📖 Verses Cited\n"
        "[Copy the detected verses exactly as listed above]\n"
        "• \n\n"
        "### 🗣️ Notable Quotes & Illustrations\n"
        "[Direct quotes or stories the preacher used — only if they appear in the transcript]\n"
        "• \n"
        "---\n\n"
        f"{transcript_section}\n"
    )

    summary_probe_session = ''
    if use_freepi_summary and not _freepi_session_id and _freepi_gate is not None:
        summary_probe_session = uuid.uuid4().hex
        _freepi_gate.begin_session(summary_probe_session)
    try:
        def fetch_summary():
            if summary_router:
                # Same complete bilingual input + references + route returns the
                # cached summary even if the display timestamp has changed.
                return summary_router.complete('summary',
                    messages=[{'role': 'user', 'content': prompt}],
                    cache_key=[primary, secondary,
                               list(cited)]).choices[0].message.content.strip()
            if use_freepi_summary:
                # A post-Stop summary is a new provider session and must run
                # its own synthetic probe before sending the transcript.
                client = (_freepi_role_client('summary', summary_probe_session)
                          if summary_probe_session else FREEPI_SUMMARY_CLIENT)
                if client is None: return None
                return client.chat.completions.create(
                    model=client.model, messages=[{'role': 'user', 'content': prompt}],
                    max_tokens=6000, timeout=90).choices[0].message.content.strip()
            # 0. Local LLM — ONLY when the "Sermon Summary" role is set to Local
            #    LLM. Summaries are long; the configured timeout applies.
            if _local_llm_active_for("summary"):
                _sc = _local_client_for("summary")
                try:
                    logger.info(f"⏳ Generating Summary via Local LLM {_sc.model}...")
                    r = _sc.chat.completions.create(
                        model=_sc.model,
                        messages=[{"role": "user", "content": prompt}],
                    )
                    return r.choices[0].message.content.strip()
                except Exception as e:
                    _log_local_llm_failure("summary", e)
                    if LOCAL_LLM_ON_FAILURE != "fallback":
                        logger.warning("⏭️ Summary skipped (local LLM unreachable, fallback disabled).")
                        return None
                    logger.warning("🔁 Local LLM summary failed — falling back to cloud...")

            # 1. Try Mistral
            if mistral_client:
                try:
                    logger.info("⏳ Generating Summary via Mistral mistral-large-latest...")
                    r = mistral_client.chat.completions.create(
                        model="mistral-large-latest",
                        messages=[{"role": "user", "content": prompt}],
                    )
                    return r.choices[0].message.content.strip()
                except Exception as e:
                    logger.warning(f"Mistral summary failed: {e}")

            # 2. Try Cerebras
            if cerebras_client:
                try:
                    logger.info("⏳ Generating Summary via Cerebras gpt-oss-120b...")
                    r = cerebras_client.chat.completions.create(
                        model="gpt-oss-120b",
                        messages=[{"role": "user", "content": prompt}],
                    )
                    return r.choices[0].message.content.strip()
                except Exception as e:
                    logger.warning(f"Cerebras summary failed: {e}")

            # 3. Try Groq
            if groq_client:
                try:
                    logger.info(f"⏳ Generating Summary via Groq {GROQ_VERSE_MODEL}...")
                    r = groq_client.chat.completions.create(
                        model=GROQ_VERSE_MODEL,
                        messages=[{"role": "user", "content": prompt}],
                        max_tokens=6000,
                    )
                    return r.choices[0].message.content.strip()
                except Exception as e:
                    logger.error(f"Groq summary failed: {e}")
            
            return None

        try:
            summary = fetch_summary()
        finally:
            if summary_probe_session:
                _freepi_gate.end_session(summary_probe_session)
        if not summary:
            return unavailable("⚠️ Summary failed: All LLM clients failed or none available.")

        verse_str = "\n".join([f"- {v}" for v in cited])
        if verse_str:
            summary += "\n\n### Verses Cited:\n" + verse_str

        logger.info("✅ Sermon Summary generated!")
        if notify: send_sermon_notes_to_discord(summary)
        return summary
    except CloudError as e:
        return unavailable(f'⚠️ Summary stopped: {e}')
    except Exception as e:
        logger.error(f"❌ Failed to generate summary: {e}")
        return unavailable(f"Error generating summary: {e}")


def reset_desktop_memory():
    """Called only after owned engine work stops and a recoverable save succeeds."""
    _clear_dual_explicit_pending("Session memory was reset before stream arbitration resolved")
    set_delivery_mode(worship=WORSHIP_MODE, hold=DELIVERY_HOLD)
    clear_sermon_buffer()
    _session_verse_high_water.clear()
    _gate_pending.clear()
    _exit_scripture_read_mode(reason='memory-clear')
    values = dict(full_sermon_transcript_secondary='', current_book=None, current_chapter=None, current_verse=None,
        _sermon_anchor_book=None, _sermon_anchor_chapter=None, _sermon_anchor_verse=None,
        _xref_anchor_book=None, _xref_anchor_chapter=None, _xref_anchor_verse=None, _xref_anchor_time=0.,
        _explicit_chapter_anchor_book=None, _explicit_chapter_anchor_chapter=None,
        _explicit_chapter_anchor_time=0.,
        _last_presented_book_chapter=None, _last_presented_time=0., _last_presented_verse_num=0,
        _last_presented_verse_book_chap='', _manual_context_set_time=0., _quarantine_transcript_offset=0,
        _advance_transcript_offset=0, _llm_last_key=None, _llm_last_time=0., _llm_last_dispatch_len=0,
        _last_explicit_ref_time=0., _last_book_context_book=None, _last_book_context_hash=None,
        _last_book_context_time=0., _range_latch_active=False, _range_latch_ref=None,
        _queue_last_check_time=0., _queue_last_excerpt='', _vtc_last_check_time=0., _vtc_last_excerpt='',
        _onwards_last_check_time=0., _onwards_last_excerpt='', _last_transcript_time=0.)
    globals().update(values)
    controller = _controller
    if controller is not None:
        controller.history.clear()
        controller.last_sent = controller.pending_verse = None
        controller.last_time = 0
    session_log_stream.seek(0); session_log_stream.truncate(0)


def clear_sermon_buffer():
    global full_sermon_transcript, verses_cited
    full_sermon_transcript = ""
    verses_cited           = []
    _verse_history.clear()
    logger.info("🗑️ Sermon memory has been manually cleared.")


# ── ATEM KEYER TRIGGER ────────────────────────────────────────────────────────
# ── ATEM IP CACHE ─────────────────────────────────────────────────────────────
_atem_resolved_ip: str | None = None   # cached after first successful discovery

# ── ATEM CIRCUIT BREAKER ──────────────────────────────────────────────────────
_atem_fail_until: float = 0.0   # epoch time — skip keyer until this passes
_ATEM_BACKOFF_SECS = 60.0       # wait 60s after a connection failure before retrying

# Blackmagic Design MAC OUI prefixes (for ARP fallback)
_BMD_OUI = (
    "00:26:b0", "7c:2e:0d", "b4:fb:e4", "00:14:03",
    "28:c8:7a", "d4:20:b0", "b4:a9:fc", "00:17:f2",
    "ac:de:48",  # additional Blackmagic OUIs seen in the wild
)
_ATEM_CONTROL_PORT = 9910  # ATEM switchers listen on this TCP port


def _discover_atem_ip() -> str | None:
    """Try to find the ATEM's current IP automatically.
    1. mDNS/Bonjour — ATEM advertises _blackmagic._tcp on the LAN
    2. ARP scan      — look for Blackmagic Design MAC OUI on local subnet
    Returns the IP string or None if not found."""
    global _atem_resolved_ip

    # ── Strategy 1: mDNS (zeroconf) ──────────────────────────────────────────
    try:
        from zeroconf import Zeroconf, ServiceBrowser  # type: ignore
        import time as _t
        found_ip: list = []

        class _Listener:
            def add_service(self, zc, type_, name):
                info = zc.get_service_info(type_, name)
                if info and info.addresses:
                    import socket as _sock
                    ip = _sock.inet_ntoa(info.addresses[0])
                    found_ip.append(ip)
            def remove_service(self, *_): pass
            def update_service(self, *_): pass

        zc = Zeroconf()
        ServiceBrowser(zc, "_blackmagic._tcp.local.", _Listener())
        _t.sleep(2)   # give it 2s to respond
        zc.close()

        if found_ip:
            logger.info(f"🎬 ATEM discovered via mDNS: {found_ip[0]}")
            return found_ip[0]
    except ImportError:
        logger.debug("zeroconf not installed — skipping mDNS ATEM discovery")
    except Exception as e:
        logger.debug(f"mDNS ATEM discovery error: {e}")

    # ── Strategy 2: ARP table scan ────────────────────────────────────────────
    try:
        import subprocess as _sp, socket as _sock, re as _re
        result = _sp.run(["arp", "-a"], capture_output=True, text=True, timeout=5)
        for line in result.stdout.splitlines():
            mac_m = _re.search(r"([\da-f]{2}[:\-]){5}[\da-f]{2}", line, _re.IGNORECASE)
            ip_m  = _re.search(r"(\d{1,3}(?:\.\d{1,3}){3})", line)
            if mac_m and ip_m:
                mac = mac_m.group(0).lower().replace("-", ":")
                if any(mac.startswith(oui) for oui in _BMD_OUI):
                    ip = ip_m.group(1)
                    logger.info(f"🎬 ATEM discovered via ARP: {ip} (MAC {mac})")
                    return ip
    except Exception as e:
        logger.debug(f"ARP ATEM discovery error: {e}")

    # ── Strategy 3: Port 9910 subnet scan ───────────────────────────────────
    # ATEM switchers always listen on TCP 9910. Scan every host on the local
    # subnet(s) with a short timeout. Skips loopback and link-local ranges.
    try:
        import socket as _sock, ipaddress as _ipa, concurrent.futures as _cf
        import time as _t

        # Collect local subnet prefixes from all non-loopback interfaces
        local_prefixes: list = []
        try:
            import netifaces as _ni  # type: ignore
            for iface in _ni.interfaces():
                addrs = _ni.ifaddresses(iface).get(_ni.AF_INET, [])
                for a in addrs:
                    ip_s  = a.get("addr", "")
                    mask  = a.get("netmask", "")
                    if ip_s and mask and not ip_s.startswith("127.") and not ip_s.startswith("169."):
                        try:
                            net = _ipa.IPv4Network(f"{ip_s}/{mask}", strict=False)
                            if net.num_addresses <= 512:   # only scan /23 or smaller
                                local_prefixes.append(str(net))
                        except Exception:
                            pass
        except ImportError:
            pass

        # Fallback: derive subnet from default gateway route
        if not local_prefixes:
            try:
                s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                my_ip = s.getsockname()[0]
                s.close()
                parts = my_ip.rsplit(".", 1)
                local_prefixes.append(f"{parts[0]}.0/24")
            except Exception:
                pass

        def _probe(host: str) -> str | None:
            try:
                s = _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM)
                s.settimeout(0.25)
                result = s.connect_ex((host, _ATEM_CONTROL_PORT))
                s.close()
                if result == 0:
                    return host
            except Exception:
                pass
            return None

        for prefix in local_prefixes:
            hosts = [str(h) for h in _ipa.IPv4Network(prefix, strict=False).hosts()]
            logger.info(f"🎬 ATEM port scan: checking {len(hosts)} hosts on {prefix}...")
            with _cf.ThreadPoolExecutor(max_workers=80) as ex:
                results = list(ex.map(_probe, hosts))
            hits = [r for r in results if r]
            if hits:
                ip = hits[0]
                logger.info(f"🎬 ATEM discovered via port scan: {ip}")
                return ip

    except Exception as e:
        logger.debug(f"Port-scan ATEM discovery error: {e}")

    return None


def _resolve_atem_ip() -> str | None:
    """Return the ATEM IP to use.
    - If ATEM_IP is set to a real IP → use it directly.
    - If ATEM_IP is blank, 'auto', or '0.0.0.0' → auto-discover.
    Caches the result so discovery only runs once per session."""
    global _atem_resolved_ip

    # Already resolved this session
    if _atem_resolved_ip:
        return _atem_resolved_ip

    manual = ATEM_IP.strip().lower()
    if manual and manual not in ("", "auto", "0.0.0.0"):
        _atem_resolved_ip = ATEM_IP.strip()
        return _atem_resolved_ip

    # Auto-discover
    logger.info("🎬 ATEM IP set to Auto — scanning network...")
    ip = _discover_atem_ip()
    if ip:
        _atem_resolved_ip = ip
    else:
        logger.warning("⚠️ ATEM auto-discovery failed — keyer will be skipped")
    return _atem_resolved_ip


def _trigger_atem_keyer():
    """Fire upstream keyer 1 ON for ATEM_KEY_DURATION seconds, then OFF.
    Resolves the ATEM IP automatically if not hardcoded.
    Runs entirely in a daemon thread — never blocks verse delivery."""
    if not ATEM_ENABLED:
        return

    def _run():
        global _atem_fail_until
        import time as _t

        # Circuit breaker — skip if we failed recently
        if _t.time() < _atem_fail_until:
            logger.debug(f"🎬 ATEM: skipped (circuit open, retrying in {int(_atem_fail_until - _t.time())}s)")
            return

        ip = _resolve_atem_ip()
        if not ip:
            logger.warning("⚠️ ATEM: no IP available — keyer skipped")
            return
        try:
            import PyATEMMax  # type: ignore
            sw = PyATEMMax.ATEMMax()
            sw.connect(ip)
            _t.sleep(2)          # wait for data exchange
            sw.setKeyerOnAirEnabled(0, 0, True)
            logger.info(f"🎬 ATEM: keyer ON  ({ip})")
            _t.sleep(ATEM_KEY_DURATION)
            sw.setKeyerOnAirEnabled(0, 0, False)
            logger.info(f"🎬 ATEM: keyer OFF (was on for {ATEM_KEY_DURATION}s)")
            _t.sleep(0.5)
            sw.disconnect()
            _atem_fail_until = 0.0  # reset on success
        except ImportError:
            logger.warning("⚠️ PyATEMMax not installed — pip install PyATEMMax")
        except Exception as e:
            _atem_fail_until = _t.time() + _ATEM_BACKOFF_SECS
            logger.warning(f"⚠️ ATEM error: {e} — pausing keyer for {int(_ATEM_BACKOFF_SECS)}s")

    threading.Thread(target=_run, daemon=True).start()


# ── CONFIGURE ────────────────────────────────────────────────────────────────
def configure(
    language="en", mic_index=1, rate=16000, chunk=4096,
    remote_url="http://localhost:50010/control.html",
    dedup_window=60, cooldown=3.0, llm_enabled=True,
    bible_translation="kjv", deepgram_api_key="",
    groq_api_key="", gemini_api_key="", cerebras_api_key="",
    mistral_api_key="", sarvam_api_key="", sarvam_api_key_backup="",
    gladia_api_key="", gladia_region="eu1", azure_speech_key="", azure_speech_region="", ai4bharat_model_path="", gcp_credentials_path="", local_whisper_endpoint="",
    discord_webhook_url="", discord_log_webhook_url="", discord_notes_webhook_url="",
    discord_log_include_transcripts=False,
    confidence=0.75, manual_confirm=True,
    confirm_callback=None, verify=True, verse_interrupt=False,
    spoken_numeral_mode=False, worship_mode=False,
    panic_key="esc", smart_amen=True, auto_clear_verse=True, auto_clear_verse_seconds=60,
    live_points_prompt="", live_points_callback=None, live_points_get_current_cb=None,
    live_points_enabled=False, silence_timeout=60,
    atem_enabled=False, atem_ip="192.168.1.240", atem_key_duration=5.0,
    gui_app=None,
    bridge_ready_callback=None,
    dual_stt_enabled=False, secondary_language=None, secondary_stt_engine="deepgram",
    assemblyai_api_key="", stt_engine="deepgram", stt_model="nova-3", secondary_stt_model="nova-3",
    aai_turn_cutoff=5,
    gcp_interim_flush=4,
    malayalam_transliteration=False,
    watcher_suggestion_callback=None,
    watcher_require_approval=False,
    watcher_enabled=False,
    watcher_provider="groq",
    watcher_batch_interval=5.0,
    watcher_auto_confidence=0.85,
    watcher_passive_confidence=0.60,
    watcher_window_lines=10,
    watcher_window_seconds=40,
    watcher_cooldown=60,
    onwards_mode="auto", onwards_provider="inherit", onwards_model="", onwards_endpoint="",
    onwards_transcript_preference="english_preferred", onwards_interval=3.0,
    onwards_timeout=60, onwards_max_advances=40, onwards_requests_per_minute=10,
    onwards_max_requests=180, onwards_instructions="", onwards_deepseek_api_key="",
    onwards_freepi_api_key="", onwards_custom_api_key="",
    onwards_freepi_terms_reviewed=False, onwards_freepi_external_consent=False,
    onwards_freepi_use_basis="unset", onwards_freepi_authorization_ref="",
    outline_provider='inherit', summary_provider='inherit',
    freepi_watcher_data_ack=False, freepi_outline_data_ack=False, freepi_summary_data_ack=False,
    # ── Local LLM (Ollama) — all optional, all default to today's behaviour ──
    local_llm_enabled=False,
    local_llm_endpoint="",          # blank → derived from host/port below
    local_llm_host="127.0.0.1",     # legacy; only used when endpoint is blank
    local_llm_port=11434,           # legacy; only used when endpoint is blank
    local_llm_auth_token="",        # optional; remote endpoints only
    local_llm_extra_headers="",     # optional; JSON object, remote endpoints only
    local_llm_model="",
    local_llm_timeout=45.0,
    local_llm_on_failure="fallback",
    local_llm_role_verse="cloud",
    local_llm_role_outline="cloud",
    local_llm_role_summary="cloud",
    local_llm_model_verse="",
    local_llm_model_outline="",
    local_llm_model_summary="",
    local_llm_keep_alive_verse="",   # blank → LOCAL_LLM_KEEP_ALIVE_DEFAULTS["verse"]   ("30m")
    local_llm_keep_alive_outline="", # blank → LOCAL_LLM_KEEP_ALIVE_DEFAULTS["outline"] ("15m")
    local_llm_keep_alive_summary="", # blank → LOCAL_LLM_KEEP_ALIVE_DEFAULTS["summary"] ("10m")
    confirm_request_callback=None,
    bot_bridge_enabled=True,
    live_points_status_callback=None,
    free_cloud_enabled=False,
    free_cloud_config=None,
    cloudflare_api_token='',
    cloudflare_account_id='',
    openrouter_api_key='',
    begin_observer_session=True,
):
    global DEEPGRAM_API_KEY, GROQ_API_KEY, GEMINI_API_KEY, CEREBRAS_API_KEY, MISTRAL_API_KEY, SARVAM_API_KEY
    global SARVAM_API_KEY_BACKUP, _sarvam_using_backup
    global GLADIA_API_KEY, GLADIA_REGION, AZURE_SPEECH_KEY, AZURE_SPEECH_REGION, AI4BHARAT_MODEL_PATH, GCP_CREDENTIALS_PATH, LOCAL_WHISPER_ENDPOINT
    global DISCORD_WEBHOOK_URL, DISCORD_LOG_WEBHOOK_URL, DISCORD_NOTES_WEBHOOK_URL
    global DISCORD_LOG_INCLUDE_TRANSCRIPTS
    global USE_SARVAM, DEEPGRAM_LANGUAGE, DEEPGRAM_MODEL, SARVAM_LANGUAGE, PRIMARY_LANGUAGE
    global PRIMARY_PARSER, MIC_INDEX, RATE, CHUNK, REMOTE_URL
    global show_malayalam_raw, MALAYALAM_TRANSLITERATION
    global DEDUP_WINDOW, COOLDOWN, LLM_ENABLED, BIBLE_TRANSLATION, USE_XPATH
    global groq_client, cerebras_client, mistral_client
    global _free_cloud_router, _ai_auto_router
    global _freepi_gate, _freepi_session_id, _freepi_config
    global FREEPI_WATCHER_CLIENT, FREEPI_OUTLINE_CLIENT, FREEPI_SUMMARY_CLIENT
    global WATCHER_PROVIDER, FREEPI_OUTLINE_PROVIDER, FREEPI_SUMMARY_PROVIDER
    global local_llm_client, local_llm_clients, LOCAL_LLM_ENABLED, LOCAL_LLM_ENDPOINT
    global LOCAL_LLM_HOST, LOCAL_LLM_PORT
    global LOCAL_LLM_MODEL, LOCAL_LLM_TIMEOUT, LOCAL_LLM_ON_FAILURE, LOCAL_LLM_ROLES
    global LOCAL_LLM_MODELS, LOCAL_LLM_KEEP_ALIVE
    global CONFIDENCE_THRESHOLD, REQUIRE_MANUAL_CONFIRM, CONFIRM_CALLBACK, CONFIRM_REQUEST_CALLBACK, REQUIRE_VERIFY, PANIC_KEY, SMART_AMEN_ENABLED
    global full_sermon_transcript, verses_cited
    global LIVE_POINTS_PROMPT, LIVE_POINTS_CALLBACK, LIVE_POINTS_GET_CURRENT_CB
    global LIVE_POINTS_ENABLED, SILENCE_TIMEOUT, LIVE_POINTS_STATUS_CALLBACK
    global normalize_numbers_only
    global VERSE_INTERRUPT_ENABLED, SPOKEN_NUMERAL_MODE, WORSHIP_MODE, WORSHIP_SUPPRESSED_COUNT, _verse_history
    global ATEM_ENABLED, ATEM_IP, ATEM_KEY_DURATION
    global current_book, current_chapter, current_verse, _gui_app
    global BRIDGE_READY_CALLBACK, BOT_BRIDGE_ENABLED
    global _sermon_anchor_book, _sermon_anchor_chapter, _sermon_anchor_verse
    global _xref_anchor_book, _xref_anchor_chapter, _xref_anchor_verse, _xref_anchor_time
    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time
    global DUAL_STT_ENABLED, SECONDARY_LANGUAGE, SECONDARY_PARSER
    global SECONDARY_DEEPGRAM_LANGUAGE, SECONDARY_DEEPGRAM_MODEL, SECONDARY_USE_SARVAM
    global _force_stopped, _stream_tasks, _stream_generations, _input_levels
    global _stream_lifecycle_states, _last_audio_frame_monotonic
    global ONWARDS_MODE, ONWARDS_PROVIDER, ONWARDS_MODEL, ONWARDS_ENDPOINT
    global ONWARDS_TRANSCRIPT_PREFERENCE, ONWARDS_INTERVAL, ONWARDS_TIMEOUT
    global ONWARDS_MAX_ADVANCES, ONWARDS_REQUESTS_PER_MINUTE, ONWARDS_MAX_REQUESTS
    global ONWARDS_INSTRUCTIONS, ONWARDS_DEEPSEEK_API_KEY, ONWARDS_FREEPI_API_KEY
    global ONWARDS_CUSTOM_API_KEY, ONWARDS_FREEPI_TERMS_REVIEWED
    global ONWARDS_FREEPI_EXTERNAL_CONSENT, ONWARDS_FREEPI_USE_BASIS
    global ONWARDS_FREEPI_AUTHORIZATION_REF
    global ONWARDS_FREEPI_PROBE_OK, _ONWARDS_PROBE_FINGERPRINT
    global _onwards_pending_streams, _onwards_stream_offsets, _onwards_total_requests
    global _onwards_request_times, _onwards_accepted_count
    global _onwards_fallback_timers
    _clear_split_range_pending('A new detector session was configured')
    _force_stopped = False
    _stream_tasks = {'primary': None, 'secondary': None}
    _stream_generations = {'primary': 0, 'secondary': 0}
    _input_levels = {'primary': None, 'secondary': None}
    _stream_lifecycle_states = {'primary': 'configured', 'secondary': 'disabled'}
    _last_audio_frame_monotonic = {'primary': None, 'secondary': None}
    ONWARDS_MODE = onwards_mode if onwards_mode in ('auto', 'explicit', 'off', 'suggest') else 'auto'
    ONWARDS_PROVIDER = onwards_provider if onwards_provider in ('inherit', 'auto', 'groq', 'cerebras', 'mistral', 'local', 'deepseek', 'freepi', 'custom') else 'inherit'
    ONWARDS_MODEL = str(onwards_model or '')[:160]
    ONWARDS_ENDPOINT = str(onwards_endpoint or '')[:512]
    ONWARDS_TRANSCRIPT_PREFERENCE = onwards_transcript_preference if onwards_transcript_preference in ('english_preferred', 'primary_only', 'either') else 'english_preferred'
    ONWARDS_INTERVAL = max(1.0, min(60.0, float(onwards_interval or 3.0)))
    ONWARDS_TIMEOUT = max(10, min(90, int(onwards_timeout or 60)))
    ONWARDS_MAX_ADVANCES = max(1, min(200, int(onwards_max_advances or 40)))
    ONWARDS_REQUESTS_PER_MINUTE = max(1, min(60, int(onwards_requests_per_minute or 10)))
    ONWARDS_MAX_REQUESTS = max(1, min(1000, int(onwards_max_requests or 180)))
    ONWARDS_INSTRUCTIONS = str(onwards_instructions or '')[:2000]
    ONWARDS_DEEPSEEK_API_KEY = str(onwards_deepseek_api_key or '')
    ONWARDS_FREEPI_API_KEY = str(onwards_freepi_api_key or '')
    ONWARDS_CUSTOM_API_KEY = str(onwards_custom_api_key or '')
    ONWARDS_FREEPI_TERMS_REVIEWED = onwards_freepi_terms_reviewed is True
    ONWARDS_FREEPI_EXTERNAL_CONSENT = onwards_freepi_external_consent is True
    ONWARDS_FREEPI_USE_BASIS = onwards_freepi_use_basis if onwards_freepi_use_basis in ('personal', 'written_authorization') else 'unset'
    ONWARDS_FREEPI_AUTHORIZATION_REF = re.sub(r'[\x00-\x1f\x7f]', '', str(onwards_freepi_authorization_ref or ''))[:240].strip()
    if ONWARDS_FREEPI_USE_BASIS == 'written_authorization' and not ONWARDS_FREEPI_AUTHORIZATION_REF:
        ONWARDS_FREEPI_USE_BASIS = 'unset'
    ONWARDS_FREEPI_PROBE_OK = bool(_ONWARDS_PROBE_FINGERPRINT and _ONWARDS_PROBE_FINGERPRINT == _onwards_probe_fingerprint('freepi', {
        'onwards_freepi_api_key': ONWARDS_FREEPI_API_KEY, 'onwards_model': ONWARDS_MODEL,
        'onwards_timeout': ONWARDS_TIMEOUT}))
    _ONWARDS_PROBE_FINGERPRINT = ''  # one synthetic probe authorizes at most this single session
    _stop_onwards()
    _onwards_pending_streams = []
    _onwards_fallback_timers = {}
    _onwards_stream_offsets = {'primary': 0, 'secondary': 0}
    _onwards_total_requests = _onwards_accepted_count = 0
    _onwards_request_times = []
    global SECONDARY_STT_ENGINE
    global full_sermon_transcript_secondary
    global ASSEMBLYAI_API_KEY, STT_ENGINE, AAI_LANGUAGE, AAI_TURN_CUTOFF_SEC, GCP_INTERIM_FLUSH_SEC
    WORSHIP_MODE = False
    WORSHIP_SUPPRESSED_COUNT = 0
    _exit_scripture_read_mode(reason="session-reset")
    if not _verse_history:          # only wipe on a true fresh launch
        _verse_history.clear()
    # Reset context so stale chapter from previous session never bleeds in
    current_book    = None
    current_chapter = None
    current_verse   = None
    _sermon_anchor_book    = None
    _sermon_anchor_chapter = None
    _sermon_anchor_verse   = None
    _explicit_chapter_anchor_book = None
    _explicit_chapter_anchor_chapter = None
    _explicit_chapter_anchor_time = 0.0
    _xref_anchor_book    = None
    _xref_anchor_chapter = None
    _xref_anchor_verse   = None
    _xref_anchor_time    = 0.0
    _gui_app               = gui_app
    BRIDGE_READY_CALLBACK  = bridge_ready_callback
    BOT_BRIDGE_ENABLED = bool(bot_bridge_enabled)
    logger.info("📌 Context reset for new session")
    _cancel_vtc()

    # Reset Discord live log and session log stream for fresh session
    _discord_live_log.reset()
    session_log_stream.truncate(0)
    session_log_stream.seek(0)

    # NOTE: Sermon buffer is intentionally NOT reset here so memory persists across stops/starts!
    global _llm_in_flight
    _llm_in_flight = False
    # BUG 2: Reset shutdown flag and thread registry so new session starts clean
    _shutdown_flag.clear()
    _active_bg_threads.clear()
    # Hard confirmation gate: clear any pending-verse hints from a previous session
    global _gate_pending
    _gate_pending.clear()
    # Quarantine: reset so a fresh session starts clean
    global _manual_context_set_time, _quarantine_transcript_offset
    _manual_context_set_time        = 0.0
    _quarantine_transcript_offset   = 0

    DEEPGRAM_API_KEY = deepgram_api_key
    GROQ_API_KEY     = groq_api_key
    GEMINI_API_KEY   = gemini_api_key
    CEREBRAS_API_KEY = cerebras_api_key
    MISTRAL_API_KEY  = mistral_api_key
    SARVAM_API_KEY   = sarvam_api_key
    # A quota failure must stop this route in the free profile. Another key does
    # not establish another allowance; retain the saved backup in legacy mode.
    SARVAM_API_KEY_BACKUP = '' if free_cloud_enabled else sarvam_api_key_backup
    # Fresh session: always try the primary Sarvam key first. The provider flips
    # this to True (via _mark_sarvam_backup_active) only after a quota error.
    _sarvam_using_backup = False
    GLADIA_API_KEY   = gladia_api_key
    GLADIA_REGION    = gladia_region if gladia_region in ("eu1", "us1") else "eu1"
    AZURE_SPEECH_KEY = azure_speech_key
    AZURE_SPEECH_REGION = azure_speech_region
    AI4BHARAT_MODEL_PATH = ai4bharat_model_path
    GCP_CREDENTIALS_PATH = gcp_credentials_path
    LOCAL_WHISPER_ENDPOINT = local_whisper_endpoint
    ASSEMBLYAI_API_KEY = assemblyai_api_key
    _free_cloud_router = None
    _ai_auto_router = None
    _auto_config = dict(free_cloud_config or {})
    if free_cloud_enabled:
        # Free mode is explicitly selected. Missing configuration fails closed;
        # it never falls back into the legacy key-presence provider cascade.
        _free_cloud_router = FreeCloudRouter(free_cloud_config,
            {'groq': GROQ_API_KEY, 'gemini': GEMINI_API_KEY,
             'cloudflare': cloudflare_api_token, 'cloudflare_account_id': cloudflare_account_id},
            UsageLedger(os.path.join(os.path.dirname(_log_file_path()), 'free-cloud-usage.sqlite3')))
        logger.info('Free-only cloud profile enabled; local routes and legacy cloud fallbacks are bypassed.')
    else:
        _auto_config['free_profile'] = False
        if local_llm_enabled and local_llm_on_failure == 'skip':
            _auto_config['local_only_roles'] = [role for role, mode in {
                'verse':local_llm_role_verse,
                'outline':local_llm_role_outline, 'summary':local_llm_role_summary,
                'onwards':local_llm_role_verse}.items() if mode == 'local']
            if watcher_provider == 'local' and 'watcher' not in _auto_config['local_only_roles']:
                _auto_config['local_only_roles'].append('watcher')
        _ai_auto_router = FreeCloudRouter(_auto_config,
            {'groq': GROQ_API_KEY, 'gemini': GEMINI_API_KEY,
             'cloudflare': cloudflare_api_token, 'cloudflare_account_id': cloudflare_account_id,
             'openrouter_api_key': openrouter_api_key},
            UsageLedger(os.path.join(os.path.dirname(_log_file_path()), 'free-cloud-usage.sqlite3')),
            local_complete=_auto_local_completion)
        logger.info('AI Auto is enabled only for explicitly selected roles; other roles keep saved routes.')
    WATCHER_PROVIDER = str(watcher_provider or 'groq').lower().strip()
    FREEPI_OUTLINE_PROVIDER = outline_provider if outline_provider in ('inherit', 'freepi') else 'inherit'
    FREEPI_SUMMARY_PROVIDER = summary_provider if summary_provider in ('inherit', 'freepi') else 'inherit'
    FREEPI_WATCHER_CLIENT = FREEPI_OUTLINE_CLIENT = FREEPI_SUMMARY_CLIENT = None
    _freepi_gate = None
    _freepi_session_id = ''
    _freepi_config = {
        'terms_reviewed': onwards_freepi_terms_reviewed is True,
        'external_consent': onwards_freepi_external_consent is True,
        'use_basis': onwards_freepi_use_basis,
        'authorization_ref': str(onwards_freepi_authorization_ref or '').strip(),
        'api_key': str(onwards_freepi_api_key or ''),
        'model': str(onwards_model or '') or 'deepseek-v4.1-flash',
        'freepi_watcher_data_ack': freepi_watcher_data_ack is True,
        'freepi_outline_data_ack': freepi_outline_data_ack is True,
        'freepi_summary_data_ack': freepi_summary_data_ack is True,
    }
    if not _free_cloud_router and (WATCHER_PROVIDER == 'freepi' or FREEPI_OUTLINE_PROVIDER == 'freepi' or FREEPI_SUMMARY_PROVIDER == 'freepi'):
        from freepi_client import FreepiSessionGate
        _freepi_gate = FreepiSessionGate()
        _freepi_session_id = uuid.uuid4().hex
        _freepi_gate.begin_session(_freepi_session_id)
        if WATCHER_PROVIDER == 'freepi': FREEPI_WATCHER_CLIENT = _freepi_role_client('watcher')
        if FREEPI_OUTLINE_PROVIDER == 'freepi': FREEPI_OUTLINE_CLIENT = _freepi_role_client('outline')
        if FREEPI_SUMMARY_PROVIDER == 'freepi': FREEPI_SUMMARY_CLIENT = _freepi_role_client('summary')
    # Normalize "assemblyai_pro" / "assemblyai_multilingual" → "assemblyai" so
    # main() STT_ENGINE == "assemblyai" branches always match.  The model variant
    # is conveyed via AAI_LANGUAGE: "multi" → universal-streaming-multilingual,
    # else → u3-rt-pro (set below in the language routing block).
    _raw_engine = stt_engine.lower().strip() if stt_engine else "deepgram"
    STT_ENGINE  = "assemblyai" if _raw_engine.startswith("assemblyai") else _raw_engine
    _primary_aai_multilingual = (_raw_engine == "assemblyai_multilingual")
    AAI_TURN_CUTOFF_SEC = max(3, min(11, int(aai_turn_cutoff or 5)))
    # Clamp to a sane range; 0 disables interim flush (wait for natural finals).
    GCP_INTERIM_FLUSH_SEC = max(0, min(30, int(gcp_interim_flush or 0)))
    MALAYALAM_TRANSLITERATION = malayalam_transliteration

    # ── Groq: verse extraction only ──
    groq_client = _GroqClient(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
    if groq_client:
        logger.info(f"🔍 Verse LLM          : Groq  {GROQ_VERSE_MODEL}")
    else:
        logger.warning("⚠️  No Groq key — LLM verse extraction disabled")

    # ── Cerebras: live outline + summary fallback ──
    cerebras_client = _CerebrasClient(api_key=CEREBRAS_API_KEY) if CEREBRAS_API_KEY and not _free_cloud_router else None
    if cerebras_client:
        logger.info("📋 Live Outline LLM   : Cerebras  gpt-oss-120b")
        # Bug 1: startup validation ping — runs in background to catch model errors early
        def _validate_cerebras():
            try:
                import requests as _req, certifi as _cert
                resp = _req.post(
                    "https://api.cerebras.ai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {CEREBRAS_API_KEY}", "Content-Type": "application/json"},
                    json={"model": "gpt-oss-120b", "messages": [{"role": "user", "content": "ping"}], "max_completion_tokens": 1},
                    timeout=15, verify=_cert.where(),
                )
                if resp.status_code == 200:
                    logger.info("✅ Cerebras startup ping OK — gpt-oss-120b responsive")
                elif resp.status_code == 401:
                    logger.error("❌ Cerebras startup ping FAILED: invalid or missing API key (401)")
                elif resp.status_code == 404:
                    logger.error(f"❌ Cerebras startup ping FAILED 404 — response: {resp.text[:200]}")
                else:
                    logger.warning(f"⚠️ Cerebras startup ping returned status {resp.status_code}: {resp.text[:200]}")
            except Exception as e:
                logger.error(f"❌ Cerebras startup validation error: {e}")
        threading.Thread(target=_validate_cerebras, daemon=True).start()

    # ── Mistral: sermon summary primary ──
    mistral_client = _MistralClient(api_key=MISTRAL_API_KEY) if MISTRAL_API_KEY and not _free_cloud_router else None
    if mistral_client:
        logger.info("✍️  Sermon Summary LLM : Mistral  mistral-large-latest")
    elif cerebras_client:
        logger.info("✍️  Sermon Summary LLM : Cerebras  gpt-oss-120b  (no Mistral key)")
    elif groq_client:
        logger.info(f"✍️  Legacy summary fallback: Groq {GROQ_VERSE_MODEL}; long inputs require free-profile Gemini routing")
    else:
        logger.warning("⚠️  No LLM keys at all — all LLM features disabled")

    # ── Local LLM (Ollama) — opt-in, per-role ────────────────────────────────
    # ZERO-OVERHEAD WHEN DISABLED: with the master toggle off we reset every
    # global to its inert default and never construct a client. Every routing
    # guard (_local_llm_active_for) short-circuits on LOCAL_LLM_ENABLED, so no
    # local-LLM code runs, no socket is opened and the cloud paths are byte-for-
    # byte what they were before this feature existed.
    LOCAL_LLM_ENABLED    = bool(local_llm_enabled) and not _free_cloud_router
    local_llm_client     = None
    local_llm_clients    = {}
    LOCAL_LLM_ROLES      = {}
    LOCAL_LLM_MODELS     = {}
    LOCAL_LLM_KEEP_ALIVE = {}
    LOCAL_LLM_ON_FAILURE = "skip" if str(local_llm_on_failure).lower().strip() == "skip" else "fallback"
    if LOCAL_LLM_ENABLED:
        # ONE endpoint for every role. A blank endpoint field means this settings
        # file predates it, so fall back to the legacy host/port pair.
        _raw_endpoint = str(local_llm_endpoint or "").strip()
        if not _raw_endpoint:
            _raw_endpoint = _legacy_host_port_endpoint(local_llm_host, local_llm_port)
        LOCAL_LLM_ENDPOINT = normalize_ollama_endpoint(_raw_endpoint)
        _endpoint_kind     = local_llm_endpoint_kind(LOCAL_LLM_ENDPOINT)
        # Legacy mirrors, kept accurate for anything still reading them.
        LOCAL_LLM_HOST = (local_llm_host or "127.0.0.1").strip() or "127.0.0.1"
        try:
            LOCAL_LLM_PORT = int(local_llm_port or 11434)
        except (TypeError, ValueError):
            LOCAL_LLM_PORT = 11434

        LOCAL_LLM_MODEL = (local_llm_model or "").strip()
        try:
            # Clamp: below ~3s even a small local model can't answer; above 600s
            # a stuck call would sit in a background thread for 10 minutes.
            LOCAL_LLM_TIMEOUT = max(3.0, min(600.0, float(local_llm_timeout or 45.0)))
        except (TypeError, ValueError):
            LOCAL_LLM_TIMEOUT = 45.0

        # Optional auth — blank for a loopback endpoint, required for a remote
        # one behind an access proxy. Values are never logged; only names are.
        _headers, _hdr_err = build_local_llm_headers(
            local_llm_auth_token, local_llm_extra_headers)
        if _hdr_err:
            logger.warning(
                f"⚠️  Local LLM extra request headers ignored — {_hdr_err}"
            )

        _roles = {
            "verse":   str(local_llm_role_verse   or "cloud").lower().strip(),
            "outline": str(local_llm_role_outline or "cloud").lower().strip(),
            "summary": str(local_llm_role_summary or "cloud").lower().strip(),
        }
        LOCAL_LLM_ROLES = {k: ("local" if v == "local" else "cloud") for k, v in _roles.items()}
        _local_roles = [k for k, v in LOCAL_LLM_ROLES.items() if v == "local"]
        _watcher_local = str(watcher_provider or "").lower().strip() == "local"

        # Effective model per role, in the order the Advanced Settings UI promises:
        #   1. that role's own saved model (already the custom-override-or-dropdown
        #      resolution done by settings.get_effective_local_model)
        #   2. the shared "Model Name" box
        #   3. the recommended default for that role
        # A role never inherits another role's model, and a saved custom name is
        # never overwritten by a recommended default.
        _role_models = {}
        for _rid, _rmodel in (("verse",   local_llm_model_verse),
                              ("outline", local_llm_model_outline),
                              ("summary", local_llm_model_summary)):
            _role_models[_rid] = (
                str(_rmodel or "").strip()
                or LOCAL_LLM_MODEL
                or LOCAL_LLM_RECOMMENDED_MODELS.get(_rid, "")
            )
        # The watcher is a short classification task on the live path, so it gets
        # the small/fast verse model unless a shared model was explicitly set.
        _role_models["watcher"] = LOCAL_LLM_MODEL or _role_models["verse"]
        LOCAL_LLM_MODELS = dict(_role_models)

        # keep_alive per role — how long Ollama keeps the model resident after a
        # reply so the NEXT call skips the cold-load cost. Settings values fall
        # back to LOCAL_LLM_KEEP_ALIVE_DEFAULTS when blank/missing (older
        # settings file). Watcher shares verse's — same fast/live-path bucket.
        _keep_alive_overrides = {
            "verse":   local_llm_keep_alive_verse,
            "outline": local_llm_keep_alive_outline,
            "summary": local_llm_keep_alive_summary,
        }
        _keep_alive_cfg = {
            _rid: local_llm_role_keep_alive(_rid, _keep_alive_overrides)
            for _rid in ("verse", "outline", "summary")
        }
        _keep_alive_cfg["watcher"] = _keep_alive_cfg["verse"]
        LOCAL_LLM_KEEP_ALIVE = dict(_keep_alive_cfg)

        _needed = set(_local_roles) | ({"watcher"} if _watcher_local else set())
        _usable = [r for r in _needed if _role_models.get(r)]

        if not _needed:
            # Toggle on but nothing routed to it: build nothing, touch nothing.
            LOCAL_LLM_ENABLED    = False
            LOCAL_LLM_ROLES      = {}
            LOCAL_LLM_MODELS     = {}
            LOCAL_LLM_KEEP_ALIVE = {}
            logger.info(
                "🖥️ Local LLM          : ON but no role routed to it — "
                "cloud providers used as normal."
            )
        elif not _usable:
            LOCAL_LLM_ENABLED    = False
            LOCAL_LLM_ROLES      = {}
            LOCAL_LLM_MODELS     = {}
            LOCAL_LLM_KEEP_ALIVE = {}
            logger.warning(
                "⚠️  Local LLM enabled but no model name resolved for any routed "
                "role — feature disabled for this session (all roles stay on their "
                "cloud providers)."
            )
        else:
            try:
                # One client per routed role: shared endpoint and headers, but the
                # role's own model and its own timeout budget (short for verse
                # detection, longest for the sermon summary).
                for _rid in sorted(_usable):
                    local_llm_clients[_rid] = _LocalLLMClient(
                        endpoint=LOCAL_LLM_ENDPOINT,
                        model=_role_models[_rid],
                        timeout=local_llm_role_timeout(LOCAL_LLM_TIMEOUT, _rid),
                        headers=_headers,
                        role=_rid,
                        keep_alive=_keep_alive_cfg.get(_rid, ""),
                    )
                # Legacy alias for anything still reading the old single-client
                # global. The dialect probe is cached per endpoint, not per
                # client, so several clients on one host cost nothing extra.
                local_llm_client = (local_llm_clients.get("verse")
                                    or next(iter(local_llm_clients.values())))
                # Any routed role we could not build a model for stays on cloud.
                for _rid in sorted(_needed - set(local_llm_clients)):
                    if _rid in LOCAL_LLM_ROLES:
                        LOCAL_LLM_ROLES[_rid] = "cloud"
                    logger.warning(
                        f"⚠️  Local LLM [{_rid}] has no model name — that role stays "
                        f"on its cloud provider."
                    )
                logger.info(
                    f"🖥️ Local LLM          : {LOCAL_LLM_ENDPOINT}  "
                    f"({_endpoint_kind} endpoint)  base-timeout={LOCAL_LLM_TIMEOUT:g}s  "
                    f"on-failure={LOCAL_LLM_ON_FAILURE}  "
                    f"auth-headers=[{describe_local_llm_headers(_headers)}]"
                )
                logger.info(
                    "🖥️ Local LLM roles    : "
                    + ", ".join(
                        f"{k}={v}"
                        + (f" ({local_llm_clients[k].model}, "
                           f"timeout={local_llm_clients[k].timeout:g}s, "
                           f"keep_alive={local_llm_clients[k].keep_alive})"
                           if k in local_llm_clients else "")
                        for k, v in LOCAL_LLM_ROLES.items()
                    )
                    + (f", watcher=local ({local_llm_clients['watcher'].model}, "
                       f"keep_alive={local_llm_clients['watcher'].keep_alive})"
                       if "watcher" in local_llm_clients else "")
                )
            except Exception as e:
                local_llm_client  = None
                local_llm_clients = {}
                LOCAL_LLM_ENABLED = False
                LOCAL_LLM_ROLES   = {}
                LOCAL_LLM_MODELS  = {}
                logger.error(
                    f"❌ Local LLM init failed — feature disabled, cloud providers "
                    f"used as normal: {e}"
                )
    else:
        logger.info("🖥️ Local LLM          : OFF")

    previous_transcript_sharing = DISCORD_LOG_INCLUDE_TRANSCRIPTS
    DISCORD_WEBHOOK_URL       = discord_webhook_url
    DISCORD_LOG_WEBHOOK_URL   = discord_log_webhook_url
    DISCORD_LOG_INCLUDE_TRANSCRIPTS = bool(discord_log_include_transcripts)
    DISCORD_NOTES_WEBHOOK_URL = discord_notes_webhook_url
    if previous_transcript_sharing and not DISCORD_LOG_INCLUDE_TRANSCRIPTS:
        _discord_live_log.revoke_transcript_sharing()

    USE_XPATH         = sys.platform == "darwin"
    MIC_INDEX         = mic_index
    RATE              = rate
    CHUNK             = chunk
    REMOTE_URL        = remote_url
    if not REMOTE_URL.startswith(("http://", "https://")):
        logger.warning(f"⚠️ Invalid VerseView URL '{REMOTE_URL}' — resetting to default.")
        REMOTE_URL = "http://localhost:50010/control.html"
    DEDUP_WINDOW      = dedup_window
    COOLDOWN          = cooldown
    LLM_ENABLED       = llm_enabled
    BIBLE_TRANSLATION = bible_translation

    CONFIDENCE_THRESHOLD   = confidence
    REQUIRE_MANUAL_CONFIRM = manual_confirm
    CONFIRM_CALLBACK       = confirm_callback
    CONFIRM_REQUEST_CALLBACK = confirm_request_callback
    REQUIRE_VERIFY         = verify
    PANIC_KEY              = panic_key
    SMART_AMEN_ENABLED     = smart_amen
    global AUTO_CLEAR_VERSE_ENABLED, AUTO_CLEAR_VERSE_SECONDS
    AUTO_CLEAR_VERSE_ENABLED = bool(auto_clear_verse)
    AUTO_CLEAR_VERSE_SECONDS = auto_clear_verse_seconds if type(auto_clear_verse_seconds) is int and 5 <= auto_clear_verse_seconds <= 3600 else 60
    VERSE_INTERRUPT_ENABLED  = verse_interrupt
    SPOKEN_NUMERAL_MODE      = spoken_numeral_mode
    WORSHIP_MODE             = worship_mode
    logger.info(f"🎸 Worship Mode       : {'ON' if WORSHIP_MODE else 'OFF'}")
    logger.info(f"📖 Scripture-Read Mode: {'ON' if SCRIPTURE_READ_MODE else 'STANDBY (auto-triggered by speech)'}")
    # ── Discord: citations ──
    set_spoken_numeral_mode(spoken_numeral_mode)
    logger.info(f"🔣 Spoken Numeral Mode: {'ON' if spoken_numeral_mode else 'OFF'}")
    LIVE_POINTS_PROMPT         = live_points_prompt
    LIVE_POINTS_CALLBACK       = live_points_callback
    LIVE_POINTS_GET_CURRENT_CB = live_points_get_current_cb
    LIVE_POINTS_STATUS_CALLBACK = live_points_status_callback
    LIVE_POINTS_ENABLED        = live_points_enabled
    SILENCE_TIMEOUT            = silence_timeout
    logger.info(f"📋 Live Points: {'ON' if LIVE_POINTS_ENABLED else 'OFF'}")

    ATEM_ENABLED      = atem_enabled
    ATEM_IP           = atem_ip
    ATEM_KEY_DURATION = atem_key_duration
    global _atem_resolved_ip
    _atem_resolved_ip = None  # clear cache so IP is re-resolved each session
    global _atem_fail_until
    _atem_fail_until = 0.0    # reset circuit breaker
    if ATEM_ENABLED:
        logger.info(f"🎬 ATEM Overlay        : ON  ({ATEM_IP or 'Auto'}, key on for {ATEM_KEY_DURATION}s)")

    if language == "en":
        USE_SARVAM             = False
        PRIMARY_LANGUAGE       = "en"
        DEEPGRAM_LANGUAGE      = "en"
        DEEPGRAM_MODEL         = "nova-3"
        PRIMARY_PARSER         = parse_eng
        normalize_numbers_only = norm_eng
        # Use "multi" model when the user chose the Multilingual dropdown option
        AAI_LANGUAGE           = "multi" if _primary_aai_multilingual else "en"
    elif language == "hi":
        USE_SARVAM             = False
        PRIMARY_LANGUAGE       = "hi"
        DEEPGRAM_LANGUAGE      = "hi"
        DEEPGRAM_MODEL         = "nova-3"
        PRIMARY_PARSER         = parse_hindi
        normalize_numbers_only = norm_hindi
        AAI_LANGUAGE           = "hi"
    elif language == "ml":
        USE_SARVAM             = (stt_engine == "sarvam")
        PRIMARY_LANGUAGE       = "ml"
        SARVAM_LANGUAGE        = "ml-IN"
        # Must use parse_ml here — parse_eng strips all non-ASCII chars and
        # therefore destroys every Malayalam character before matching. parse_ml
        # handles both Malayalam book names AND English code-switching (e.g.
        # "ജോൺ ചാപ്റ്റർ 12:27" or "John chapter 12 verse 5").
        PRIMARY_PARSER         = parse_ml
        normalize_numbers_only = norm_ml
        AAI_LANGUAGE           = "ml"
    else:
        USE_SARVAM             = False
        PRIMARY_LANGUAGE       = "multi"
        DEEPGRAM_LANGUAGE      = "multi"
        DEEPGRAM_MODEL         = "nova-3"
        PRIMARY_PARSER         = parse_eng
        normalize_numbers_only = norm_eng
        AAI_LANGUAGE           = "multi"

    if stt_engine == "deepgram" and stt_model in ("nova-3", "nova-2"):
        DEEPGRAM_MODEL = stt_model

    # ── Dual STT — secondary stream configuration ──
    DUAL_STT_ENABLED   = dual_stt_enabled
    SECONDARY_LANGUAGE = secondary_language
    SECONDARY_STT_ENGINE = secondary_stt_engine
    full_sermon_transcript_secondary = ""
    if dual_stt_enabled and secondary_language:
        # Set parser based on secondary language
        if secondary_language == "en":
            SECONDARY_DEEPGRAM_LANGUAGE = "en"
            SECONDARY_DEEPGRAM_MODEL    = "nova-3"
            SECONDARY_PARSER            = parse_eng
        elif secondary_language == "hi":
            SECONDARY_DEEPGRAM_LANGUAGE = "hi"
            SECONDARY_DEEPGRAM_MODEL    = "nova-3"
            SECONDARY_PARSER            = parse_hindi
        elif secondary_language == "ml":
            SECONDARY_DEEPGRAM_LANGUAGE = "en"   # unused when Sarvam/AAI handles ml
            SECONDARY_DEEPGRAM_MODEL    = "nova-3"
            SECONDARY_PARSER            = parse_ml
        else:
            SECONDARY_DEEPGRAM_LANGUAGE = "multi"
            SECONDARY_DEEPGRAM_MODEL    = "nova-3"
            SECONDARY_PARSER            = parse_eng
        if secondary_stt_engine == "deepgram" and secondary_stt_model in ("nova-3", "nova-2"):
            SECONDARY_DEEPGRAM_MODEL = secondary_stt_model

        # Route secondary stream: Sarvam only for ml+sarvam, AAI for any assemblyai* code, else Deepgram
        # Normalize "assemblyai_pro" / "assemblyai_multilingual" → "assemblyai" so
        # main()'s SECONDARY_STT_ENGINE == "assemblyai" check always matches.
        _raw_sec = secondary_stt_engine.lower().strip() if secondary_stt_engine else "deepgram"
        SECONDARY_STT_ENGINE = "assemblyai" if _raw_sec.startswith("assemblyai") else _raw_sec
        SECONDARY_USE_SARVAM = (secondary_language == "ml" and _raw_sec == "sarvam")

        logger.info(f"🌐 Dual STT          : ON  (secondary={secondary_language}, engine={secondary_stt_engine})")
    else:
        SECONDARY_USE_SARVAM = False
        SECONDARY_STT_ENGINE = "deepgram"
        SECONDARY_PARSER     = None

    # ── Contextual Verse Watcher — build fresh for this session ───────────────
    # Constructed AFTER the language + client + dual-STT blocks above so it picks
    # up the resolved PRIMARY_LANGUAGE / SECONDARY_LANGUAGE and the live LLM
    # clients. A brand-new instance per session means no stale buffers/dedup
    # state can bleed across starts. main() starts its run() task; the transcript
    # handlers feed() it.
    #
    # ZERO-OVERHEAD WHEN DISABLED (Part 3 item 4): if the toggle is OFF we DON'T
    # build the watcher at all — _verse_watcher stays None, so no buffer is
    # touched by feed()/note_fastpath_reference() (both guard on `is not None`),
    # no run() task is created in main(), and no LLM ever fires. The GUI panel
    # simply stays empty. The feature also stays inert if the module is missing.
    global _verse_watcher, WATCHER_SUGGESTION_CALLBACK, WATCHER_REQUIRE_APPROVAL
    WATCHER_SUGGESTION_CALLBACK = watcher_suggestion_callback
    WATCHER_REQUIRE_APPROVAL = bool(watcher_require_approval)
    _verse_watcher = None
    if ContextualVerseWatcher is not None and watcher_enabled:
        try:
            _pc, _pm, _fc, _fm = _watcher_clients_for_provider(watcher_provider)
            _wcfg = WatcherConfig(
                enabled=True,
                provider=(watcher_provider or "groq"),
                primary_model=_pm,
                fallback_model=_fm,
                llm_interval_sec=watcher_batch_interval,
                global_dispatch_gap_sec=(max(10, float((_cloud_router_for('watcher').config or {}).get('watcher_min_gap', 20)))
                                         if _cloud_router_for('watcher') else 0),
                ctx_max_lines=watcher_window_lines,
                ctx_max_age_sec=watcher_window_seconds,
                conf_high=watcher_auto_confidence,
                conf_medium=watcher_passive_confidence,
                dedup_cooldown_sec=watcher_cooldown,
            )
            _verse_watcher = ContextualVerseWatcher(
                primary_client=_pc,
                fallback_client=_fc,
                primary_language=PRIMARY_LANGUAGE,
                secondary_language=(SECONDARY_LANGUAGE if DUAL_STT_ENABLED else None),
                on_suggestion=_handle_watcher_suggestion,
                config=_wcfg,
            )
            _verse_watcher.delivery_epoch = lambda: _delivery_epoch
            logger.info(
                f"🔭 Contextual Verse Watcher : ON  "
                f"(provider={_wcfg.provider}, primary={PRIMARY_LANGUAGE}"
                f"{', secondary=' + str(SECONDARY_LANGUAGE) if DUAL_STT_ENABLED and SECONDARY_LANGUAGE else ''}, "
                f"interval={_wcfg.llm_interval_sec}s, window={_wcfg.ctx_max_lines}L/{int(_wcfg.ctx_max_age_sec)}s, "
                f"auto>={_wcfg.conf_high:.2f}, passive>={_wcfg.conf_medium:.2f}, cooldown={int(_wcfg.dedup_cooldown_sec)}s)"
            )
        except Exception as e:
            _verse_watcher = None
            logger.warning(f"⚠️ Contextual Verse Watcher init failed — feature disabled: {e}")
    else:
        logger.info("🔭 Contextual Verse Watcher : OFF (disabled in settings)")

    if begin_observer_session:
        _observer_begin({"streams": {
            "primary": {"language": PRIMARY_LANGUAGE, "provider": _stream_engine(False),
                        "model": DEEPGRAM_MODEL if STT_ENGINE == 'deepgram' else '', "enabled": True},
            "secondary": {"language": SECONDARY_LANGUAGE, "provider": _stream_engine(True),
                          "model": SECONDARY_DEEPGRAM_MODEL if SECONDARY_STT_ENGINE == 'deepgram' else '',
                          "enabled": bool(DUAL_STT_ENABLED and SECONDARY_LANGUAGE)}},
            "bible_translation": BIBLE_TRANSLATION})


# ── CONTEXT TRACKING ─────────────────────────────────────────────────────────
current_book    = None
current_chapter = None
current_verse   = None

# ── SERMON ANCHOR vs CROSS-REFERENCE ANCHOR ───────────────────────────────────
# _sermon_anchor_* is the stable main-passage context.  It is only updated when
# the speaker demonstrably *moves* the sermon to a new book+chapter (different
# book, or same book but chapter change while no xref is active).
#
# _xref_anchor_* is a short-lived overlay set when an explicit cross-reference
# lands in a *different* book than the sermon anchor.  Contextual phrases like
# "verse nine" prefer the sermon anchor while a xref is active so they resolve
# against the main passage, not the cross-reference.
#
# After _XREF_ANCHOR_TTL seconds without another explicit xref, the overlay
# expires and contextual resolution reverts to current_book/current_chapter as
# normal (which will have been restored to the sermon anchor by then).
_XREF_ANCHOR_TTL: float    = 120.0   # seconds a cross-ref anchor stays valid

_sermon_anchor_book:    str = None
_sermon_anchor_chapter: str = None
_sermon_anchor_verse:   str = None

_xref_anchor_book:    str   = None
_xref_anchor_chapter: str   = None
_xref_anchor_verse:   str   = None
_xref_anchor_time:    float = 0.0   # time.time() when xref anchor was last set

# A spoken, explicitly named book+chapter is a short-lived contextual target.
# Keep it distinct from the stable sermon anchor: this lets a new spoken chapter
# supersede an older cross-reference overlay without treating every xref verse as
# a sermon move.
_explicit_chapter_anchor_book: str = None
_explicit_chapter_anchor_chapter: str = None
_explicit_chapter_anchor_time: float = 0.0

_gui_app               = None   # injected by configure(); used by bot bridge for GUI refresh
BOT_BRIDGE_ENABLED = True
BRIDGE_READY_CALLBACK  = None   # called once the bot bridge starts successfully



def get_context() -> dict:
    return {"book": current_book or "", "chapter": current_chapter or "", "verse": current_verse or ""}


# ── SYSTEM-ACTION QUARANTINE HELPERS ─────────────────────────────────────────

def _open_system_quarantine(reason: str) -> None:
    """Open the quarantine window.

    Called by set_context(), restore_session_snapshot(), and
    add_to_verse_history() for system-sourced events.  While the
    quarantine is active, deliver_verse() blocks all inferred detections
    (CONTEXTUAL, SEQUENTIAL, LLM, RANGE, READ-INTENT, PARSER, SIMPLE)
    until fresh spoken evidence arrives.

    Does NOT affect FAST-PATH, TRANSLATION-PATH, QUEUE, NEXT VERSE, or
    ONWARDS — those carry their own evidence of explicit speech.
    """
    global _manual_context_set_time, _quarantine_transcript_offset
    _manual_context_set_time      = time.time()
    _quarantine_transcript_offset = len(full_sermon_transcript)
    logger.info(
        f"🔒 QUARANTINE OPENED ({reason}) — inferred detections suppressed "
        f"until {_MANUAL_CONTEXT_BYPASS_WINDOW:.0f}s elapses or "
        f"≥{_QUARANTINE_MIN_NEW_CHARS} chars of fresh spoken evidence arrive"
    )


def _in_system_quarantine(text: str) -> bool:
    """Return True when the quarantine is active AND the transcript has not
    yet accumulated enough fresh spoken content to clear it early.

    Early-clear rules (any one is sufficient):
      1. An explicit full reference (book + chapter + verse) appears in
         *text* — the speaker clearly said something unambiguous.
      2. The sermon transcript has grown by ≥ _QUARANTINE_MIN_NEW_CHARS
         characters since the quarantine opened, AND the new tail contains
         a verse-keyword signal ("verse N", "N:N" colon notation, etc.).

    If the quarantine window has simply expired (_MANUAL_CONTEXT_BYPASS_WINDOW
    seconds), we also return False (quarantine over).
    """
    if not CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS:
        return False          # feature disabled
    if _manual_context_set_time == 0.0:
        return False          # never opened

    age = time.time() - _manual_context_set_time
    if age >= _MANUAL_CONTEXT_BYPASS_WINDOW:
        return False          # expired naturally

    # Early-clear check 1: explicit full ref in current transcript chunk
    if _is_explicit_full_ref(text):
        logger.info(
            f"✅ QUARANTINE CLEARED EARLY — explicit full ref found in transcript "
            f"(age={age:.1f}s)"
        )
        return False

    # Early-clear check 2: enough new spoken text with a verse signal
    new_chars = len(full_sermon_transcript) - _quarantine_transcript_offset
    if new_chars >= _QUARANTINE_MIN_NEW_CHARS:
        # Look for a verse signal in the most-recent portion of the transcript
        tail = full_sermon_transcript[-max(new_chars, 120):]
        _VERSE_SIGNAL_RE = re.compile(
            r'(?:'
            r'\b[A-Za-z]\w*\s+\d{1,3}:\d{1,3}\b'           # colon notation
            r'|'
            r'\bverse[s]?\s+\d+'                             # "verse N"
            r'|'
            r'\b(?:chapter|chap|ch)\s+\d+\s+verse\s+\d+'    # spoken form
            r'|'
            r'[\u0D66-\u0D6F]+'                              # Malayalam digits
            r'|'
            r'[\u0966-\u096F]+'                              # Devanagari digits
            r')',
            re.IGNORECASE,
        )
        if _VERSE_SIGNAL_RE.search(tail):
            logger.info(
                f"✅ QUARANTINE CLEARED EARLY — {new_chars} new chars + verse "
                f"signal in transcript tail (age={age:.1f}s)"
            )
            return False

    # Still in quarantine
    logger.debug(
        f"🔒 QUARANTINE ACTIVE — age={age:.1f}s, "
        f"new_chars={len(full_sermon_transcript) - _quarantine_transcript_offset}"
    )
    return True


def set_context(book: str, chapter: str, verse: str):
    """Update current sermon context.

    Validation rules (Issue A fix)
    ──────────────────────────────
    • book and chapter are required; a call with either missing is rejected so
      state never contains a half-formed ref like "1 Chronicles 4None".
    • verse may be absent (chapter-only context is valid).  When absent we store
      None explicitly — never the string "None" or an empty string in a verse slot.
    • chapter must look like a plain integer string (e.g. "4", not "4:9").
    • If validation fails the existing state is left unchanged.
    """
    global current_book, current_chapter, current_verse
    global _manual_context_set_time, _last_presented_verse_num, _last_presented_verse_book_chap
    global _sermon_anchor_book, _sermon_anchor_chapter, _sermon_anchor_verse
    global _xref_anchor_book, _xref_anchor_chapter, _xref_anchor_verse, _xref_anchor_time
    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time

    # ── Normalise inputs ──────────────────────────────────────────────────────
    _book    = (book    or "").strip()
    _chapter = (chapter or "").strip()
    _verse   = (verse   or "").strip()

    # Treat the string literal "None" as absent (guards against Python str(None))
    if _verse.lower() == "none":
        _verse = ""

    # ── Validate required fields ──────────────────────────────────────────────
    if not _book:
        logger.warning("⛔ set_context rejected: book is empty — state unchanged")
        return
    if not _chapter:
        logger.warning(
            f"⛔ set_context rejected: chapter is empty for book '{_book}' — state unchanged"
        )
        return
    # chapter must be a bare integer string; a colon indicates the caller has
    # accidentally passed a "chapter:verse" blob into the chapter slot.
    if not _chapter.isdigit():
        logger.warning(
            f"⛔ set_context rejected: chapter '{_chapter}' for '{_book}' is not a "
            f"plain integer — state unchanged (possible 'chapter:verse' in wrong slot)"
        )
        return
    # If a verse was provided it must also be a bare integer string.
    if _verse and not _verse.isdigit():
        logger.warning(
            f"⛔ set_context rejected: verse '{_verse}' for '{_book} {_chapter}' is not "
            f"a plain integer — storing chapter-only context instead"
        )
        _verse = ""

    # ── Commit validated state ────────────────────────────────────────────────
    _clear_split_range_pending('Operator changed passage context')
    current_book    = _book
    current_chapter = _chapter
    current_verse   = _verse or None   # chapter-only → explicit None, never ""

    # Manual context set is always treated as a sermon anchor update —
    # it represents intentional operator action, never a cross-reference.
    _sermon_anchor_book    = current_book
    _sermon_anchor_chapter = current_chapter
    _sermon_anchor_verse   = current_verse
    # Clear any stale xref overlay
    _xref_anchor_book    = None
    _xref_anchor_chapter = None
    _xref_anchor_verse   = None
    _xref_anchor_time    = 0.0
    _explicit_chapter_anchor_book = None
    _explicit_chapter_anchor_chapter = None
    _explicit_chapter_anchor_time = 0.0

    # Reset the contextual floor so it is relative to the new manual position,
    # not whatever verse was last auto-presented.  If the caller sets Daniel 11:5,
    # contextual detections like "verse 3" should be evaluated against v5, not an
    # older presented verse from a different part of the sermon.
    if current_verse:
        _new_key = f"{current_book} {current_chapter}"
        try:
            _last_presented_verse_num       = int(current_verse)
            _last_presented_verse_book_chap = _new_key
        except (ValueError, TypeError):
            pass

    # Open a quarantine window: manual context is metadata only.
    # Inferred detections are suppressed until fresh spoken evidence arrives.
    _open_system_quarantine("set_context")

    # Build a display ref that is never malformed ("Book Ch" or "Book Ch:V")
    _display_ref = (
        f"{current_book} {current_chapter}:{current_verse}"
        if current_verse
        else f"{current_book} {current_chapter} (chapter-only)"
    )
    logger.info(
        f"📌 Context manually set: {_display_ref} "
        f"— inferred detections quarantined for up to "
        f"{_MANUAL_CONTEXT_BYPASS_WINDOW:.0f}s (metadata only; spoken evidence required)"
    )
    _session_decision("context", "UPDATED", "Validated operator context selection",
                      ref=f"{current_book} {current_chapter}:{current_verse}" if current_verse
                      else f"{current_book} {current_chapter}", source="DESKTOP-CONTEXT",
                      book=current_book, chapter=current_chapter, verse=current_verse or "")


# ── VERSE RANGE QUEUE ─────────────────────────────────────────────────────────
verse_queue      = []
verse_queue_lock = threading.Lock()
_queue_generation = 0
_queue_fetching = {}

RANGE_RE = re.compile(
    r'(?P<start>\d+)\s*(?:through|thru|to|and|ending\s+at|-|–)\s*(?P<end>\d+)',
    re.IGNORECASE | re.VERBOSE,
)

BOOK_KEYWORDS = (
    "genesis,exodus,leviticus,numbers,deuteronomy,"
    "joshua,judges,ruth,samuel,kings,chronicles,"
    "ezra,nehemiah,esther,job,psalm,psalms,"
    "proverbs,ecclesiastes,isaiah,jeremiah,"
    "lamentations,ezekiel,daniel,hosea,joel,"
    "amos,obadiah,jonah,micah,nahum,habakkuk,"
    "zephaniah,haggai,zechariah,malachi,"
    "matthew,mark,luke,john,acts,romans,"
    "corinthians,galatians,ephesians,philippians,"
    "colossians,thessalonians,timothy,titus,"
    "philemon,hebrews,james,peter,jude,revelation"
).split(",")

# Reuse the parser's reviewed aliases, but require a complete Malayalam book
# token matching this candidate. Arbitrary Malayalam speech/numbers are not anchors.
_ML_BOOK_ANCHORS = tuple(
    (book, re.compile(r"(?<![\w\u0d00-\u0d7f])" +
                      r"\s+".join(re.escape(part) for part in normalize_chillu(alias).split()) +
                      r"(?![\w\u0d00-\u0d7f])"))
    for alias, book in BOOKS_ML.items()
    if any("\u0d00" <= char <= "\u0d7f" for char in alias)
)


def _has_malayalam_book_anchor(text, book, *, require_number=False):
    normalized = normalize_chillu(norm_ml(text) if require_number else text)
    for name, pattern in _ML_BOOK_ANCHORS:
        if name != book:
            continue
        for match in pattern.finditer(normalized):
            if not require_number or re.match(r"\s+\d", normalized[match.end():]):
                return True
    return False


def _has_malayalam_full_reference_evidence(text, book):
    """Require a matching Malayalam book alias plus chapter and verse cues."""
    if not _has_malayalam_book_anchor(text, book):
        return False
    normalized = normalize_chillu(norm_ml(text))
    has_chapter = bool(re.search(r'(?:അദ്ധ്യായ|അധ്യായ|ചാപ്റ്റ)', normalized))
    has_verse = bool(re.search(r'(?:വാക്യ|വചന|വേഴ്സ്)', normalized))
    has_number = bool(re.search(r'(?<!\d)\d{1,3}(?!\d)', normalized))
    return has_chapter and has_verse and has_number


NUMBER_WORDS = (
    "one,two,three,four,five,six,seven,eight,"
    "nine,ten,eleven,twelve,thirteen,fourteen,fifteen,"
    "sixteen,seventeen,eighteen,nineteen,twenty,thirty,"
    "forty,fifty,sixty,seventy,eighty,ninety,hundred"
).split(",")


# ── BIBLE FETCH ───────────────────────────────────────────────────────────────
def fetch_verse_text(ref: str) -> str | None:
    text = multi_fetch(ref, BIBLE_TRANSLATION)
    if text:
        return text
    logger.warning(f"All APIs failed for {ref}")
    logger.debug(f"Failed to fetch verse text for {ref}. Trying to understand why the fourth call fails.")
    return None


# ── VERSE INTERRUPT (wait for speaker to say verse, then display; 60s timeout; cancel on new ref) ─
def set_delivery_mode(*, worship, hold=False):
    """Invalidate queued/timed work on either mode transition; never replay it."""
    global WORSHIP_MODE, DELIVERY_HOLD, _delivery_epoch, onwards_active
    old_worship, old_hold = WORSHIP_MODE, DELIVERY_HOLD
    _clear_split_range_pending('Worship or delivery hold changed')
    _delivery_epoch += 1
    WORSHIP_MODE, DELIVERY_HOLD = bool(worship), bool(hold)
    _cancel_vtc()
    with verse_queue_lock:
        cancelled_range_items = len(verse_queue) + len(_queue_fetching)
        _clear_verse_queue('Operator delivery mode changed')
    _stop_onwards()
    if _verse_watcher is not None: _verse_watcher.reset()
    _cancel_smart_amen_timer()
    if old_worship != WORSHIP_MODE or old_hold != DELIVERY_HOLD:
        _session_decision(
            'operator_mode', 'CHANGED',
            'Worship or delivery hold changed; pending delivery work was cancelled',
            source='OPERATOR', stream='operator',
            evidence={'worship': WORSHIP_MODE, 'hold': DELIVERY_HOLD,
                      'range_queue_items_cancelled': cancelled_range_items,
                      'timed_release_cancel_requested': True},
        )


def deliver_verse(ref: str, controller, bypass_cooldown=False, confidence=1.0, source="UNKNOWN", stream=None, candidate_id=None, expected_epoch=None, explicit_reference=False, scripture_read_manual_override=False):
    """Validate and route a candidate through scripture/quarantine and interrupt gates.

    Explicit, queue, LLM and watcher sources bypass quarantine as before.
    Controller confidence, hear-twice verification, worship and cooldown gates
    remain active. Returns True only when a browser command is accepted.
    """
    global _gate_pending

    # ── SOURCE-STREAM ATTRIBUTION ─────────────────────────────────────────────
    # Which STT stream did this detection come from? Resolve from the caller's
    # explicit `stream` (used by threaded paths like the LLM task, which run
    # outside the stream's context) or fall back to the STT_STREAM_ROLE contextvar
    # (correct for every synchronous fast-path detection). Threaded through to
    # send_verse so a presented verse can name its source transcription when two
    # STT streams are running.
    if stream is None:
        stream = _safe_stream_role()
    ref = _normalize_delivery_reference(ref)
    candidate_id = _delivery_candidate(ref, source, stream, candidate_id)
    if 'MANUAL' in str(source).upper():
        _clear_split_range_pending('An operator manually sent a reference')
    _confidence_evidence = (
        round(float(confidence), 4)
        if isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
        else None
    )
    _delivery_event(
        candidate_id, ref, source, stream, "delivery_attempt", "CHECKING",
        "Candidate entered the guarded delivery path",
        confidence=_confidence_evidence,
        confidence_semantics="internal_detection_score_not_probability",
        explicit_reference=bool(explicit_reference),
        manual_scripture_read_override=bool(scripture_read_manual_override),
    )
    if ref is None or _reject_verse_out_of_range(ref):
        _delivery_event(candidate_id, ref, source, stream, "validation", "INVALID",
                        "Malformed or out-of-range reference")
        return False
    if controller is None:
        _delivery_event(candidate_id, ref, source, stream, "controller", "DELIVERY_FAILED",
                        "Controller unavailable")
        return False

    if expected_epoch is not None and expected_epoch != _delivery_epoch:
        _delivery_event(candidate_id, ref, source, stream, "operator", "CANCELLED", "Delivery mode changed while work was pending")
        return False

    # ── CONTEXTUAL WATCHER: record the fast-path reference for conflict gating ──
    # deliver_verse is the single choke point every detection source funnels
    # through (FAST-PATH, PARSER, CONTEXTUAL, SEQUENTIAL, RANGE, LLM, …), so this
    # is the right place to tell the watcher what the fast path is currently
    # detecting. The watcher uses it ONLY to downgrade a conflicting auto-suggest
    # to passive; it never drives the fast path. Skip source="WATCHER" so the
    # watcher's own auto-presentation doesn't feed back as a conflict.
    if _verse_watcher is not None and ref and source != "WATCHER":
        try:
            _verse_watcher.note_fastpath_reference(ref, is_secondary=(stream == "secondary"))
        except Exception:
            pass

    # ── SCRIPTURE-READ MODE GATE ──────────────────────────────────────────────
    # While SCRIPTURE-READ is active, only verses within the locked passage
    # are allowed.  Verses in a different book or chapter, or too far outside
    # the expected sequential position, are silently dropped so that sermon
    # numbers, timestamps, and paraphrase fragments never reach the display.
    # Explicitly-parsed FAST-PATH refs in the same passage always pass through.
    if (SCRIPTURE_READ_MODE and not scripture_read_manual_override
            and not _scripture_read_verse_allowed(ref, explicit_reference=explicit_reference)):
        logger.info(f"📖 SR-GATE BLOCKED: {ref} [{source}] — outside locked passage "
                    f"({_sr_locked_book} {_sr_locked_chapter}, expected v{_sr_expected_verse})")
        _gate_pending.pop(ref, None)
        _delivery_event(candidate_id, ref, source, stream, "scripture_read", "SUPPRESSED",
                        "Outside locked passage", guard="SCRIPTURE_READ_MODE")
        return False
    if SCRIPTURE_READ_MODE and scripture_read_manual_override:
        _delivery_event(candidate_id, ref, source, stream, "scripture_read", "OVERRIDDEN",
                        "Operator initiated manual Send", guard="SCRIPTURE_READ_MODE")

    bypass_sources = {"FAST-PATH", "TRANSLATION-PATH", "QUEUE", "NEXT VERSE", "LLM", "WATCHER"}
    if source not in bypass_sources and not bypass_cooldown and _in_system_quarantine(ref):
        _delivery_event(candidate_id, ref, source, stream, "quarantine", "SUPPRESSED",
                        "Waiting for fresh spoken evidence after system action",
                        guard="CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS")
        return False
    if WORSHIP_MODE or DELIVERY_HOLD:
        return controller.send_verse(ref, bypass_cooldown=bypass_cooldown, confidence=confidence,
                                     source=source, stream=stream, candidate_id=candidate_id, expected_epoch=expected_epoch)
    if VERSE_INTERRUPT_ENABLED:
        return _start_vtc(ref, controller, source=source, stream=stream, candidate_id=candidate_id)
    accepted = controller.send_verse(ref, bypass_cooldown=bypass_cooldown, confidence=confidence,
                                     source=source, stream=stream, candidate_id=candidate_id, expected_epoch=expected_epoch)
    if accepted and (explicit_reference or scripture_read_manual_override) and SCRIPTURE_READ_MODE:
        parts = ref.split()
        ref_book = " ".join(parts[:-1]) if ":" in parts[-1] else " ".join(parts[:-1])
        ref_chapter = parts[-1].split(":", 1)[0]
        if (ref_book.lower() != _sr_locked_book.lower()
                or ref_chapter != _sr_locked_chapter):
            _exit_scripture_read_mode(reason="accepted explicit passage transition")
    return accepted


def get_verse_history() -> list:
    return list(_verse_history)


def force_stop() -> None:
    """Immediate, no-cleanup stop of the STT engine loop.
    Sets stop_event just like request_stop(), but also sets a flag that
    the GUI can check to know the engine was force-killed (so it can skip
    summarisation and post-processing).  Does NOT call os._exit — the GUI
    decides whether to exit the process.
    """
    global stop_event, engine_loop, _force_stopped
    _clear_split_range_pending('Listening session force-stopped')
    _force_stopped = True
    if engine_loop and stop_event:
        engine_loop.call_soon_threadsafe(stop_event.set)


def was_force_stopped() -> bool:
    return _force_stopped


def get_session_snapshot() -> dict:
    """Return a dict capturing the current live sermon state for session restore.

    New keys added for the pause/resume feature:
      stt_log       — full in-memory session log stream text (same content that
                      gets uploaded to Discord on normal stop).  Restored into
                      session_log_stream on resume so the final upload includes
                      everything from before and after the pause.
      discord_msg_id — the latest live Discord page ID. On resume the page is
                      retained and logging continues on a fresh page.
    """
    return {
        "transcript":       full_sermon_transcript or "",
        "transcript_secondary": full_sermon_transcript_secondary or "",
        "verses_cited":     list(verses_cited),
        "verse_history":    list(_verse_history),
        "current_book":     current_book,
        "current_chapter":  current_chapter,
        "current_verse":    current_verse,
        "sermon_anchor": {
            "book":    _sermon_anchor_book,
            "chapter": _sermon_anchor_chapter,
            "verse":   _sermon_anchor_verse,
        },
        "explicit_chapter_anchor": {
            "book": _explicit_chapter_anchor_book,
            "chapter": _explicit_chapter_anchor_chapter,
            "timestamp": _explicit_chapter_anchor_time,
        },
        # ── Pause/resume additions ────────────────────────────────────────────
        "stt_log":         session_log_stream.getvalue(),
        "discord_msg_id":  _discord_live_log._msg_id,
    }


def restore_session_snapshot(data: dict) -> None:
    """Restore engine state from a saved session snapshot dict.

    In addition to transcript / verse state this also restores:
      • session_log_stream  — so the Discord log upload after the resumed
                              session includes everything from before the pause.
      • _discord_live_log — the caller resumes on a new page while retaining the
                            previous live message.
    """
    global full_sermon_transcript, full_sermon_transcript_secondary, verses_cited, _verse_history
    global current_book, current_chapter, current_verse
    global _sermon_anchor_book, _sermon_anchor_chapter, _sermon_anchor_verse
    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time

    _clear_split_range_pending('Session context was restored')

    full_sermon_transcript = data.get("transcript", "")
    full_sermon_transcript_secondary = data.get("transcript_secondary", "")
    verses_cited           = list(data.get("verses_cited", []))
    _verse_history         = list(data.get("verse_history", []))

    anchor = data.get("sermon_anchor", {})
    _sermon_anchor_book    = anchor.get("book")
    _sermon_anchor_chapter = anchor.get("chapter")
    _sermon_anchor_verse   = anchor.get("verse")
    chapter_anchor = data.get("explicit_chapter_anchor", {})
    _explicit_chapter_anchor_book = chapter_anchor.get("book")
    _explicit_chapter_anchor_chapter = chapter_anchor.get("chapter")
    _explicit_chapter_anchor_time = chapter_anchor.get("timestamp", 0.0)

    current_book    = data.get("current_book")    or _sermon_anchor_book
    current_chapter = data.get("current_chapter") or _sermon_anchor_chapter
    current_verse   = data.get("current_verse")   or _sermon_anchor_verse

    # ── Restore in-memory session log stream ─────────────────────────────────
    # This ensures that when the session eventually ends normally the Discord
    # log upload contains all lines from both before and after the pause.
    saved_log = data.get("stt_log", "")
    if saved_log:
        try:
            session_log_stream.truncate(0)
            session_log_stream.seek(0)
            session_log_stream.write(saved_log)
            # Leave the position at the end so new log lines append naturally
            session_log_stream.seek(0, 2)
        except Exception as _e:
            logger.warning(f"⚠️ Could not restore session log stream: {_e}")

    # Session restore injects context from outside the live audio stream.
    # Open a quarantine so the restored context is metadata only — the
    # operator must speak a reference before the engine will present anything.
    _open_system_quarantine("restore_session_snapshot")

    logger.info(
        f"📂 Session restored — anchor: {_sermon_anchor_book} {_sermon_anchor_chapter}:"
        f"{_sermon_anchor_verse}, {len(_verse_history)} verse(s) in history"
    )

def add_to_verse_history(ref: str, source: str = "MANUAL") -> None:
    """Add a verse to history without going through deliver_verse / Selenium.
    Used when the GUI sends a verse manually (text box or chapter browser click)
    so those refs still appear in the history panel and session notes.

    Issue A fix: reject refs that contain "None" or have no colon when they
    look like they should be verse refs, so history is never polluted with
    entries like "1 Chronicles 4None".

    Quarantine rule: system-side injections (MANUAL-ENTRY, CHAPTER-BROWSER,
    or any source that is not a live detection layer) open a quarantine window
    so the injected reference is metadata only and cannot silently steer the
    parser into presenting a verse.
    """
    import datetime as _dt2
    _ref = (ref or "").strip()

    # Guard: refuse any ref that contains the literal string "None"
    if "None" in _ref:
        logger.warning(
            f"⛔ add_to_verse_history rejected malformed ref '{_ref}' "
            f"(contains 'None') — history unchanged"
        )
        return

    # Guard: a non-empty ref must have recognisable structure
    # (at least "Book N" or "Book N:V")
    _parts = _ref.split()
    if len(_parts) < 2:
        logger.warning(
            f"⛔ add_to_verse_history rejected ref '{_ref}' — too short to be valid"
        )
        return

    _verse_history.append({
        "ref":   _ref,
        "time":  _dt2.datetime.now().strftime("%H:%M:%S"),
        "layer": source,
    })
    if _ref not in verses_cited:
        verses_cited.append(_ref)
    send_to_discord(_ref)
    logger.info(f"📋 Added to history ({source}): {_ref}")

    # System-side events are metadata only — open a quarantine so this
    # injection cannot steer subsequent inferred detections.
    _SYSTEM_SOURCES = {"MANUAL-ENTRY", "CHAPTER-BROWSER", "MANUAL", "RESTORE", "REMOTE"}
    if source in _SYSTEM_SOURCES:
        _open_system_quarantine(f"add_to_verse_history({source})")

def clear_verse_history():
    _verse_history.clear()


# ── REMOTE CONTROL API (Discord bridge) ───────────────────────────────────────
# These three helpers are the single, authoritative entry points the bot bridge
# (vv_bot_bridge.py) calls to drive the display from Discord. They mirror exactly
# what the GUI does for manual entry / panic, so remote and local control behave
# identically. They never raise — each returns (ok: bool, message: str) so the
# bridge can turn the result straight into an HTTP status + body.

def remote_present_verse(ref: str):
    """Present a verse from a remote (Discord) source, bypassing STT detection.

    This is the manual-override path: it does the same raw Selenium send the GUI
    text box uses (set input value → click PRESENT), updates sermon context, and
    records the ref in history (which also fires the verse-notification webhook).
    No confidence gate, no dedup/cooldown — a remote operator asked for it
    explicitly, so it always presents.
    """
    ref = (ref or "").strip()
    if not ref:
        return False, "No verse reference supplied"

    ctrl = _controller
    if ctrl is None or ctrl.driver is None:
        return False, "VerseView not connected — start the engine first"
    if ctrl.box is None or ctrl.btn is None:
        return False, "VerseView input / PRESENT button not found"

    try:
        # Dismiss any stale browser alert left by a previous bad send, otherwise
        # the next execute_script throws "unexpected alert open".
        try:
            _alert = ctrl.driver.switch_to.alert
            logger.warning(f"⚠️ Dismissing stale alert before remote send: \"{_alert.text}\"")
            _alert.dismiss()
        except Exception:
            pass

        with ctrl._send_lock:
            ctrl.driver.execute_script("arguments[0].value = arguments[1];", ctrl.box, ref)
            ctrl.driver.execute_script("arguments[0].click();", ctrl.btn)
            ctrl.note_presented_verse()
        logger.info(f"✅ REMOTE PRESENTED: {ref}")
        _trigger_atem_keyer()

        # Keep detection context in sync so contextual 'verse N' resolves correctly.
        try:
            parts = ref.split()
            if len(parts) >= 2:
                _book = " ".join(parts[:-1])
                _last = parts[-1]
                if ":" in _last:
                    _chap, _vs = _last.split(":", 1)
                else:
                    _chap, _vs = _last, ""
                set_context(_book, _chap, _vs)
        except Exception:
            pass

        # History + verse-notification webhook (same as GUI manual entry).
        try:
            add_to_verse_history(ref, source="REMOTE")
        except Exception:
            pass

        return True, f"Presented {ref}"
    except Exception as exc:
        logger.error(f"[remote] present failed for {ref}: {exc}")
        return False, f"Selenium error: {exc}"


def remote_clear():
    """Clear the currently displayed verse — remote equivalent of the panic button."""
    if _controller is None or _controller.driver is None:
        return False, "VerseView not connected — start the engine first"
    try:
        trigger_panic()   # cancels Smart-Amen timer + clicks iconClose
        return True, "Screen cleared"
    except Exception as exc:
        logger.error(f"[remote] clear failed: {exc}")
        return False, f"Clear failed: {exc}"


def remote_status() -> dict:
    """Connection + context snapshot for the bridge /status endpoint.

    'connected' means a live Selenium session exists (verses can be sent).
    Engine-running state is added by the bridge from the GUI flag, since the
    engine can be running but mid-reconnect (not yet connected).
    """
    connected = False
    try:
        if _controller is not None and _controller.driver is not None:
            _ = _controller.driver.title   # cheap liveness ping
            connected = True
    except Exception:
        connected = False
    vv_version = "unknown"
    try:
        if _controller is not None:
            vv_version = getattr(_controller, "vv_version", "unknown")
    except Exception:
        pass
    return {
        "connected":  connected,
        "book":       current_book or "",
        "chapter":    current_chapter or "",
        "verse":      current_verse or "",
        "vv_version": vv_version,
    }


# ── ONWARDS MODE ──────────────────────────────────────────────────────────────
onwards_active     = False
onwards_book       = None
onwards_chapter    = None
onwards_verse      = None
onwards_timer      = None
_onwards_timer_generation = 0
onwards_target_ref = None
onwards_trigger    = None
onwards_target_text = None
_onwards_generation = 0
_onwards_accepted_count = 0
_onwards_request_times = []
_onwards_total_requests = 0
_onwards_stream_offsets = {'primary': 0, 'secondary': 0}
_onwards_pending_streams = []
_onwards_fallback_timers = {}
_onwards_lock = threading.RLock()
ONWARDS_MODE = 'auto'
ONWARDS_PROVIDER = 'inherit'
ONWARDS_MODEL = ''
ONWARDS_ENDPOINT = ''
ONWARDS_TRANSCRIPT_PREFERENCE = 'english_preferred'
ONWARDS_INTERVAL = 3.0
ONWARDS_TIMEOUT = 60
ONWARDS_MAX_ADVANCES = 40
ONWARDS_REQUESTS_PER_MINUTE = 10
ONWARDS_MAX_REQUESTS = 180
ONWARDS_INSTRUCTIONS = ''
ONWARDS_DEEPSEEK_API_KEY = ''
ONWARDS_FREEPI_API_KEY = ''
ONWARDS_CUSTOM_API_KEY = ''
ONWARDS_FREEPI_TERMS_REVIEWED = False
ONWARDS_FREEPI_EXTERNAL_CONSENT = False
ONWARDS_FREEPI_USE_BASIS = 'unset'
ONWARDS_FREEPI_AUTHORIZATION_REF = ''
ONWARDS_FREEPI_PROBE_OK = False
_ONWARDS_PROBE_FINGERPRINT = ''


def _onwards_probe_fingerprint(provider, values):
    base = {'deepseek': 'https://api.deepseek.com', 'freepi': 'https://inference.freepi.ai/v1'}.get(provider, values.get('onwards_endpoint', ''))
    key_name = {'deepseek': 'onwards_deepseek_api_key', 'freepi': 'onwards_freepi_api_key', 'custom': 'onwards_custom_api_key'}.get(provider, '')
    payload = '\0'.join((provider, base or '', str(values.get('onwards_model') or ''), str(values.get(key_name) or '')))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


# Counter for consecutive NO matches — abort ONWARDS if clearly in wrong chapter
_onwards_consecutive_no = 0
# Bug EN-2 fix: raised from 5 → 12. Pastors who paraphrase/explain rather than
# reading verbatim would hit 5 NOs quickly even while still in the same chapter.
# 12 consecutive semantic mismatches gives more headroom before aborting.
_ONWARDS_MISMATCH_LIMIT = 12  # abort after this many straight NO results


def _stop_onwards():
    global onwards_active, onwards_timer, onwards_target_ref, onwards_trigger, _onwards_consecutive_no, _onwards_generation
    global _onwards_timer_generation
    global _onwards_pending_streams
    global _onwards_fallback_timers
    with _onwards_lock:
        _onwards_generation += 1
        onwards_active = False
        onwards_target_ref = None
        onwards_trigger = None
        _onwards_pending_streams = []
        for _fallback_timer in _onwards_fallback_timers.values():
            _fallback_timer.cancel()
        _onwards_fallback_timers = {}
        _onwards_timer_generation += 1
    onwards_active          = False
    _onwards_consecutive_no = 0
    if onwards_timer:
        onwards_timer.cancel()
    onwards_timer      = None
    onwards_target_ref = None
    onwards_trigger    = None
    logger.info("⏹️ ONWARDS mode stopped")

def _cancel_vtc(reason="Pending verse cancelled", outcome="CANCELLED"):
    global _vtc_pending_ref, _vtc_trigger_words, _vtc_timer, _vtc_source, _vtc_stream, _vtc_candidate_id
    with _vtc_lock:
        if _vtc_candidate_id and outcome:
            _delivery_event(_vtc_candidate_id, _vtc_pending_ref, _vtc_source, _vtc_stream,
                            "verse_interrupt", outcome, reason)
        if _vtc_timer:
            _vtc_timer.cancel()
        _vtc_pending_ref = None
        _vtc_trigger_words = []
        _vtc_timer = None
        _vtc_source = "UNKNOWN"
        _vtc_stream = None
        _vtc_candidate_id = None


def _start_vtc(ref, controller, source="UNKNOWN", stream=None, candidate_id=None):
    """Reserve the candidate before fetching so replaced fetches cannot reappear."""
    global _vtc_pending_ref, _vtc_trigger_words, _vtc_timer, _vtc_source, _vtc_stream, _vtc_candidate_id
    stream = stream if stream is not None else _safe_stream_role()
    candidate_id = _delivery_candidate(ref, source, stream, candidate_id)
    if ':' not in ref:
        return controller.send_verse(ref, bypass_cooldown=True, source=source,
                                     stream=stream, candidate_id=candidate_id)
    with _vtc_lock:
        if _vtc_pending_ref == ref:
            _delivery_event(candidate_id, ref, source, stream, "verse_interrupt", "SUPPRESSED",
                            "Same reference already pending", pending_candidate_id=_vtc_candidate_id)
            return False
        _cancel_vtc("Replaced by new reference")
        _vtc_pending_ref, _vtc_candidate_id = ref, candidate_id
        _vtc_source, _vtc_stream = source, stream
        _delivery_event(candidate_id, ref, source, stream, "verse_interrupt", "QUEUED",
                        "Waiting for verse text, then spoken semantic match", guard="VERSE_INTERRUPT_ENABLED",
                        expires_after_s=60, semantic_client_available=_role_has_llm("verse", groq_client, cerebras_client))
    try:
        text = fetch_verse_text(ref)
        if not text:
            time.sleep(1.0)  # existing single fetch retry
            text = fetch_verse_text(ref)
    except Exception as exc:
        with _vtc_lock:
            if _vtc_candidate_id == candidate_id:
                _cancel_vtc("Verse text fetch raised", "DELIVERY_FAILED")
                _delivery_event(candidate_id, ref, source, stream, "fetch", "ERROR",
                                "Verse text fetch raised", error_type=type(exc).__name__)
        return False
    with _vtc_lock:
        if _vtc_candidate_id != candidate_id:
            return False  # replacement already recorded a terminal outcome
        if not text:
            _delivery_event(candidate_id, ref, source, stream, "fetch", "ERROR",
                            "Verse text unavailable; using existing immediate-send fallback",
                            translation=BIBLE_TRANSLATION)
            _cancel_vtc(outcome=None)
            return controller.send_verse(ref, bypass_cooldown=True, source=source,
                                         stream=stream, candidate_id=candidate_id)
        _vtc_trigger_words = [text]
        _vtc_timer = threading.Timer(60.0, lambda: _vtc_expire(ref, candidate_id))
        _vtc_timer.daemon = True
        _vtc_timer.start()
    return False


def _vtc_expire(ref, candidate_id=None):
    with _vtc_lock:
        if _vtc_pending_ref == ref and (candidate_id is None or _vtc_candidate_id == candidate_id):
            _cancel_vtc("Verse was not matched within 60 seconds", "EXPIRED")

_vtc_semantic_in_flight = False
_vtc_last_check_time    = 0.0
_vtc_last_excerpt       = ""

def check_vtc(text, controller) -> bool:
    """Schedule a semantic worker for the current pending candidate."""
    global _vtc_pending_ref, _vtc_semantic_in_flight, _vtc_last_excerpt, _vtc_last_check_time
    excerpt = _excerpt_since_last_advance(40)
    with _vtc_lock:
        if not _vtc_pending_ref or not _vtc_trigger_words:
            return False
        now = time.time()
        if now - _vtc_last_check_time < 3.0:
            return False
        if not _role_has_llm("verse", groq_client, cerebras_client) or not excerpt:
            return False
        if _vtc_semantic_in_flight or excerpt == _vtc_last_excerpt:
            return False
        verse_text = _vtc_trigger_words[0]
        current_ref = _vtc_pending_ref
        candidate_id, source, stream = _vtc_candidate_id, _vtc_source, _vtc_stream
        _vtc_semantic_in_flight = True
        _vtc_last_excerpt = excerpt
        _vtc_last_check_time = now

    def task():
        global _vtc_semantic_in_flight, _vtc_last_excerpt
        try:
            if _shutdown_flag.is_set():
                return
            if _llm_semantic_match(verse_text, excerpt, label=current_ref):
                if _shutdown_flag.is_set():
                    return
                with _vtc_lock:
                    if _vtc_candidate_id != candidate_id:
                        return
                    _cancel_vtc(outcome=None)
                if controller.send_verse(current_ref, bypass_cooldown=True, source=source,
                                         stream=stream, candidate_id=candidate_id):
                    _mark_advance_offset()
        except Exception as exc:
            _delivery_event(candidate_id, current_ref, source, stream, "verse_interrupt", "ERROR",
                            "Semantic worker failed", error_type=type(exc).__name__)
        finally:
            _vtc_semantic_in_flight = False
            _vtc_last_excerpt = ""  # clear so the next new excerpt triggers a fresh check

    _vtc_t = threading.Thread(target=task, daemon=True)
    _active_bg_threads.append(_vtc_t)
    _vtc_t.start()
    return False


def _reset_onwards_timer():
    global onwards_timer, _onwards_timer_generation
    if onwards_timer:
        onwards_timer.cancel()
    _onwards_timer_generation += 1
    timer_generation = _onwards_timer_generation
    onwards_timer = threading.Timer(60.0, lambda: _expire_onwards_timer(timer_generation))
    onwards_timer.daemon = True
    onwards_timer.start()


def _expire_onwards_timer(generation):
    if generation == _onwards_timer_generation:
        _stop_onwards()


def _fetch_next_onwards(controller=None):
    global onwards_target_ref, onwards_trigger, onwards_target_text
    generation = _onwards_generation
    if not onwards_active:
        return
    # The semantic continuation target must stay within the accepted chapter.
    # Bible metadata is KJV-derived, so unknown chapter sizes retain the existing
    # fetch path rather than guessing a boundary for another translation.
    from bible_metadata import verse_count
    chapter_size = verse_count(onwards_book, onwards_chapter)
    if chapter_size is not None and onwards_verse >= chapter_size:
        _session_decision(
            'onwards', 'LIMIT_REACHED', 'Reached the known chapter boundary; continuation stopped',
            ref=f'{onwards_book} {onwards_chapter}:{onwards_verse}',
            next_reference=f'{onwards_book} {onwards_chapter}:{onwards_verse + 1}',
            chapter_verse_count=chapter_size,
        )
        _stop_onwards()
        return
    next_v = onwards_verse + 1
    ref    = f"{onwards_book} {onwards_chapter}:{next_v}"
    text   = fetch_verse_text(ref)
    if text and generation == _onwards_generation and onwards_active:
        onwards_target_text = text
        words           = re.findall(r'[a-z]+', text.lower())[:6]
        onwards_trigger    = " ".join(words)
        onwards_target_ref = ref
        logger.info(f"⏭️ ONWARDS READY: {ref}")
        if controller is not None:
            _drain_onwards_pending(controller)
    else:
        logger.warning(f"⚠️ ONWARDS couldn't fetch {ref} — stopping.")
        _stop_onwards()


class _OnwardsProviderNotReady(RuntimeError):
    """A local readiness gate prevented any continuation-provider dispatch."""


def _release_onwards_request_reservation(generation, request_stamp):
    """Return a reserved slot when a pre-dispatch readiness check closes."""
    global _onwards_total_requests, _onwards_request_times
    if generation != _onwards_generation:
        return
    with _onwards_lock:
        try:
            _onwards_request_times.remove(request_stamp)
        except ValueError:
            return
        _onwards_total_requests = max(0, _onwards_total_requests - 1)


def _start_onwards(book, chapter, verse, *, controller=None):
    global onwards_active, onwards_book, onwards_chapter, onwards_verse, _onwards_generation
    global onwards_target_ref, onwards_target_text, onwards_trigger
    if ONWARDS_MODE == 'off' or not str(verse).isdigit() or int(verse) < 1:
        _session_decision('onwards', 'SUPPRESSED', 'Mode is off or reference has no verse', ref=f'{book} {chapter}:{verse}')
        return False
    _stop_onwards()
    with _onwards_lock:
        _onwards_generation += 1
        onwards_active  = True
        onwards_book    = book
        onwards_chapter = chapter
        onwards_verse   = int(verse)
        onwards_target_ref = onwards_target_text = onwards_trigger = None
    _session_decision('onwards', 'STARTED', 'Monitoring from accepted verse', ref=f'{book} {chapter}:{verse}', mode=ONWARDS_MODE)
    _reset_onwards_timer()
    logger.info(f"▶️ ONWARDS mode started from {book} {chapter}:{verse}")
    threading.Thread(target=_fetch_next_onwards, args=(controller,), daemon=True).start()
    return True


_onwards_semantic_in_flight = False
_onwards_last_check_time    = 0.0
_onwards_last_excerpt       = ""


def _onwards_stream_excerpt(stream):
    if stream == 'secondary':
        data = full_sermon_transcript_secondary
    else:
        data = full_sermon_transcript
    start = _onwards_stream_offsets.get(stream or 'primary', 0)
    tail = data[start:].strip()
    words = tail.split()
    return ' '.join(words[-80:]) if words else ''


def _drain_onwards_pending(controller):
    with _onwards_lock:
        if _onwards_semantic_in_flight or not onwards_active or not onwards_target_ref or not _onwards_pending_streams:
            return
        wait_for = ONWARDS_INTERVAL - (time.time() - _onwards_last_check_time)
        if wait_for > 0:
            generation = _onwards_generation
            timer = threading.Timer(wait_for, lambda: _drain_onwards_pending(controller)
                                    if generation == _onwards_generation else None)
            timer.daemon = True
            timer.start()
            return
        stream = _onwards_pending_streams.pop(0)
    _check_onwards_advance('', controller, stream=stream)


def _onwards_model_result(current_ref, current_text, next_ref, next_text, excerpt, *, stream=None,
                          cancellation_check=None):
    """Return strict structured evidence from the selected continuation route."""
    import onwards_ai
    provider = ONWARDS_PROVIDER
    if provider == 'freepi':
        if not _onwards_freepi_ready():
            raise _OnwardsProviderNotReady(
                'Freepi readiness changed before dispatch; no transcript excerpt was sent.')
        base, key, model = 'https://inference.freepi.ai/v1', ONWARDS_FREEPI_API_KEY, ONWARDS_MODEL or 'deepseek-v4.1-flash'
    elif provider == 'deepseek':
        base, key, model = 'https://api.deepseek.com', ONWARDS_DEEPSEEK_API_KEY, ONWARDS_MODEL or 'deepseek-flash'
    elif provider == 'custom':
        base, key, model = ONWARDS_ENDPOINT, ONWARDS_CUSTOM_API_KEY, ONWARDS_MODEL
    else:
        messages = onwards_ai.build_progress_messages(current_ref, current_text, next_ref, next_text,
                                                      excerpt, ONWARDS_INSTRUCTIONS)
        if provider in ('groq', 'cerebras', 'mistral', 'local'):
            clients = {'groq': groq_client, 'cerebras': cerebras_client, 'mistral': mistral_client}
            models = {'groq': GROQ_VERSE_MODEL, 'cerebras': 'qwen-3.8-27b', 'mistral': 'mistral-small-latest'}
            model = ONWARDS_MODEL or models.get(provider, '')
            if provider == 'local':
                local = _local_client_for('verse')
                if local is None:
                    raise RuntimeError('Selected local continuation model is unavailable.')
                _model_decision_event('REQUESTED', 'Dispatching continuation classification',
                                      stream=stream, reference=current_ref, next_reference=next_ref,
                                      provider='local', model=local.model, excerpt_chars=len(excerpt))
                response = local.chat.completions.create(model=local.model, messages=messages,
                                                         temperature=0, max_tokens=180,
                                                         timeout=ONWARDS_TIMEOUT)
            else:
                client = clients.get(provider)
                if client is None:
                    raise RuntimeError(f'Selected {provider} continuation route is unavailable; no fallback was used.')
                _model_decision_event('REQUESTED', 'Dispatching continuation classification',
                                      stream=stream, reference=current_ref, next_reference=next_ref,
                                      provider=provider, model=model, excerpt_chars=len(excerpt))
                response = client.chat.completions.create(model=model, messages=messages,
                                                          temperature=0, max_tokens=180,
                                                          timeout=ONWARDS_TIMEOUT)
        elif provider == 'auto':
            route_provider, route_model = _onwards_route_identity()
            _model_decision_event('REQUESTED', 'Dispatching continuation classification through the selected Auto route',
                                  stream=stream, reference=current_ref, next_reference=next_ref,
                                  provider=route_provider, model=route_model, excerpt_chars=len(excerpt))
            response = _role_completion('onwards', messages, None, '', temperature=0,
                                        max_tokens=180, request_timeout=ONWARDS_TIMEOUT,
                                        cancellation_check=cancellation_check)
        else:
            route_provider, route_model = _onwards_route_identity()
            _model_decision_event('REQUESTED', 'Dispatching continuation classification',
                                  stream=stream, reference=current_ref, next_reference=next_ref,
                                  provider=route_provider, model=route_model, excerpt_chars=len(excerpt))
            response = _role_completion('verse', messages, groq_client or cerebras_client,
                                        GROQ_VERSE_MODEL if groq_client else 'qwen-3.8-27b',
                                        temperature=0, max_tokens=180,
                                        request_timeout=ONWARDS_TIMEOUT)
        raw = response.choices[0].message.content
        return onwards_ai.parse_progress_result(raw, excerpt)
    messages = onwards_ai.build_progress_messages(current_ref, current_text, next_ref, next_text,
                                                  excerpt, ONWARDS_INSTRUCTIONS)
    if provider == 'freepi' and not _onwards_freepi_ready():
        raise _OnwardsProviderNotReady(
            'Freepi readiness changed before dispatch; no transcript excerpt was sent.')
    _model_decision_event('REQUESTED', 'Dispatching continuation classification',
                          stream=stream, reference=current_ref, next_reference=next_ref,
                          provider=provider, model=model, excerpt_chars=len(excerpt))
    try:
        raw = onwards_ai.openai_completion(base, key, model, messages, ONWARDS_TIMEOUT)
    except Exception:
        if provider == 'freepi':
            _disable_onwards_freepi('Freepi request failed; continuation is disabled for this session.')
        raise
    result = onwards_ai.parse_progress_result(raw, excerpt)
    if provider == 'freepi' and result is None:
        _disable_onwards_freepi('Freepi returned an unexpected or ambiguous response; continuation is disabled for this session.')
    return result


def _onwards_freepi_ready():
    authorized = (ONWARDS_FREEPI_USE_BASIS == 'personal'
                  or (ONWARDS_FREEPI_USE_BASIS == 'written_authorization' and bool(ONWARDS_FREEPI_AUTHORIZATION_REF)))
    return bool(ONWARDS_FREEPI_TERMS_REVIEWED and ONWARDS_FREEPI_EXTERNAL_CONSENT
                and authorized and ONWARDS_FREEPI_PROBE_OK and ONWARDS_FREEPI_API_KEY)


def _disable_onwards_freepi(reason):
    global ONWARDS_FREEPI_PROBE_OK
    ONWARDS_FREEPI_PROBE_OK = False
    _session_decision('onwards', 'PROVIDER_DISABLED', reason, provider='freepi')


def _onwards_route_identity():
    if ONWARDS_PROVIDER == 'auto':
        router = _cloud_router_for('onwards')
        if router:
            try:
                provider, model = router.route('onwards')
                return provider, model
            except CloudError:
                return 'auto-unavailable', None
        return 'auto-unavailable', None
    if ONWARDS_PROVIDER != 'inherit':
        return ONWARDS_PROVIDER, ONWARDS_MODEL or None
    router = _cloud_router_for('verse')
    if router:
        try:
            return router.route('verse')
        except Exception:
            return 'free-profile', None
    if _local_llm_active_for('verse'):
        client = _local_client_for('verse')
        return 'local', getattr(client, 'model', None)
    if groq_client:
        return 'groq', GROQ_VERSE_MODEL
    if cerebras_client:
        return 'cerebras', 'qwen-3.8-27b'
    if mistral_client:
        return 'mistral', 'mistral-small-latest'
    return 'unavailable', None


def test_onwards_provider_connection(provider=None, values=None):
    """Synthetic generic probe only; never uses transcript or verse content."""
    global ONWARDS_FREEPI_PROBE_OK, _ONWARDS_PROBE_FINGERPRINT
    import onwards_ai
    values = values or {}
    provider = provider or values.get('onwards_provider') or ONWARDS_PROVIDER
    if provider == 'deepseek':
        base, key, model = 'https://api.deepseek.com', values.get('onwards_deepseek_api_key', ONWARDS_DEEPSEEK_API_KEY), values.get('onwards_model') or ONWARDS_MODEL or 'deepseek-flash'
    elif provider == 'freepi':
        use_basis = values.get('onwards_freepi_use_basis')
        if not (values.get('onwards_freepi_terms_reviewed') is True
                and values.get('onwards_freepi_external_consent') is True
                and use_basis in ('personal', 'written_authorization')
                and (use_basis == 'personal' or str(values.get('onwards_freepi_authorization_ref') or '').strip())):
            return False, 'Freepi test skipped: review the terms, complete any required consent directly with Freepi, and confirm eligible key use first.'
        base, key, model = 'https://inference.freepi.ai/v1', values.get('onwards_freepi_api_key', ONWARDS_FREEPI_API_KEY), values.get('onwards_model') or 'deepseek-v4.1-flash'
    elif provider == 'custom':
        base, key, model = values.get('onwards_endpoint', ONWARDS_ENDPOINT), values.get('onwards_custom_api_key', ONWARDS_CUSTOM_API_KEY), values.get('onwards_model') or ONWARDS_MODEL
    else:
        return False, 'Synthetic test is available for DeepSeek, Freepi and custom OpenAI-compatible endpoints. Existing AI routes use their configured connection checks.'
    if not key or not model or not onwards_ai.valid_endpoint(base):
        return False, 'Save a valid endpoint, model and separate provider key first.'
    try:
        ok = onwards_ai.synthetic_probe(base, key, model, timeout=min(30, int(values.get('onwards_timeout', ONWARDS_TIMEOUT))))
    except Exception as exc:
        ok = False
        reason = str(exc)
        if 'consent' in reason.casefold() or 'agree' in reason.casefold():
            reason = 'Provider requires a consent response. VerseView did not reply; no speech excerpt will be sent.'
        else:
            reason = f'Synthetic provider probe failed ({type(exc).__name__}). No speech excerpt was sent.'
    else:
        reason = 'Synthetic probe succeeded. No sermon transcript or verse content was sent.' if ok else 'Provider did not return the expected generic probe response; no speech excerpt was sent.'
    if provider == 'freepi':
        ONWARDS_FREEPI_PROBE_OK = bool(ok)
        _ONWARDS_PROBE_FINGERPRINT = _onwards_probe_fingerprint(provider, values) if ok else ''
    return bool(ok), reason


def _on_verse_accepted(ref, source, stream, controller):
    """Start Auto only after the guarded browser command was accepted."""
    global _onwards_stream_offsets, _onwards_accepted_count
    global onwards_verse, onwards_target_ref, onwards_target_text
    if str(source or '').upper() == 'ONWARDS' and onwards_active and ref == onwards_target_ref:
        with _onwards_lock:
            # Every stream's current text has been consumed by this progression
            # decision. A queued second stream must not replay its old tail
            # against the newly selected next verse.
            _onwards_stream_offsets = {'primary': len(full_sermon_transcript),
                                       'secondary': len(full_sermon_transcript_secondary)}
            onwards_verse += 1
            _onwards_accepted_count += 1
            onwards_target_ref = None
            onwards_target_text = None
        _reset_onwards_timer()
        threading.Thread(target=_fetch_next_onwards, args=(controller,), daemon=True).start()
        return
    if onwards_active and str(source or '').upper() != 'ONWARDS':
        _stop_onwards()
    if ':' not in ref or ONWARDS_MODE not in ('auto', 'suggest'):
        return
    source_name = str(source or '').upper()
    if (source_name in {'MANUAL', 'QUEUE', 'ONWARDS', 'VTC', 'WATCHER', 'AI', 'RANGE'}
            or 'MANUAL' in source_name):
        _session_decision('onwards', 'SUPPRESSED', 'Accepted delivery source does not start Auto',
                          ref=ref, source=source, stream=stream)
        return
    with verse_queue_lock:
        if verse_queue or _queue_fetching:
            _session_decision('onwards', 'SUPPRESSED', 'Explicit range queue is active', ref=ref, source=source)
            return
    parts = ref.rsplit(' ', 1)
    if len(parts) != 2 or ':' not in parts[1]:
        return
    chapter, verse = parts[1].split(':', 1)
    if not verse.isdigit():
        return
    _onwards_stream_offsets = {'primary': len(full_sermon_transcript),
                               'secondary': len(full_sermon_transcript_secondary)}
    _start_onwards(parts[0], chapter, verse, controller=controller)

def _check_onwards_advance(text, controller, stream=None, *, release_fallback=False) -> bool:
    global onwards_verse, _onwards_semantic_in_flight, _onwards_last_excerpt, _onwards_last_check_time
    global _onwards_total_requests, _onwards_request_times, _onwards_accepted_count
    if not onwards_active or not onwards_target_ref or not onwards_target_text:
        return False
    now = time.time()
    stream = stream or _safe_stream_role() or 'primary'
    if ONWARDS_TRANSCRIPT_PREFERENCE == 'primary_only' and stream != 'primary':
        return False
    if ONWARDS_TRANSCRIPT_PREFERENCE == 'english_preferred' and not release_fallback:
        language = SECONDARY_LANGUAGE if stream == 'secondary' else PRIMARY_LANGUAGE
        other_language = PRIMARY_LANGUAGE if stream == 'secondary' else SECONDARY_LANGUAGE
        if language != 'en' and DUAL_STT_ENABLED and other_language == 'en':
            with _onwards_lock:
                if stream not in _onwards_fallback_timers:
                    generation = _onwards_generation
                    def release():
                        with _onwards_lock:
                            _onwards_fallback_timers.pop(stream, None)
                        if generation == _onwards_generation:
                            _session_decision('onwards', 'FALLBACK_RELEASED',
                                              'English preference window elapsed; independent stream released',
                                              stream=stream, preference_window_s=2)
                            _check_onwards_advance('', controller, stream=stream, release_fallback=True)
                    timer = threading.Timer(2.0, release)
                    timer.daemon = True
                    _onwards_fallback_timers[stream] = timer
                    _session_decision('onwards', 'FALLBACK_HELD',
                                      'Waiting up to two seconds for the configured English stream',
                                      stream=stream, preference_window_s=2)
                    timer.start()
            return False
    if release_fallback:
        with _onwards_lock:
            _onwards_fallback_timers.pop(stream, None)
    if _onwards_semantic_in_flight:
        with _onwards_lock:
            if stream not in _onwards_pending_streams:
                _onwards_pending_streams.append(stream)
                _session_decision('onwards', 'QUEUED', 'Independent stream awaits the active continuation check', stream=stream)
        return False
    if now - _onwards_last_check_time < ONWARDS_INTERVAL:
        return False
    excerpt = _onwards_stream_excerpt(stream)
    if not excerpt or excerpt == _onwards_last_excerpt:
        return False
    if ONWARDS_PROVIDER == 'freepi' and not _onwards_freepi_ready():
        _model_decision_event('SKIPPED',
                              'Freepi eligibility or session probe is not ready; no model request was dispatched',
                              stream=stream, reference=f'{onwards_book} {onwards_chapter}:{onwards_verse}',
                              next_reference=onwards_target_ref, provider='freepi',
                              model=ONWARDS_MODEL or 'deepseek-v4.1-flash',
                              excerpt_chars=len(excerpt))
        return False
    with _onwards_lock:
        if _onwards_total_requests >= ONWARDS_MAX_REQUESTS or _onwards_accepted_count >= ONWARDS_MAX_ADVANCES:
            _session_decision('onwards', 'LIMIT_REACHED', 'Session continuation limit reached',
                              stream=stream, requests=_onwards_total_requests, advances=_onwards_accepted_count)
            _stop_onwards()
            return False
        recent = [stamp for stamp in _onwards_request_times if now - stamp < 60]
        _onwards_request_times = recent
        if len(recent) >= ONWARDS_REQUESTS_PER_MINUTE:
            _session_decision('onwards', 'SUPPRESSED', 'Per-minute request limit reached', stream=stream)
            return False
        current_ref = f'{onwards_book} {onwards_chapter}:{onwards_verse}'
        next_ref, next_text = onwards_target_ref, onwards_target_text
        generation, delivery_epoch = _onwards_generation, _delivery_epoch
        _onwards_semantic_in_flight = True
        _onwards_last_excerpt = excerpt
        _onwards_last_check_time = now
        request_stamp = now
        _onwards_request_times.append(request_stamp)
        _onwards_total_requests += 1
    def task():
        global onwards_verse, onwards_target_ref, onwards_target_text
        global _onwards_semantic_in_flight, _onwards_last_excerpt
        try:
            if generation != _onwards_generation or not onwards_active:
                return
            if ONWARDS_PROVIDER == 'freepi' and not _onwards_freepi_ready():
                _release_onwards_request_reservation(generation, request_stamp)
                _model_decision_event('SKIPPED',
                                      'Freepi readiness changed before dispatch; no model request was sent',
                                      stream=stream, reference=current_ref, next_reference=next_ref,
                                      provider='freepi', model=ONWARDS_MODEL or 'deepseek-v4.1-flash',
                                      excerpt_chars=len(excerpt))
                return
            current_text = fetch_verse_text(current_ref)
            if not current_text:
                _delivery_event(uuid.uuid4().hex[:12], current_ref, 'ONWARDS', stream,
                                'fetch', 'ERROR', 'Current comparison verse unavailable')
                return
            route_provider, route_model = _onwards_route_identity()
            result = _onwards_model_result(current_ref, current_text, next_ref, next_text, excerpt,
                                           stream=stream,
                                           cancellation_check=lambda: (generation != _onwards_generation
                                               or delivery_epoch != _delivery_epoch or not onwards_active))
            decision = result.get('decision') if result else 'UNCERTAIN'
            _model_decision_event('RESULT', 'Structured continuation classification completed',
                                  stream=stream, reference=current_ref, next_reference=next_ref,
                                  provider=route_provider, model=route_model, decision=decision,
                                  confidence=result.get('confidence') if result else None,
                                  evidence_chars=len(result.get('evidence', '')) if result else 0)
            if decision == 'COMMENTARY' and generation == _onwards_generation:
                _session_decision('onwards', 'SUSPENDED', 'Commentary paused automatic continuation',
                                  ref=current_ref, stream=stream)
                _stop_onwards()
                return
            if (decision != 'NEXT' or generation != _onwards_generation or delivery_epoch != _delivery_epoch
                    or not onwards_active or onwards_target_ref != next_ref or WORSHIP_MODE or DELIVERY_HOLD):
                return
            if ONWARDS_MODE == 'suggest':
                _session_decision('onwards', 'APPROVAL_REQUIRED', 'Continuation suggestion awaits operator approval',
                                  ref=next_ref, stream=stream, confidence=result['confidence'])
                if CONFIRM_REQUEST_CALLBACK:
                    approved = CONFIRM_REQUEST_CALLBACK(next_ref, result['confidence'],
                        uuid.uuid4().hex[:12], 'ONWARDS_SUGGEST', stream)
                    if not approved or generation != _onwards_generation or delivery_epoch != _delivery_epoch:
                        return
                else:
                    return
            deliver_verse(next_ref, controller, bypass_cooldown=True, confidence=result['confidence'],
                          source='ONWARDS', stream=stream, expected_epoch=delivery_epoch)
        except _OnwardsProviderNotReady as exc:
            _release_onwards_request_reservation(generation, request_stamp)
            _model_decision_event('SKIPPED', str(exc), stream=stream,
                                  reference=current_ref, next_reference=next_ref,
                                  provider='freepi', model=ONWARDS_MODEL or 'deepseek-v4.1-flash',
                                  excerpt_chars=len(excerpt))
        except Exception as exc:
            _delivery_event(uuid.uuid4().hex[:12], current_ref, 'ONWARDS', stream,
                            'onwards_worker', 'ERROR', 'Onwards worker failed', error_type=type(exc).__name__)
        finally:
            _onwards_semantic_in_flight = False
            _onwards_last_excerpt = ''
            _drain_onwards_pending(controller)

    worker = threading.Thread(target=task, daemon=True)
    _active_bg_threads.append(worker)
    worker.start()
    return False


def _clear_verse_queue(reason):
    """Caller holds verse_queue_lock; invalidate outstanding fetch workers too."""
    global _queue_generation
    _queue_generation += 1
    for ref, _, _, candidate_id, stream in verse_queue:
        _delivery_event(candidate_id, ref, "QUEUE", stream, "range_queue", "CANCELLED", reason)
    for candidate_id, (ref, stream) in _queue_fetching.items():
        _delivery_event(candidate_id, ref, "QUEUE", stream, "fetch", "CANCELLED", reason)
    verse_queue.clear()
    _queue_fetching.clear()


def queue_verse_range(book, chapter, start_verse, end_verse, controller):
    _stop_onwards()
    stream = _safe_stream_role()
    with verse_queue_lock:
        _clear_verse_queue("Replaced by new verse range")
        generation = _queue_generation
        candidates = []
        for v in range(start_verse + 1, end_verse + 1):
            ref = f"{book} {chapter}:{v}"
            candidate_id = _delivery_candidate(ref, "QUEUE", stream)
            candidates.append((candidate_id, ref))
            _queue_fetching[candidate_id] = (ref, stream)
            _delivery_event(candidate_id, ref, "QUEUE", stream, "fetch", "QUEUED",
                            "Range continuation awaiting verse text", queue_length=len(candidates))

    def fetch_all():
        for candidate_id, ref in candidates:
            with verse_queue_lock:
                if generation != _queue_generation:
                    return
            try:
                text = fetch_verse_text(ref)
                error_type = None
            except Exception as exc:
                text, error_type = None, type(exc).__name__
            with verse_queue_lock:
                if generation != _queue_generation:
                    return
                _queue_fetching.pop(candidate_id, None)
                if text:
                    verse_queue.append((ref, text, time.time(), candidate_id, stream))
                    _delivery_event(candidate_id, ref, "QUEUE", stream, "range_queue", "QUEUED",
                                    "Releases when spoken excerpt semantically matches verse",
                                    queue_length=len(verse_queue), expires_after_s=180,
                                    semantic_client_available=_role_has_llm("verse", groq_client, cerebras_client))
                else:
                    _delivery_event(candidate_id, ref, "QUEUE", stream, "fetch", "DELIVERY_FAILED",
                                    "Verse text unavailable", translation=BIBLE_TRANSLATION,
                                    error_type=error_type)

    threading.Thread(target=fetch_all, daemon=True).start()


_queue_semantic_in_flight = False
_queue_last_check_time    = 0.0
_queue_last_excerpt       = ""

def check_verse_queue(transcript, controller) -> bool:
    # NOTE: WORSHIP_MODE does NOT bail here — detection runs for debug logging.
    global _queue_semantic_in_flight, _queue_last_excerpt, _queue_last_check_time
    global current_book, current_chapter, current_verse
    with verse_queue_lock:
        if not verse_queue:
            return False
        next_ref, verse_text, queue_time, candidate_id, stream = verse_queue[0]
        
    now = time.time()
    
    # Abandonment condition (a): Time-based — abandon after 3 minutes
    if now - queue_time > 180:  # 3 minutes = 180 seconds
        with verse_queue_lock:
            if verse_queue and verse_queue[0][3] == candidate_id:
                verse_queue.pop(0)
                _delivery_event(candidate_id, next_ref, "QUEUE", stream, "range_queue", "EXPIRED",
                                "Exceeded 3 minute wait")
        return False
    
    # Abandonment conditions (b) and (c): verse-distance and book-change
    if current_book and current_chapter:
        try:
            queued_parts = next_ref.split()
            if len(queued_parts) >= 2 and ":" in queued_parts[-1]:
                queued_book = " ".join(queued_parts[:-1])
                queued_chapter, queued_verse_num = queued_parts[-1].split(":")
                
                queued_xref_anchor = bool(
                    _xref_anchor_book and _xref_anchor_chapter
                    and queued_book.lower() == _xref_anchor_book.lower()
                    and queued_chapter == str(_xref_anchor_chapter)
                    and _xref_anchor_time
                    and now - _xref_anchor_time < _XREF_ANCHOR_TTL
                )
                # A freshly accepted cross-reference owns a short-lived overlay
                # anchor. Keep its range continuation eligible while that
                # reviewed anchor is active, even though the sermon book stays
                # unchanged for ordinary contextual verse requests.
                if queued_book.lower() != current_book.lower() and not queued_xref_anchor:
                    with verse_queue_lock:
                        if verse_queue and verse_queue[0][3] == candidate_id:
                            verse_queue.pop(0)
                            _delivery_event(candidate_id, next_ref, "QUEUE", stream, "range_queue", "CANCELLED", "sermon moved to different book")
                    return False
                
                # Condition (b): Same book, same chapter — check verse distance (5 verses ahead)
                if not queued_xref_anchor and queued_chapter == current_chapter and current_verse:
                    if int(current_verse) >= int(queued_verse_num) + 5:
                        with verse_queue_lock:
                            if verse_queue and verse_queue[0][3] == candidate_id:
                                verse_queue.pop(0)
                                _delivery_event(candidate_id, next_ref, "QUEUE", stream, "range_queue", "CANCELLED", "sermon advanced past target")
                        return False
                
                # Condition (b-ext): Moved more than 1 chapter ahead in same book
                try:
                    if (not queued_xref_anchor
                            and int(current_chapter) > int(queued_chapter) + 1):
                        with verse_queue_lock:
                            if verse_queue and verse_queue[0][3] == candidate_id:
                                verse_queue.pop(0)
                                _delivery_event(candidate_id, next_ref, "QUEUE", stream, "range_queue", "CANCELLED", "sermon advanced past target chapter")
                        return False
                except ValueError:
                    pass
        except (ValueError, IndexError):
            pass  # If parsing fails, continue with normal logic
    
    if now - _queue_last_check_time < 3.0:
        return False # Minimum 3s between semantic checks for QUEUE
        
    excerpt = _excerpt_since_last_advance(40)
    if not excerpt:
        return False
        
    if _role_has_llm("verse", groq_client, cerebras_client):
        if _queue_semantic_in_flight:
            return False
        if excerpt == _queue_last_excerpt:
            return False
            
        current_ref = next_ref
        queue_epoch = _delivery_epoch
        _queue_semantic_in_flight = True
        _queue_last_excerpt = excerpt
        _queue_last_check_time = now
        
        def task():
            global _queue_semantic_in_flight, _queue_last_excerpt
            try:
                if _shutdown_flag.is_set():
                    return
                if _llm_semantic_match(verse_text, excerpt, label=f"QUEUE {current_ref}"):
                    if _shutdown_flag.is_set():
                        return
                    with verse_queue_lock:
                        if verse_queue and verse_queue[0][3] == candidate_id:
                            verse_queue.pop(0)
                        else:
                            return  # Queue advanced while we were checking
                    logger.info(f"🎯 AUTO-ADVANCE: {current_ref}")
                    if controller.send_verse(current_ref, bypass_cooldown=True, source="QUEUE",
                                             stream=stream, candidate_id=candidate_id, expected_epoch=queue_epoch):
                        _mark_advance_offset()
            except Exception as exc:
                _delivery_event(candidate_id, current_ref, "QUEUE", stream, "range_queue", "ERROR",
                                "Queue semantic worker failed", error_type=type(exc).__name__)
            finally:
                _queue_semantic_in_flight = False
                _queue_last_excerpt = ""  # clear so next new excerpt triggers a fresh check
                
        _queue_t = threading.Thread(target=task, daemon=True)
        _active_bg_threads.append(_queue_t)
        _queue_t.start()
        return False
    # Fallback: no LLM client → no auto-advance for this verse
    return False


def check_and_queue_range(text, base_ref, controller):
    if ":" not in base_ref:
        return False
    try:
        start_v = int(base_ref.rsplit(":", 1)[1])
    except (TypeError, ValueError, IndexError):
        return False

    # Keep a numeric dash range beginning at this reference recognizable
    # through number normalization, without treating unrelated dates or
    # quantities elsewhere in the transcript as verse ranges.
    def preserve_matching_dash_range(match):
        try:
            if int(match.group(1)) == start_v:
                return f"{match.group(1)} to {match.group(2)}"
        except ValueError:
            pass
        return match.group(0)

    range_text = re.sub(
        r"(?<!\d)(\d+)\s*[-–—]\s*(\d+)(?!\d)",
        preserve_matching_dash_range,
        text,
    )
    range_text = re.sub(r"(?<!\w)(?:ടു|മുതൽ)(?!\w)", "to", range_text)
    num_norm = normalize_numbers_only(range_text)
    range_m = next(
        (match for match in RANGE_RE.finditer(num_norm)
         if int(match.group("start")) == start_v),
        None,
    )
    if not range_m:
        return False
    try:
        end_v                     = int(range_m.group("end"))
        parts                     = base_ref.split()
        book                      = " ".join(parts[:-1])
        chap_str, startv_str      = parts[-1].split(":")
        start_v                   = int(startv_str)
        if end_v > start_v and end_v <= start_v + 30:
            queue_verse_range(book, chap_str, start_v, end_v, controller)
            return True
    except Exception:
        return False
    return False


# ── DISCORD VERSE NOTIFICATION ────────────────────────────────────────────────
def send_to_discord(verse: str):
    # Bug 4 fix: Dual-STT streams can both call send_to_discord for the same ref
    # within milliseconds of each other.  Guard with a short dedup window so only
    # the first caller actually posts to the webhook; the second is silently dropped.
    global _discord_sent
    now_ds = time.time()
    last_ds = _discord_sent.get(verse, 0.0)
    if (now_ds - last_ds) < _DISCORD_DEDUP_SECS:
        logger.debug(f"📩 Discord send suppressed (duplicate within {_DISCORD_DEDUP_SECS}s): {verse}")
        return
    _discord_sent[verse] = now_ds

    def do_send(payload):
        try:
            r = requests.post(DISCORD_WEBHOOK_URL, json=payload, timeout=5, verify=certifi.where())
            if r.status_code == 204:
                logger.info("📩 Sent to Discord")
        except Exception as e:
            logger.error(f"Discord failed: {e}")

    lower = verse.lower().replace(" ", "")
    if "67" in lower or "6:7" in lower or re.search(r'6\s*7', lower):
        threading.Thread(target=do_send, args=({"content": "SIXX SEVENNN 🔥"},), daemon=True).start()

    threading.Thread(target=do_send, args=({"content": f"✝️ Verse Detected: {verse}"},), daemon=True).start()


def translate_to_english(text: str) -> str:
    if not text.strip():
        return text
    translation_router = _cloud_router_for('translation')
    if translation_router:
        try:
            return _free_cloud_completion('translation', messages=[{'role': 'user', 'content':
                'Translate this Malayalam text to English. Return only the translation:\n' + text}]
                ).choices[0].message.content.strip()
        except CloudError:
            return text  # retain the raw source on quota/auth/transport failure

    def _is_bad_translation(original: str, result: str) -> bool:
        """Return True if result looks like a failed/offensive/nonsensical translation."""
        if not result or not result.strip():
            return True
        r = result.strip()
        # Suspiciously short when input was long
        if len(original) > 30 and len(r) < 3:
            return True
        # Still contains substantial Malayalam Unicode (translation didn't work)
        ml_chars = sum(1 for c in r if '\u0D00' <= c <= '\u0D7F')
        if ml_chars > len(r) * 0.3:
            return True
        # Looks like an API error message
        if any(phrase in r.lower() for phrase in [
            "i cannot", "i can't", "translation failed", "error",
            "sorry", "unable to", "not able to",
        ]):
            return True
        return False

    try:
        url = "https://api.sarvam.ai/translate"
        headers = {
            "Content-Type": "application/json",
            "api-subscription-key": SARVAM_API_KEY
        }
        payload = {
            "input": text,
            "source_language_code": "ml-IN",
            "target_language_code": "en-IN",
            "model": "mayura:v1",
            "speaker_gender": "Male",
            "mode": "formal",
            "enable_preprocessing": True
        }
        r = requests.post(url, headers=headers, json=payload, timeout=5, verify=certifi.where())
        if r.status_code == 200:
            translated = r.json().get("translated_text", "")
            if translated and not _is_bad_translation(text, translated):
                return translated
    except Exception as e:
        logger.debug(f"Sarvam translate exception: {e}")

    try:
        if groq_client:
            prompt = f"Translate this Malayalam text to English. Return only the translated text, nothing else:\n{text}"
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {GROQ_API_KEY}", "Content-Type": "application/json"},
                json={"model": GROQ_VERSE_MODEL, "reasoning_effort": "none",
                      "messages": [{"role": "user", "content": prompt}], "temperature": 0.2},
                timeout=5, verify=certifi.where()
            )
            if r.status_code == 200:
                translated = r.json()["choices"][0]["message"]["content"].strip()
                if translated and not translated.lower().startswith("translate this") and not _is_bad_translation(text, translated):
                    return translated
    except Exception as e:
        logger.debug(f"Groq translate exception: {e}")

    return text


# ── LLM VERSE EXTRACTION  (Groq — or the local LLM when role "verse" is local) ─
def extract_verse_with_llm(text, cancellation_check=None):
    global LLM_CALL_COUNT

    # Unchanged when the local LLM is off: no Groq key → nothing to do.
    if not _role_has_llm("verse", groq_client):
        return None

    # ── Anchor-match suppression ────────────────────────────────────────────
    # If the active sermon anchor is already set to this book+chapter, and the
    # text contains no explicit reference signal (no colon, no "chapter N verse N"),
    # skip LLM extraction entirely. The preacher is expounding a known passage,
    # not announcing a new one.  This prevents paraphrase-content false positives
    # where the LLM reverse-engineers a reference from verse text the preacher is
    # already explaining.
    _has_explicit_ref_signal = bool(
        re.search(r'[A-Za-z]\w*\s+\d{1,3}:\d{1,3}', text)  # colon notation
        or re.search(r'(?:chapter|chap|ch)\s+\d{1,3}\s+(?:verse|v)\s+\d{1,3}', text, re.IGNORECASE)  # spoken form
    )
    if current_book and current_chapter and not _has_explicit_ref_signal:
        # No explicit reference signal — the text is likely exposition/paraphrase
        logger.debug(
            f"🤖 LLM extraction SKIPPED (anchor-match suppression): "
            f"active anchor {current_book} {current_chapter} — no explicit ref signal in text"
        )
        return None

    context_hint = ""
    if current_book and current_chapter:
        # Bug ML-1 fix: include how far through the chapter the sermon has progressed.
        # Without this, the LLM has no memory of verse position and can jump back to
        # verse 1 (or any early verse) even when the sermon is near verse 17+.
        _hw_key   = f"{current_book} {current_chapter}"
        _hw_verse = _session_verse_high_water.get(_hw_key, 0)
        context_hint = (
            f"\nContext: The speaker is currently reading from "
            f"{current_book} chapter {current_chapter}."
        )
        if _hw_verse > 0:
            _floor = max(1, _hw_verse - 2)
            context_hint += (
                f" The sermon has already covered up to at least verse {_hw_verse} of this chapter. "
                f"Do NOT suggest any verse earlier than verse {_floor} unless the transcript "
                f"explicitly states the speaker is going back (e.g. 'let's return to verse 1', "
                f"'going back to the beginning'). Strongly prefer verses {_hw_verse} or later."
            )

    try:
        LLM_CALL_COUNT += 1
        response = _role_completion(
            "verse",
            cloud_client=groq_client, cloud_model=GROQ_VERSE_MODEL,
            messages=[{
                "role": "user",
                "content": (
                    f"You are a Bible reference detector for a live sermon. "
                    f"Your ONLY job is to detect when the SPEAKER EXPLICITLY NAMES or READS "
                    f"a Bible reference — NOT when the text merely resembles or paraphrases "
                    f"verse content.\n\n"
                    f"STRICT RULES:\n"
                    f"1. Return a reference ONLY if the speaker explicitly says a book name "
                    f"   followed by chapter and verse (e.g. 'Acts chapter 1 verse 8', 'Acts 1:8').\n"
                    f"2. If the text is a PARAPHRASE, EXPOSITION, or SERMON ILLUSTRATION "
                    f"   that happens to match verse content (e.g. 'you will be my witnesses' "
                    f"   or 'to the ends of the earth'), return NONE — this is NOT a citation.\n"
                    f"3. Return ONLY in format 'Book Chapter:Verse' (e.g., John 3:16).\n"
                    f"4. If no explicit reference is found, return exactly NONE.\n"
                    f"5. Respond with ONLY the reference or the word NONE — no explanation, "
                    f"   no punctuation, no extra words.{context_hint}\n\n"
                    f"Text: {text}"
                ),
            }],
            # Fast/local role: this is a short structured lookup, not a
            # conversation — low temperature for a deterministic answer, a
            # tight token cap since the only valid replies are "Book C:V" or
            # "NONE", and a restrained context window on the local dialect
            # (the prompt + transcript excerpt is short; no need for the
            # model's full trained context). Sourced from
            # LOCAL_LLM_ROLE_REQUEST_PARAMS so warmup can reproduce these
            # exact values and never trigger a reload on the first real call.
            **_local_completion_kwargs("verse"),
            cancellation_check=cancellation_check,
        )
        verse = response.choices[0].message.content.strip()
        if verse == "NONE":
            return None
        if re.match(r'^[1-3]?[A-Za-z ]{1,30}\d{1,3}:\d{1,3}$', verse):
            logger.info(f"🤖 LLM extracted: {verse}")
            return verse
        return None
    except LocalLLMSkipped as e:
        # Local LLM down + policy "skip" — no detection this cycle, no crash.
        logger.warning(f"⏭️ Verse LLM skipped: {e}")
        return None
    except Exception as e:
        logger.error(f"❌ LLM error: {e}")
        return None


# Tracks where full_sermon_transcript ended when the last verse was auto-advanced.
# The semantic check only sees words spoken AFTER this point, so old verse text
# that is still in the rolling window cannot immediately trigger the next verse.
_advance_transcript_offset: int = 0


def _mark_advance_offset():
    """Call this every time an auto-advance fires. Pins the current transcript length
    so the next Cerebras check only sees NEW words spoken after this moment."""
    global _advance_transcript_offset
    _advance_transcript_offset = len(full_sermon_transcript)


def _recent_transcript_excerpt(max_words: int = 30) -> str:
    """Return the last N words of the running transcript (full window — used by Layer 9 LLM)."""
    words = full_sermon_transcript.strip().split()
    if not words:
        return ""
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[-max_words:])


def _excerpt_since_last_advance(max_words: int = 40) -> str:
    """Return only the words spoken SINCE the last auto-advance.
    This prevents the previous verse's text from immediately triggering the next verse."""
    tail = full_sermon_transcript[_advance_transcript_offset:].strip()
    if not tail:
        return ""
    words = tail.split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[-max_words:])


def _llm_semantic_match(verse_text: str, transcript_excerpt: str, label: str = "") -> bool:
    """Use the shared Groq verse model (fallback: Cerebras) to check if transcript matches a verse.
    Bug 1: Groq has a separate quota from the outline generator (Cerebras), so routing semantic
    match here protects the Cerebras quota for the live outline loop."""
    # Bug 1: prefer Groq to keep Cerebras quota exclusively for the outline generator
    _client     = groq_client or cerebras_client
    _model      = GROQ_VERSE_MODEL if _client is groq_client else "llama3.1-8b"
    _client_tag = "Groq" if _client is groq_client else "Cerebras"
    # Semantic match belongs to the "verse" role — when that role is routed to the
    # local LLM it is served locally (with the same fallback/skip policy).
    verse_router = _cloud_router_for('verse')
    if verse_router:
        _client_tag = 'AI Auto verse route' if verse_router is _ai_auto_router else 'Free cloud verse route'
        if not verse_router.available('verse'):
            return False
    elif _local_llm_active_for("verse"):
        _client_tag = "LocalLLM"
    elif not _client:
        return False
    verse_text = (verse_text or "").strip()
    transcript_excerpt = (transcript_excerpt or "").strip()
    if not verse_text or not transcript_excerpt:
        return False
    logger.info(f"🧠 {_client_tag}{(' [' + label + ']') if label else ''}: checking '{transcript_excerpt[-60:]}' vs verse")
    prompt = (
        "You are helping a live Bible reading auto-advance system.\n"
        "A specific Bible verse is shown below. Below that are the ONLY words spoken aloud "
        "since this verse was last displayed on screen — no earlier transcript is included.\n\n"
        f"Bible verse to detect:\n{verse_text}\n\n"
        f"Words spoken since the last verse was shown:\n{transcript_excerpt}\n\n"
        "Question: Has the speaker substantially read or quoted this verse in the words above? "
        "Only say YES if the key content of this verse is clearly present in what was just spoken "
        "(paraphrasing or a different translation is fine, but the verse idea must actually appear "
        "— do NOT say YES just because a single common word like 'love' or 'God' is there).\n"
        "Answer with YES or NO only."
    )
    try:
        response = _role_completion(
            "verse",
            messages=[{"role": "user", "content": prompt}],
            cloud_client=_client, cloud_model=_model,
            # Same verse-role params as extract_verse_with_llm (see
            # LOCAL_LLM_ROLE_REQUEST_PARAMS) — a binary YES/NO answer needs far
            # fewer than 48 tokens, but using the ROLE's one canonical config
            # (rather than a call-specific max_tokens) is what lets warmup
            # reproduce production exactly and avoid a mid-service reload.
            **_local_completion_kwargs("verse"),
        )
        answer = response.choices[0].message.content.strip().upper()
        result = answer.startswith("YES")
        logger.info(f"🧠 {_client_tag}{(' [' + label + ']') if label else ''}: → {'YES ✅' if result else 'NO ❌'}")
        return result
    except LocalLLMSkipped as e:
        # No auto-advance this cycle. Returning False is exactly what the callers
        # already do on any LLM error, so nothing downstream changes.
        logger.warning(f"⏭️ Semantic match skipped: {e}")
        return False
    except Exception as e:
        logger.error(f"❌ Semantic match error ({_client_tag}): {e}")
        return False


def get_chrome_major_version() -> str | None:
    """Detect the major version of Google Chrome installed on the system."""
    if IS_WINDOWS:
        # 1. Try registry (fastest)
        try:
            import winreg
            # Check both HKLM and HKCU
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    key = winreg.OpenKey(root, r"Software\Google\Chrome\BLBeacon")
                    version, _ = winreg.QueryValueEx(key, "version")
                    winreg.CloseKey(key)
                    if version:
                        return str(version).split('.')[0]
                except Exception:
                    continue
        except Exception:
            pass
        # 2. Try default install paths
        paths = [
            os.path.join(os.environ.get("PROGRAMFILES", "C:\\Program Files"), "Google\\Chrome\\Application\\chrome.exe"),
            os.path.join(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)"), "Google\\Chrome\\Application\\chrome.exe"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google\\Chrome\\Application\\chrome.exe"),
        ]
        for path in paths:
            if os.path.exists(path):
                try:
                    # Use powershell to get file version
                    cmd = f'(Get-Item "{path}").VersionInfo.FileVersion'
                    output = subprocess.check_output(['powershell', '-command', cmd], stderr=subprocess.DEVNULL).decode().strip()
                    if output:
                        return output.split('.')[0]
                except Exception:
                    continue
    else: # macOS
        paths = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
        ]
        for path in paths:
            if os.path.exists(path):
                try:
                    output = subprocess.check_output([path, "--version"], stderr=subprocess.DEVNULL).decode().strip()
                    # Output: "Google Chrome 120.0.6099.129"
                    parts = output.split()
                    if len(parts) >= 3:
                        return parts[2].split('.')[0]
                except Exception:
                    continue
    return None

def get_chromedriver_major_version(path: str) -> str | None:
    """Detect the major version of a ChromeDriver binary."""
    try:
        # wdm structure often includes the version in the path: .../120.0.6099.109/chromedriver
        # But we verify by running the binary to be sure.
        output = subprocess.check_output([path, "--version"], stderr=subprocess.DEVNULL).decode().strip()
        # Output: "ChromeDriver 120.0.6099.109 (hash)"
        parts = output.split()
        if len(parts) >= 2:
            return parts[1].split('.')[0]
    except Exception:
        pass
    return None

def reconcile_chromedriver_cache():
    """
    Ensure the cached ChromeDriver matches the installed Chrome major version.
    Deletes mismatched folders to force webdriver_manager to re-download.
    """
    try:
        chrome_major = get_chrome_major_version()
        if not chrome_major:
            logger.warning("🔍 Google Chrome not found — skipping ChromeDriver version reconciliation.")
            return

        _wdm_root = os.path.join(os.path.expanduser("~"), ".wdm", "drivers", "chromedriver")
        if not os.path.exists(_wdm_root):
            return

        _exe_name = "chromedriver.exe" if IS_WINDOWS else "chromedriver"
        _cached_hits = _glob.glob(os.path.join(_wdm_root, "**", _exe_name), recursive=True)
        
        if not _cached_hits:
            return

        for hit in _cached_hits:
            driver_major = get_chromedriver_major_version(hit)
            if driver_major:
                if driver_major != chrome_major:
                    # wdm structure: .../chromedriver/<platform>/<version>/chromedriver
                    # We delete the versioned folder to force a re-download of that specific version.
                    version_folder = os.path.dirname(hit)
                    try:
                        logger.info(f"🧹 ChromeDriver {driver_major} does not match installed Chrome {chrome_major} — clearing cache and re-fetching")
                        shutil.rmtree(version_folder)
                    except Exception as e:
                        logger.debug(f"Could not clear cache folder {version_folder}: {e}")
                else:
                    logger.info(f"✅ ChromeDriver {driver_major} matches installed Chrome {chrome_major} — using cached driver")
    except Exception as e:
        logger.warning(f"⚠️ ChromeDriver reconciliation failed: {e}")

# ── VERSE CONTROLLER ──────────────────────────────────────────────────────────
class VerseController:
    def __init__(self):
        self.driver        = None
        self.box           = None
        self.btn           = None
        self.last_sent     = None
        self.last_time     = 0
        self.history       = {}
        self.pending_verse = None
        self.match_count   = 0
        self._send_lock    = threading.RLock()  # serializes presentation, clearing, and timer callbacks
        self._idle_clear_timer = None
        self.vv_version    = "unknown"         # detected VerseVIEW version (verseview10 / verseview11 / unknown)
        self.remote        = None              # VVRemoteControl facade (set during connect)
        self._confirm_pending = set()
        self._confirm_details = {}
        self._uncertain_sends = {}

    def connect(self):
        self.box = None
        self.btn = None
        self.connection_failure = 'browser'
        try:
            from selenium import webdriver
            from selenium.webdriver.chrome.service import Service
            from selenium.webdriver.common.by import By
            from selenium.webdriver.support.ui import WebDriverWait
            from selenium.webdriver.support import expected_conditions as EC
            from webdriver_manager.chrome import ChromeDriverManager

            logger.info(f"Connecting to VerseView at {REMOTE_URL}...")
            options = webdriver.ChromeOptions()
            options.add_argument("--headless=new")
            options.add_argument("--disable-gpu")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-sync")
            options.add_argument("--disable-background-networking")
            options.add_argument("--disable-default-apps")
            options.add_argument("--disable-extensions")
            options.add_argument("--disable-translate")
            options.add_argument("--metrics-recording-only")
            options.add_argument("--mute-audio")
            options.add_argument("--log-level=3")
            options.add_experimental_option("excludeSwitches", ["enable-logging"])
            options.add_argument("--window-size=800,600")

            # Bug 3: check the wdm cache directory directly before calling ChromeDriverManager.
            # ChromeDriverManager().install() always fires 2 remote HTTP calls to resolve the
            # matching driver version even if the binary is already cached.  By globbing the
            # cache ourselves we skip those network round-trips entirely when a driver exists.
            import glob as _glob
            _wdm_root    = os.path.join(os.path.expanduser("~"), ".wdm", "drivers", "chromedriver")
            _exe_name    = "chromedriver.exe" if IS_WINDOWS else "chromedriver"
            _cached_hits = _glob.glob(os.path.join(_wdm_root, "**", _exe_name), recursive=True)
            if _cached_hits:
                _driver_path = max(_cached_hits, key=os.path.getmtime)
                logger.info(f"ChromeDriver loaded from cache (no CDN check): {_driver_path}")
            else:
                _driver_path = ChromeDriverManager().install()
                logger.info(f"ChromeDriver freshly downloaded: {_driver_path}")
            self.driver = webdriver.Chrome(
                service=Service(_driver_path),
                options=options,
            )
            self.connection_failure = 'remote'
            self.driver.get(REMOTE_URL)
            wait     = WebDriverWait(self.driver, 15)

            # ── Version detection ──
            # Instantiate the version-aware remote-control facade and detect
            # V10 vs V11 from the page title.  This must run AFTER the page
            # loads but BEFORE we look up elements (IDs differ by version).
            try:
                from vv_remote_control import VVRemoteControl
                self.remote = VVRemoteControl(self.driver)
                self.vv_version = self.remote.detect_version()
            except Exception as _vd_exc:
                logger.warning(f"Version detection failed ({_vd_exc}) — proceeding with fallback IDs")
                self.vv_version = "unknown"

            # ── Locate Bible reference input ──
            # Primary: correct V10/V11 ID from the actual VerseVIEW DOM.
            # Fallback: legacy underscored ID used by older builds / test pages.
            self.connection_failure = 'controls'
            box = None
            for _box_id in ("remotebibleRefID", "remote_bibleRefID"):
                try:
                    box = wait.until(EC.presence_of_element_located((By.ID, _box_id)))
                    logger.info(f"Found Bible ref input: #{_box_id}")
                    break
                except Exception:
                    continue
            if not box:
                raise RuntimeError("Bible reference input unavailable")
            self.box = box

            # ── Locate PRESENT button ──
            # Primary: correct V10/V11 ID, then legacy ID, then text/onclick fallbacks.
            btn = None
            selectors = [
                (By.ID,    "remotebiblepresent"),
                (By.ID,    "remote_bible_present"),
                (By.XPATH, "//button[contains(normalize-space(text()),'PRESENT')]"),
                (By.XPATH, "//button[contains(normalize-space(text()),'Present')]"),
                (By.XPATH, "//button[contains(@onclick,'present')]"),
                (By.XPATH, "//input[@type='button'][contains(@value,'PRESENT')]"),
            ]
            for by, selector in selectors:
                try:
                    btn = self.driver.find_element(by, selector)
                    logger.info(f"Found PRESENT button: {selector}")
                    break
                except Exception:
                    continue

            if not btn:
                all_btns = self.driver.find_elements(By.TAG_NAME, "button")
                logger.error("Could not find PRESENT button.")
                for b in all_btns:
                    logger.error(f"  id={b.get_attribute('id')} text={b.text}")
                raise RuntimeError("PRESENT button unavailable")

            self.btn = btn
            self.connection_failure = ''
            logger.info(f"Connected to VerseView (headless mode) — version: {self.vv_version}")
            return True
        except Exception as e:
            logger.error(f"VerseView connection failed: {e}")
            if self.driver:
                try: self.driver.quit()  # type: ignore
                except Exception: pass
                self.driver = None
            self.box = None
            self.btn = None
            return False

    def close_presentation(self):
        with self._send_lock:
            self.cancel_idle_clear()
            if not self.driver:
                return
            try:
                from selenium.webdriver.common.by import By
                close_btn = self.driver.find_element(By.ID, "iconClose")
                close_btn.click()
                logger.info("🚫 Presentation cleared off the screen!")
            except Exception as e:
                logger.debug(f"Could not click close button (maybe already closed): {e}")

    def cancel_idle_clear(self):
        with self._send_lock:
            if self._idle_clear_timer:
                self._idle_clear_timer.cancel()
                self._idle_clear_timer = None

    def note_presented_verse(self):
        """Restart the optional clear timer only after a PRESENT click succeeds."""
        with self._send_lock:
            self.cancel_idle_clear()
            if not AUTO_CLEAR_VERSE_ENABLED:
                return
            def clear_if_current():
                with self._send_lock:
                    if self._idle_clear_timer is not timer or _shutdown_flag.is_set():
                        return
                    self.close_presentation()
            timer = threading.Timer(AUTO_CLEAR_VERSE_SECONDS, clear_if_current)
            timer.daemon = True
            self._idle_clear_timer = timer
            timer.start()

    def send_verse(self, ref, bypass_cooldown=False, confidence=1.0, source="UNKNOWN", stream=None, candidate_id=None, expected_epoch=None, approval_granted=False):
        with self._send_lock:
            global current_book, current_chapter, current_verse, verses_cited
            global _session_verse_high_water
            # Resolve which STT stream this detection came from (for dual-STT
            # source labelling). Falls back to the contextvar for synchronous
            # fast-path calls; threaded callers pass it explicitly.
            if stream is None:
                stream = _safe_stream_role()
            ref = _normalize_delivery_reference(ref)
            candidate_id = _delivery_candidate(ref, source, stream, candidate_id)
            if 'MANUAL' in str(source or '').upper() and onwards_active:
                _session_decision('onwards', 'CANCELLED', 'Manual presentation action cancelled continuation',
                                  candidate_id=candidate_id, ref=ref, source=source, stream=stream)
                _stop_onwards()

            def event(stage, outcome, reason, **context):
                _delivery_event(candidate_id, ref, source, stream, stage, outcome, reason,
                                adapter=self.vv_version, **context)

            if ref is None or _reject_verse_out_of_range(ref):
                event("validation", "INVALID", "Malformed or out-of-range reference")
                return False
            if expected_epoch is not None and expected_epoch != _delivery_epoch:
                event("operator", "CANCELLED", "Delivery mode changed while work was pending")
                return False
            if _shutdown_flag.is_set():
                event("controller", "CANCELLED", "Engine stopping")
                return False
            # Worship Mode is the master gate — detection ran and logged above, but
            # nothing gets sent to the display (Selenium / VerseView) while worship is active.
            if WORSHIP_MODE:
                global WORSHIP_SUPPRESSED_COUNT
                WORSHIP_SUPPRESSED_COUNT += 1
                logger.info(f"🎵 [WORSHIP MODE] Detected but suppressed: {ref}")
                event("worship", "SUPPRESSED", "Worship mode active", guard="WORSHIP_MODE",
                      suppression_count=WORSHIP_SUPPRESSED_COUNT)
                return False
            if DELIVERY_HOLD:
                event("operator", "CANCELLED", "Emergency delivery hold active")
                return False
            delivery_epoch = _delivery_epoch
            now = time.time()
            logger.debug(f"VerseController.send_verse: ref={ref}, bypass={bypass_cooldown}")

            # ── CHAPTER-ONLY REF: update context + chapter browser, do NOT present ──
            # When the speaker says "Matthew chapter 5" with no verse, we set context
            # so the chapter browser auto-reloads and the parser has the right book/chapter.
            # We do NOT send to Selenium — VerseView would default to verse 1 which is wrong.
            if ":" not in ref:
                _parts = ref.split()
                if len(_parts) >= 2:
                    # A chapter carries no verse evidence. In particular, shorthand
                    # misparsed as a chapter must never resume a remembered verse.
                    chapter_book = " ".join(_parts[:-1])
                    chapter_number = _parts[-1]
                    same_chapter = (current_book and current_chapter
                                    and current_book.casefold() == chapter_book.casefold()
                                    and current_chapter == chapter_number)
                    current_book = chapter_book
                    current_chapter = chapter_number
                    if not same_chapter:
                        current_verse = None
                    logger.info(f"📌 Chapter context set (no display): {current_book} {current_chapter}")
                    event("chapter_context", "SUPPRESSED", "Chapter-only reference updates context without display")
                    return False

            # ── MANUAL CONFIRMATION ──
            if confidence < CONFIDENCE_THRESHOLD and not bypass_cooldown:
                if (REQUIRE_MANUAL_CONFIRM or ASK_BEFORE_SENDING) and (CONFIRM_REQUEST_CALLBACK or CONFIRM_CALLBACK):
                    if ref in self._confirm_pending:
                        event("manual_confirm", "SUPPRESSED", "Confirmation already pending",
                              guard="REQUIRE_MANUAL_CONFIRM")
                        return False
                    self._confirm_pending.add(ref)
                    self._confirm_details[ref] = (candidate_id, source, stream)
                    event("manual_confirm", "MANUAL_CONFIRM_REQUIRED", "Confidence below threshold",
                          guard="CONFIDENCE_THRESHOLD", confidence=confidence,
                          threshold=CONFIDENCE_THRESHOLD)
                    def _ask_thread():
                        logger.info(
                            f"🤔 Holding for manual confirmation: {ref} "
                            f"(Confidence: {int(confidence*100)}%)"
                        )
                        try:
                            approved = (CONFIRM_REQUEST_CALLBACK(ref, confidence, candidate_id, source, stream)
                                        if CONFIRM_REQUEST_CALLBACK else CONFIRM_CALLBACK(ref, confidence))
                            with self._send_lock:
                                if ref not in self._confirm_pending:
                                    return  # cleanup already recorded cancellation
                            if approved:
                                if _shutdown_flag.is_set() or delivery_epoch != _delivery_epoch:
                                    event("manual_confirm", "CANCELLED", "Engine stopped or delivery mode changed before approval")
                                else:
                                    self.send_verse(ref, bypass_cooldown=True, confidence=1.0,
                                                    source=source, stream=stream, candidate_id=candidate_id, expected_epoch=delivery_epoch,
                                                    approval_granted=True)
                            else:
                                event("manual_confirm", "CANCELLED", "Operator rejected candidate")
                        except Exception as exc:
                            event("manual_confirm", "ERROR", "Confirmation callback failed",
                                  error_type=type(exc).__name__)
                        finally:
                            with self._send_lock:
                                self._confirm_pending.discard(ref)
                                self._confirm_details.pop(ref, None)
                    threading.Thread(target=_ask_thread, daemon=True).start()
                    return False
                else:
                    logger.warning(
                        f"⚠️ Blocked: {ref} (Confidence {int(confidence*100)}% "
                        f"< Threshold {int(CONFIDENCE_THRESHOLD*100)}%)"
                    )
                    event("confidence", "SUPPRESSED", "Confidence below threshold; confirmation unavailable or disabled",
                          guard="CONFIDENCE_THRESHOLD", confidence=confidence,
                          threshold=CONFIDENCE_THRESHOLD)
                    return False

            # ── VERIFICATION (hear twice) ──
            if REQUIRE_VERIFY and not bypass_cooldown:
                if self.pending_verse == ref:
                    self.match_count += 1
                else:
                    self.pending_verse = ref
                    self.match_count   = 1
                    logger.info(f"⏳ Verification pending for: {ref} (Heard once...)")
                    event("verification", "SUPPRESSED", "Awaiting second detection",
                          guard="REQUIRE_VERIFY", match_count=self.match_count)
                    return False
                if self.match_count < 2:
                    return False
                self.pending_verse = None
                self.match_count   = 0

            # Bug 2: dedup same book+chapter within 10 seconds (unless verse changed)
            global _last_presented_book_chapter, _last_presented_time
            parts = ref.split()
            if len(parts) >= 2:
                book_chapter_key = " ".join(parts[:-1])
                if ":" in parts[-1]:
                    book_chapter_key += " " + parts[-1].split(":")[0]
                else:
                    book_chapter_key += " " + parts[-1]
            
            manual_discord_action = source == 'DISCORD-MANUAL'
            if (not manual_discord_action and self.last_sent == ref and _last_presented_book_chapter == book_chapter_key and
                    (now - _last_presented_time) < 10):
                    logger.debug(f"Skipped duplicate chapter within 10s: {ref}")
                    event("dedup", "SUPPRESSED", "Previously accepted reference is within chapter cooldown",
                          guard="chapter_dedup", cooldown_remaining_s=10 - (now - _last_presented_time))
                    return False

            # ── COOLDOWNS ──
            uncertain_at = self._uncertain_sends.get(ref)
            if uncertain_at is not None and now - uncertain_at < max(20, DEDUP_WINDOW):
                event("dedup", "SUPPRESSED", "Previous PRESENT click failed with uncertain delivery",
                      guard="uncertain_command", cooldown_remaining_s=max(20, DEDUP_WINDOW) - (now - uncertain_at))
                return False
            # Explicit Discord operator actions may intentionally re-present or
            # backtrack to a verse already shown. Automatic sources keep both
            # exact-reference dedup windows; uncertain browser delivery remains
            # guarded for every source.
            if manual_discord_action:
                event("manual_repeat", "AUTHORIZED", "Explicit Discord command requested this presentation",
                      guard="manual_operator_action")
            if ref in self.history:
                elapsed = now - self.history[ref]
                if elapsed < 20 and not manual_discord_action:
                    logger.info(f"🔁 Suppressed duplicate: {ref} (within 20s window, {elapsed:.1f}s elapsed)")
                    event("dedup", "SUPPRESSED", "Previously accepted reference is within exact-reference cooldown",
                          guard="exact_reference_dedup", cooldown_remaining_s=20 - elapsed)
                    return False
            if ref in self.history and (now - self.history[ref]) < DEDUP_WINDOW and not manual_discord_action:
                logger.debug(f"Skipped duplicate: {ref}")
                event("dedup", "SUPPRESSED", "Previously accepted reference is within configured dedup window",
                      guard="DEDUP_WINDOW", cooldown_remaining_s=DEDUP_WINDOW - (now - self.history[ref]))
                return False
            if not bypass_cooldown and self.last_sent and (now - self.last_time) < COOLDOWN:
                logger.debug(f"Cooldown active: {ref}")
                event("cooldown", "SUPPRESSED", "Global delivery cooldown active",
                      guard="COOLDOWN", cooldown_remaining_s=COOLDOWN - (now - self.last_time))
                return False

            # Hold eligible automatic detections after the ordinary suppression
            # checks. Explicit operator sends remain direct.
            if ASK_BEFORE_SENDING and not approval_granted and source not in {'MANUAL', 'DESKTOP-MANUAL', 'DISCORD-MANUAL', 'WATCHER-MANUAL', 'WATCHER-SUGGESTION'}:
                if not CONFIRM_REQUEST_CALLBACK:
                    event('approval', 'SUPPRESSED', 'Approval is enabled but no reviewer is available')
                    return False
                if ref in self._confirm_pending:
                    event('approval', 'SUPPRESSED', 'Approval already pending')
                    return False
                self._confirm_pending.add(ref)
                event('approval', 'MANUAL_CONFIRM_REQUIRED', 'Waiting for approval before presentation')
                def ask_before_send():
                    try:
                        approved = CONFIRM_REQUEST_CALLBACK(ref, confidence, candidate_id, source, stream)
                        if approved and not _shutdown_flag.is_set() and delivery_epoch == _delivery_epoch:
                            self.send_verse(ref, bypass_cooldown=bypass_cooldown, confidence=confidence,
                                            source=source, stream=stream, candidate_id=candidate_id,
                                            expected_epoch=delivery_epoch, approval_granted=True)
                        else:
                            event('approval', 'CANCELLED', 'Operator declined or session changed')
                    except Exception:
                        event('approval', 'ERROR', 'Approval request failed')
                    finally:
                        with self._send_lock:
                            self._confirm_pending.discard(ref)
                threading.Thread(target=ask_before_send, daemon=True).start()
                return False

            # ── SEND ──
            click_attempted = False
            command_accepted = False
            try:
                if not self.driver:
                    if not self.connect():
                        event("controller", "DELIVERY_FAILED", "Controller connection failed",
                              controller_state="unavailable")
                        return False
                if self.box is None or self.btn is None:
                    event("controller", "DELIVERY_FAILED", "Reference input or PRESENT button unavailable",
                          controller_state="missing_controls")
                    return False

                # Dismiss any stale alert left open by a previous bad send (e.g. a
                # chapter-only ref that the website rejected with an alert dialog).
                # If we don't clear it first, the next execute_script throws
                # "unexpected alert open" and the real verse never gets through.
                try:
                    alert = self.driver.switch_to.alert
                    logger.warning("⚠️ Stale browser alert detected — dismissing before send")
                    alert.dismiss()
                except Exception:
                    pass  # No alert present — proceed normally

                event("browser_command", "DELIVERY_REQUESTED", "Setting reference and clicking PRESENT")
                self.driver.execute_script("arguments[0].value = arguments[1];", self.box, ref)
                if _shutdown_flag.is_set() or WORSHIP_MODE or DELIVERY_HOLD or delivery_epoch != _delivery_epoch:
                    event("operator", "CANCELLED", "Delivery mode changed before PRESENT; no click requested")
                    return False
                click_attempted = True
                self.driver.execute_script("arguments[0].click();", self.btn)
                command_accepted = True
                self.note_presented_verse()
                self._uncertain_sends.pop(ref, None)
                # Commit dedup state immediately after the command, before ancillary work.
                self.history[ref] = now
                self.last_sent = ref
                self.last_time = now
                _last_presented_book_chapter = book_chapter_key
                _last_presented_time = now
                event("browser_command", "COMMAND_ACCEPTED",
                      "Browser executed PRESENT click; visible presentation is unverified")
                if SCRIPTURE_READ_MODE:
                    scripture_read_advance_expected(int(ref.rsplit(":", 1)[1]))
                    _session_decision("scripture_read_lock", "PROGRESSED",
                                      "Accepted command advanced the reading pointer",
                                      candidate_id=candidate_id, ref=ref, source=source,
                                      stream=stream, expected_verse=_sr_expected_verse)
                # When two STT streams are running, announce the verse AND which
                # transcription it was detected from (e.g. Malayalam GCP vs
                # English AssemblyAI). Single-STT keeps the original one-line log.
                _src_desc = _describe_stream(stream) if DUAL_STT_ENABLED else ""
                logger.info(f"✅ COMMAND ACCEPTED: {ref}")
                if _src_desc:
                    logger.info(f"   🎙️ Detected from: {_src_desc}")
                _trigger_atem_keyer()

                _verse_history.append({
                    "ref": ref,
                    "time": _dt.datetime.now().strftime("%H:%M:%S"),
                    "layer": source,
                    "stream": _src_desc,
                })

                if ref not in verses_cited:
                    verses_cited.append(ref)

                send_to_discord(ref)

                parts = ref.split()
                if len(parts) >= 2:
                    global _sermon_anchor_book, _sermon_anchor_chapter, _sermon_anchor_verse
                    global _xref_anchor_book, _xref_anchor_chapter, _xref_anchor_verse, _xref_anchor_time
                    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time
                    old_book_chapter = f"{current_book} {current_chapter}" if current_book and current_chapter else None
                    new_book    = " ".join(parts[:-1])
                    if ":" in parts[-1]:
                        new_chapter, new_verse_str = parts[-1].split(":")
                    else:
                        new_chapter   = parts[-1]
                        new_verse_str = None

                    # ── Sermon-anchor vs cross-reference-anchor decision ──────────────
                    # A ref is treated as a cross-reference (not a sermon move) when:
                    #   • the sermon anchor is already established, AND
                    #   • the incoming ref is in a DIFFERENT book than the sermon anchor.
                    # In that case we park it as a temporary xref and do NOT overwrite
                    # current_book/chapter/verse so contextual "verse N" keeps resolving
                    # against the main sermon passage.
                    _is_xref = (
                        _sermon_anchor_book is not None
                        and new_book.lower() != _sermon_anchor_book.lower()
                    )
                    if _is_xref:
                        # A later accepted full cross-reference supersedes any
                        # older chapter-only navigation target. If it confirms
                        # the active explicit chapter itself, preserve that
                        # target so Scripture-Read and contextual verses stay
                        # on the chapter the operator just selected.
                        _confirms_explicit_chapter = (
                            _explicit_chapter_anchor_book is not None
                            and _explicit_chapter_anchor_chapter is not None
                            and new_book.casefold() == _explicit_chapter_anchor_book.casefold()
                            and str(new_chapter) == str(_explicit_chapter_anchor_chapter)
                        )
                        if not _confirms_explicit_chapter:
                            _explicit_chapter_anchor_book = None
                            _explicit_chapter_anchor_chapter = None
                            _explicit_chapter_anchor_time = 0.0
                        _xref_anchor_book    = new_book
                        _xref_anchor_chapter = new_chapter
                        _xref_anchor_verse   = new_verse_str
                        _xref_anchor_time    = time.time()
                        logger.info(
                            f"📎 XREF ANCHOR set: {new_book} {new_chapter}:{new_verse_str or '?'}  "
                            f"— sermon anchor stays: "
                            f"{_sermon_anchor_book} {_sermon_anchor_chapter}:{_sermon_anchor_verse or '?'}  "
                            f"— contextual 'verse N' will resolve against sermon anchor"
                        )
                        _session_decision("context", "UPDATED", "Accepted cross-reference anchor",
                                          candidate_id=candidate_id, ref=ref, source=source,
                                          stream=stream, anchor_book=new_book,
                                          anchor_chapter=new_chapter,
                                          anchor_verse=new_verse_str or "", context_changed=False)
                        # current_book/chapter/verse intentionally NOT updated — stays on sermon
                    else:
                        # Sermon is moving (same book, or first explicit ref ever)
                        current_book    = new_book
                        current_chapter = new_chapter
                        current_verse   = new_verse_str
                        _sermon_anchor_book    = new_book
                        _sermon_anchor_chapter = new_chapter
                        _sermon_anchor_verse   = new_verse_str
                        _explicit_chapter_anchor_book = None
                        _explicit_chapter_anchor_chapter = None
                        _explicit_chapter_anchor_time = 0.0
                        # Clear stale xref anchor — sermon itself moved
                        _xref_anchor_book    = None
                        _xref_anchor_chapter = None
                        _xref_anchor_verse   = None
                        _xref_anchor_time    = 0.0
                        logger.info(
                            f"📌 SERMON ANCHOR updated: "
                            f"{_sermon_anchor_book} {_sermon_anchor_chapter}:{_sermon_anchor_verse or '?'}"
                        )
                        _session_decision("context", "UPDATED", "Accepted sermon anchor",
                                          candidate_id=candidate_id, ref=ref, source=source,
                                          stream=stream, anchor_book=new_book,
                                          anchor_chapter=new_chapter,
                                          anchor_verse=new_verse_str or "", context_changed=True)

                # Bug 1: Reset range latch when passage changes
                    new_book_chapter = f"{current_book} {current_chapter}"
                    if old_book_chapter != new_book_chapter:
                        global _range_latch_active, _range_latch_ref
                        _range_latch_active = False
                        _range_latch_ref = None

                # Bug 4: Update high-water mark for the chapter whenever a verse-level ref is sent
                if ":" in ref:
                    _hwp = ref.split()
                    if len(_hwp) >= 2 and ":" in _hwp[-1]:
                        _chap_key   = " ".join(_hwp[:-1]) + " " + _hwp[-1].split(":")[0]
                        _verse_num  = int(_hwp[-1].split(":")[1])
                        if _verse_num > _session_verse_high_water.get(_chap_key, 0):
                            _session_verse_high_water[_chap_key] = _verse_num
                        # Bug ML-3 fix: always track last-presented verse position (not just
                        # the high-water). This lets contextual detection reject backward jumps
                        # even when the sermon re-reads a lower verse that was the chapter max.
                        global _last_presented_verse_num, _last_presented_verse_book_chap
                        _last_presented_verse_num       = _verse_num
                        _last_presented_verse_book_chap = _chap_key

                if len(self.history) > 20:
                    oldest = min(self.history.items(), key=lambda x: x[1])
                    del self.history[oldest[0]]

                try:
                    _on_verse_accepted(ref, source, stream, self)
                except Exception as onwards_exc:
                    _session_decision('onwards', 'ERROR', 'Could not initialize continuation monitor',
                                      candidate_id=candidate_id, ref=ref, source=source,
                                      stream=stream, error_type=type(onwards_exc).__name__)

                return True
            except Exception as e:
                if click_attempted and not command_accepted:
                    self._uncertain_sends[ref] = now
                    if len(self._uncertain_sends) > 20:
                        self._uncertain_sends.pop(min(self._uncertain_sends, key=self._uncertain_sends.get))
                event("post_command" if command_accepted else "browser_command",
                      "ERROR" if command_accepted else "DELIVERY_FAILED",
                      "Post-command bookkeeping failed" if command_accepted else "Browser command failed",
                      error_type=type(e).__name__, delivery_uncertain=click_attempted and not command_accepted)
                try:
                    self.driver.quit()
                except Exception:
                    pass
                self.driver = None
                return command_accepted

    def cleanup(self):
        with self._send_lock:
            self.cancel_idle_clear()
            for ref, (candidate_id, source, stream) in self._confirm_details.items():
                _delivery_event(candidate_id, ref, source, stream, "manual_confirm", "CANCELLED",
                                "Controller closed while awaiting operator confirmation")
            self._confirm_pending.clear()
            self._confirm_details.clear()
        if self.driver:
            try:
                self.driver.quit()
                logger.info("VerseView connection closed")
            except Exception:
                pass


# ── HYBRID VERSE DETECTOR ─────────────────────────────────────────────────────
ONWARDS_KEYWORDS = ["onwards", "onward", "and following", "and beyond", "and after"]

# Phrases that indicate "we're now in book X" — set context so next "Chapter N" uses this book
BOOK_CONTEXT_PHRASES = re.compile(
    r"(?:turn\s+(?:to|in)\s+(?:the\s+)?book\s+of"
    r"|open\s+(?:your\s+)?(?:bibles?\s+)?to\s+(?:the\s+)?book\s+of"
    r"|let'?s?\s+turn\s+(?:to|in)\s+(?:the\s+)?book\s+of"
    r"|i\s+want\s+to\s+take\s+you\s+to\s+(?:the\s+)?book\s+of"
    r"|we'?re?\s+going\s+to\s+(?:the\s+)?book\s+of"
    r"|we'?re?\s+reading\s+from\s+(?:the\s+)?book\s+of"
    r"|we'?re?\s+in\s+(?:the\s+)?book\s+of"
    r"|here\s+in\s+(?:the\s+)?book\s+of"
    r"|reading\s+in\s+(?:the\s+)?book\s+of"
    r"|(?:let'?s?\s+)?read\s+from\s+(?:the\s+)?book\s+of"
    r"|in\s+(?:the\s+)?book\s+of"
    r"|from\s+(?:the\s+)?book\s+of"
    r"|take\s+your\s+bibles?\s+to\s+(?:the\s+)?book\s+of"
    r"|(?:bring(?:ing)?|have)\s+(?:our|your\s+)?attention\s+(?:in|to)\s+(?:the\s+)?book\s+of"
    r"|attention\s+(?:in|to)\s+(?:the\s+)?book\s+of)\s+"
    r"([0-9a-z]+(?:\s+[0-9a-z]+){0,2})",
    re.IGNORECASE,
)


def _apply_book_context_if_mentioned(text: str) -> bool:
    """If text mentions 'book of X' or 'attention in the book of X', set current book and clear chapter/verse. Returns True if context was set."""
    global current_book, current_chapter, current_verse
    global _last_book_context_book, _last_book_context_hash, _last_book_context_time

    # Bug 3: Use the LAST match so accumulated text always reflects the most recent book
    all_matches = list(BOOK_CONTEXT_PHRASES.finditer(text))
    if not all_matches:
        return False
    m = all_matches[-1]

    # Bug 4: Guard casual/narrative references that precede the match
    pre_text = text[:m.start()]
    if _BOOK_CONTEXT_CASUAL_RE.search(pre_text[-80:] if len(pre_text) > 80 else pre_text):
        logger.debug(f"📖 Book context skipped (casual ref): '{m.group(1).strip()}'")
        return False

    raw  = m.group(1).strip()
    book = resolve_book_eng(raw)
    if not book:
        return False
    
    # Additional validation: ensure there's a reference structure nearby
    # (chapter, verse, number, or reference keyword)
    # Check both before and after the match
    context_window = text[max(0, m.start()-20):m.end()+50]
    has_reference = bool(
        re.search(r'\b(?:chapter|chap|ch|verse|verses)\b', context_window, re.IGNORECASE) or
        re.search(r'\d+', context_window) or
        ':' in context_window
    )
    
    # Issue 6: For explicit reading instructions, allow context setting without reference structure
    explicit_phrases = [
        r'\bturn\s+(?:to|in)\s+(?:the\s+)?book\s+of\b',
        r'\bopen\s+(?:your\s+)?(?:bibles?\s+)?to\s+(?:the\s+)?book\s+of\b',
        r'\blet\'?s?\s+turn\s+(?:to|in)\s+(?:the\s+)?book\s+of\b',
        r'\bi\s+want\s+to\s+take\s+you\s+to\s+(?:the\s+)?book\s+of\b',
        r'\bwe\'?re?\s+going\s+to\s+(?:the\s+)?book\s+of\b',
        r'\bwe\'?re?\s+reading\s+from\s+(?:the\s+)?book\s+of\b',
        r'\b(?:let\'?s?\s+)?read\s+from\s+(?:the\s+)?book\s+of\b',
        r'\b(?:bring(?:ing)?|have)\s+(?:our|your\s+)?attention\s+(?:in|to)\s+(?:the\s+)?book\s+of\b',
        r'\battention\s+(?:in|to)\s+(?:the\s+)?book\s+of\b'
    ]
    is_explicit_instruction = any(re.search(p, text, re.IGNORECASE) for p in explicit_phrases)
    
    if not has_reference and not is_explicit_instruction:
        # BUG 6: Log casual mentions as MENTION (no context change) instead of debug
        logger.info(f"\U0001f4d6 MENTION (no context change): '{book}'")
        return False

    # Bug 4: Dedup — skip silently if same book from same phrase hash
    import hashlib as _hashlib
    phrase_hash = _hashlib.md5(raw.lower().encode()).hexdigest()[:8]
    if book == _last_book_context_book and phrase_hash == _last_book_context_hash:
        return False

    _last_book_context_book = book
    _last_book_context_hash = phrase_hash
    _last_book_context_time = time.time()

    current_book    = book
    current_chapter = None
    current_verse   = None
    logger.info(f"📖 Book context set to: {book} (from '…book of {raw}…')")
    return True


def _chapter_parts(ref: str):
    """Return canonical book and chapter for either a chapter or full reference."""
    if not isinstance(ref, str):
        return None
    parts = ref.split()
    if len(parts) < 2:
        return None
    tail = parts[-1].split(':', 1)[0]
    if not tail.isdigit():
        return None
    return ' '.join(parts[:-1]), tail


def _chapter_pair_is_ambiguous(text: str, chapter: str) -> bool:
    normalized = normalize_numbers_only(text or '').lower()
    return bool(re.search(
        rf'\b(?:chapter|chap|ch|अध्याय)\s+{re.escape(str(chapter))}\s+'
        r'(?:and|or|to|through|thru|और|या)\s+\d{1,3}\b',
        normalized, re.IGNORECASE,
    ))


def _explicit_book_chapter(text: str, ref: str):
    """Return (book, chapter) only when speech explicitly names both and is valid."""
    parsed = _chapter_parts(ref)
    if not parsed:
        return None
    book, chapter = parsed
    try:
        max_chapter = BOOK_CHAPTER_COUNTS.get(book)
        if not max_chapter or not 1 <= int(chapter) <= max_chapter:
            return None
    except (TypeError, ValueError):
        return None
    normalized = normalize_numbers_only(text or '').lower()
    book_match = re.search(rf'(?<!\w){re.escape(book.lower())}(?!\w)', normalized)
    if not book_match:
        return None
    cue = re.search(rf'\b(?:chapter|chap|ch|अध्याय)\s+{re.escape(chapter)}\b', normalized)
    if not cue:
        return None
    if abs(book_match.start() - cue.start()) > 80:
        return None
    return book, chapter


def _record_explicit_chapter_context(book: str, chapter: str, text: str, stream=None):
    """Record a spoken chapter target separately from the sermon/xref anchors."""
    global _explicit_chapter_anchor_book, _explicit_chapter_anchor_chapter, _explicit_chapter_anchor_time
    _clear_split_range_pending('A new explicit chapter was selected')
    _explicit_chapter_anchor_book = book
    _explicit_chapter_anchor_chapter = chapter
    _explicit_chapter_anchor_time = time.time()
    _session_decision('context', 'UPDATED', 'Explicit spoken chapter selected for contextual verse requests',
                      ref=f'{book} {chapter}', source='PARSER', stream=stream or _safe_stream_role(),
                      evidence={'chapter_keyword': True, 'explicit_book': True})


def _dedup_blocked(text: str, reason: str) -> bool:
    """Return True (and record) the first time this BLOCKED event fires; suppress repeats for 30s."""
    import hashlib as _hl
    key = _hl.md5((text[:120] + "|" + reason).encode()).hexdigest()[:12]
    now = time.time()
    expired = [k for k, t in _blocked_context_hashes.items() if now - t > _BLOCKED_DEDUP_SECS]
    for k in expired:
        del _blocked_context_hashes[k]
    if key in _blocked_context_hashes:
        return False
    _blocked_context_hashes[key] = now
    return True


def _reject_verse_out_of_range(ref: str) -> bool:
    """Return True if the verse number in ref exceeds the known maximum for that
    specific book+chapter, or _MAX_VERSE_NUMBER (200) as a universal backstop.
    Logs a rejection line so it is visible in the log without presenting.

    Bug 2 fix: The simple '>200' check was not enough — it let through phantom
    verses like Isaiah 53:29 (Isaiah 53 has only 12 verses).  A per-chapter table
    covering every Bible chapter is included so out-of-range verse numbers are
    caught before they hit the display.
    """
    if ":" not in ref:
        return False
    try:
        verse_num = int(ref.rsplit(":", 1)[-1].split()[0])
        if verse_num > _MAX_VERSE_NUMBER:
            logger.info(f"🚫 REJECTED: verse number out of range ({ref})")
            return True
    except (ValueError, IndexError):
        return False

    # Per-chapter verse count table (Bug 2 fix).
    # Format: book_name_lower → [verses_in_ch1, verses_in_ch2, …]
    # Only books that have been involved in false-positive incidents need to be
    # listed; unlisted books fall back to the '>200' guard above.
    _CHAPTER_VERSE_COUNTS: dict[str, list[int]] = {
        # OT
        "genesis":       [31,25,24,26,32,22,24,22,29,32,32,20,18,24,21,16,27,33,38,18,34,24,20,67,34,35,46,22,35,43,55,32,20,31,29,43,36,30,23,23,57,38,34,34,28,34,31,22,33,26],
        "exodus":        [22,25,22,31,23,30,25,32,35,29,10,51,22,31,27,36,16,27,25,26,36,31,33,18,40,37,21,43,46,38,18,35,23,35,35,38,29,31,43,38],
        "leviticus":     [17,16,17,35,19,30,38,36,24,20,47,8,59,57,33,34,16,30,24,46,22,22,15,22,15,22,21,25,22,25,22,18,22,26],
        "numbers":       [54,34,51,49,31,27,89,26,23,36,35,16,33,45,41,50,13,32,22,29,35,41,30,25,18,65,23,31,40,16,54,42,56,29,34,13],
        "deuteronomy":   [46,37,29,49,33,25,26,20,29,22,32,32,18,29,23,22,20,22,21,20,23,30,25,22,19,19,26,68,29,20,30,52,29,12],
        "joshua":        [18,24,17,24,15,27,26,35,27,43,23,24,33,15,63,10,18,28,51,9,45,34,16,33],
        "judges":        [36,23,31,24,31,40,25,35,57,18,40,15,25,20,20,31,13,31,30,48,25],
        "ruth":          [22,23,18,22],
        "1 samuel":      [28,36,21,22,12,21,17,22,27,27,15,25,23,52,35,23,58,30,24,42,15,23,29,22,44,25,12,25,11,31,13],
        "2 samuel":      [27,32,39,12,25,23,29,18,13,19,27,31,39,33,37,23,29,33,43,26,22,51,39,25],
        "1 kings":       [53,46,28,34,18,38,51,66,28,29,43,33,34,31,34,34,24,46,21,43,29,53],
        "2 kings":       [18,25,27,44,27,33,20,29,37,36,21,21,25,29,38,20,41,37,37,21,26,20,37,20,30],
        "1 chronicles":  [54,55,24,43,26,81,40,40,44,14,47,40,14,17,29,43,27,17,19,8,30,19,32,31,31,32,34,21,30],
        "2 chronicles":  [17,18,17,22,14,42,22,18,31,19,23,16,22,15,19,14,19,34,11,37,20,12,21,27,28,23,9,27,36,27,21,33,25,33,27,23],
        "ezra":          [11,70,13,24,17,22,28,36,15,44],
        "nehemiah":      [11,20,32,23,19,19,73,18,38,39,36,47,31],
        "esther":        [22,23,15,17,14,14,10,17,32,3],
        "job":           [22,13,26,21,27,30,21,22,35,22,20,25,28,22,35,22,16,21,29,29,34,30,17,25,6,14,23,28,25,31,40,22,33,37,16,33,24,41,30,24,34,17],
        "psalms":        [6,12,8,8,12,10,17,9,20,18,7,8,6,7,5,11,15,50,14,9,13,31,6,10,22,12,14,9,11,12,24,11,22,22,28,12,40,22,13,17,13,11,5,26,17,11,9,14,20,23,19,9,6,7,23,13,11,11,17,12,8,12,11,10,13,20,7,35,36,5,24,20,28,23,10,12,20,72,13,19,16,8,18,12,13,17,7,18,52,17,16,15,5,23,11,13,12,9,9,5,8,28,22,35,45,48,43,13,31,7,10,10,9,8,18,19,2,29,176,7,8,9,4,8,5,6,5,6,8,8,3,18,3,3,21,26,9,8,24,14,10,8,12,15,21,10,20,14,9,6],
        "proverbs":      [33,22,35,27,23,35,27,36,18,32,31,28,25,35,33,33,28,24,29,30,31,29,35,34,28,28,27,28,27,33,31],
        "ecclesiastes":  [18,26,22,16,20,12,29,17,18,20,10,14],
        "song of solomon":[17,17,11,16,16,13,13,14],
        "isaiah":        [31,22,26,6,30,13,25,22,21,34,16,6,22,32,9,14,14,7,25,6,17,25,18,23,12,21,13,29,24,33,9,20,24,17,10,22,38,22,8,31,29,25,28,28,25,13,15,22,26,11,23,15,12,17,13,12,21,14,21,22,11,12,19,12,25,24],
        "jeremiah":      [19,37,25,31,31,30,34,22,26,25,23,17,27,22,21,21,27,23,15,18,14,30,40,10,38,24,22,17,32,24,40,44,26,22,19,32,20,28,18,16,18,22,13,30,5,28,7,47,39,46,64,34],
        "lamentations":  [22,22,66,22,22],
        "ezekiel":       [28,10,27,17,17,14,27,18,11,22,25,28,23,23,8,63,24,32,14,49,32,31,49,27,17,21,36,26,21,26,18,32,33,31,15,38,28,23,29,49,26,20,27,31,25,24,23,35],
        "daniel":        [21,49,30,37,31,28,28,27,27,21,45,13],
        "hosea":         [11,23,5,19,15,11,16,14,17,15,12,14,16,9],
        "joel":          [20,32,21],
        "amos":          [15,16,15,13,27,14,17,14,15],
        "obadiah":       [21],
        "jonah":         [17,10,10,11],
        "micah":         [16,13,12,13,15,16,20],
        "nahum":         [15,13,19],
        "habakkuk":      [17,20,19],
        "zephaniah":     [18,15,20],
        "haggai":        [15,23],
        "zechariah":     [21,13,10,14,11,15,14,23,17,12,17,14,9,21],
        "malachi":       [14,17,18,6],
        # NT
        "matthew":       [25,23,17,25,48,34,29,34,38,42,30,50,58,36,39,28,27,35,30,34,46,46,39,51,46,75,66,20],
        "mark":          [45,28,35,41,43,56,37,38,50,52,33,44,37,72,47,20],
        "luke":          [80,52,38,44,39,49,50,56,62,42,54,59,35,35,32,31,37,43,48,47,38,71,56,53],
        "john":          [51,25,36,54,47,71,53,59,41,42,57,50,38,31,27,33,26,40,42,31,25],
        "acts":          [26,47,26,37,42,15,60,40,43,48,30,25,52,28,41,40,34,28,41,38,40,30,35,27,27,32,44,31],
        "romans":        [32,29,31,25,21,23,25,39,33,21,36,21,14,23,33,27],
        "1 corinthians": [31,16,23,21,13,20,40,34,16,30,20,11,12,11,15,23,64,11,15,10],
        "2 corinthians": [24,17,18,18,21,18,16,24,15,18,33,21,14],
        "galatians":     [24,21,29,31,26,18],
        "ephesians":     [23,22,21,28,20,32],
        "philippians":   [30,18,19,16],
        "colossians":    [29,23,25,18],
        "1 thessalonians":[10,20,13,18,28],
        "2 thessalonians":[12,17,18],
        "1 timothy":     [20,15,16,16,25,21],
        "2 timothy":     [18,26,17,22],
        "titus":         [16,15,15],
        "philemon":      [25],
        "hebrews":       [14,18,19,16,14,20,28,13,28,39,40,29,25],
        "james":         [27,26,18,17,20],
        "1 peter":       [25,25,22,19,14],
        "2 peter":       [21,22,18],
        "1 john":        [10,29,24,21,21],
        "2 john":        [13],
        "3 john":        [15],
        "jude":          [25],
        "revelation":    [20,29,22,11,14,17,17,13,21,11,19,17,18,20,8,21,18,24,21,15,27,21],
    }

    # Canonicalize the ref's book name (handles "1 Corinthians", "Song of Solomon", etc.)
    try:
        ref_parts   = ref.split()
        # ref format: "Book Name chapter:verse"  e.g. "Acts 8:29" or "1 Corinthians 10:13"
        # The last element is "chapter:verse"; everything before is the book.
        book_key    = " ".join(ref_parts[:-1]).lower().strip()
        chap_str, verse_str = ref_parts[-1].split(":")
        chap_num    = int(chap_str)
        verse_num   = int(verse_str.split()[0])

        if str(BIBLE_TRANSLATION).lower() == "kjv":
            from bible_metadata import KJV_CHAPTER_SIZES
            _CHAPTER_VERSE_COUNTS = {**KJV_CHAPTER_SIZES, "psalms": KJV_CHAPTER_SIZES["psalm"]}
        counts = _CHAPTER_VERSE_COUNTS.get(book_key)
        if counts and 1 <= chap_num <= len(counts):
            max_verse = counts[chap_num - 1]
            if verse_num > max_verse:
                logger.info(
                    f"🚫 REJECTED: {ref} — chapter {chap_num} of {book_key.title()} "
                    f"only has {max_verse} verses (got v{verse_num})"
                )
                return True
    except (ValueError, IndexError, AttributeError):
        pass

    return False


def _is_range_not_verse(sentence: str, chap: str, verse: str) -> bool:
    """Bug Fix 3: Return True if the two numbers (chap, verse) represent a chapter
    range rather than a chapter:verse citation, so the fast-path does NOT present
    it as a verse.

    Two detection strategies are used:

    A) Digit-present path — the literal digits appear in the sentence and a range
       indicator word sits between them (handles English: "Daniel 1 through 6").

    B) Word-number path — the digits were produced by the parser normalising
       Malayalam/spoken number words (e.g. "ഒന്നു"→1, "ആറു"→6), so they may NOT
       appear literally in the raw sentence.  If ANY unambiguous range indicator is
       present AND both numbers are plausible chapter numbers (≤ 50), treat as range.
       (Verse numbers that large — e.g. Psalm 119:176 — would not appear in a normal
       chapter-range description.)"""
    # Strategy A: digit-literal check with range indicator between them
    for m_ch in re.finditer(rf'\b{re.escape(chap)}\b', sentence):
        cp = m_ch.end()
        for m_vs in re.finditer(rf'\b{re.escape(verse)}\b', sentence):
            vp = m_vs.start()
            if cp < vp:
                between = sentence[cp:vp]
                if _RANGE_INDICATOR_RE.search(between) or re.search(r'\s[-–]\s', between):
                    return True

    # Strategy B: spoken / Malayalam number-word path
    if _RANGE_INDICATOR_RE.search(sentence):
        try:
            if int(chap) <= 50 and int(verse) <= 50:
                return True
        except ValueError:
            pass

    return False

# ── Bug Fix 1: Book-count / money guard ─────────────────────────────────────
_BOOK_COUNT_RE = re.compile(
    r'\b(\d+)\s+(?:books?|episodes?|letters?|chapters?|times?|words?|'
    r'missionaries|journeys?|trips?|people|men|women|'
    r'dollars?|rupees?|cents?|paise?|\$|£|€|'
    r'percent|percentage|%|'
    r'members?|families|churches?|nations?|countries|'
    r'days?|weeks?|months?|years?|hours?|minutes?|'
    r'പുസ്തകങ്ങൾ|പുസ്തകം)',
    re.IGNORECASE
)

# Sentences that are clearly about money/offerings — a number here is NOT a verse
_MONEY_CONTEXT_RE = re.compile(
    r'\b(?:offer(?:ing)?s?|tithe|donation|collection|amount|'
    r'rupee|dollar|cent|paise|\$|£|€|'
    r'percent|percentage|%|'
    r'budget|fund|money|pay(?:ment)?|salary|'
    r'പ്രണ്ടിക്കൾ|കാണിക്ക|ദശാംശ)\b',
    re.IGNORECASE
)

def _is_book_count_number(text: str, num_str: str) -> bool:
    """Return True if num_str appears as a book-count or money quantity in text.
    e.g. 'the last three books' → '3' is a count, not a chapter number.
    e.g. '100 dollars offered' → '100' is money, not a verse."""
    for m in _BOOK_COUNT_RE.finditer(text):
        if m.group(1) == num_str:
            return True
    # If the sentence context is clearly about money/offerings, any large number is suspect
    if _MONEY_CONTEXT_RE.search(text):
        try:
            if int(num_str) >= 10:
                return True
        except ValueError:
            pass
    return False


# ── Bug Fix 2B: Ordinal-occasion guard ────────────────────────────────────────
_ORDINAL_OCCASION_RE = re.compile(
    r'\b(?:second|third|fourth|once\s+again|another)\s+(?:chance|time|opportunity|occasion)\b'
    r'|രണ്ടാമത്\s*(?:ഒരു\s+)?(?:അവസരം|തവണ)'
    r'|വീണ്ടും\s+(?:ഒരു\s+)?(?:അവസരം|തവണ)',
    re.IGNORECASE
)

def _strip_ordinal_occasions(text: str) -> str:
    """Remove 'second chance / third time / രണ്ടാമത് അവസരം' phrases from text
    before parsing so ordinals are not mistaken for chapter numbers."""
    return _ORDINAL_OCCASION_RE.sub(' ', text)


# ── Bug Fix 3B: John the Baptist guard ────────────────────────────────────────
def _is_john_the_baptist(text: str) -> bool:
    """Return True if 'John' in this text refers to John the Baptist, not the Gospel."""
    return bool(re.search(r'\bJohn\s+the\s+Baptist\b', text, re.IGNORECASE))


def _is_john_surname(text: str) -> bool:
    """Return True if 'John' in this text only appears as part of a 
    surname like Johnson, Johnston, Johnny — not as a standalone word."""
    # If "John" appears standalone (word boundary on both sides), it's legit
    if re.search(r'\bJohn\b', text, re.IGNORECASE):
        return False
    # "John" only appears embedded in a longer word (e.g. Johnson)
    if re.search(r'\bJohn\w+', text, re.IGNORECASE):
        return True
    return False


# ── Ambiguous-book-as-person guard ───────────────────────────────────────────
# Many Bible book names double as common personal names (John, Matthew, Mark,
# Luke, James, Ruth, Joel, Job, Amos, Jonah, Micah, Peter …).  Without an
# unambiguous chapter/verse signal these tokens must be treated as person or
# topic words, NOT as a book anchor or verse lookup trigger.

# Title/role words that can precede a person's name
_PERSON_TITLE_RE = re.compile(
    r'\b(?:'
    r'pastor|rev(?:erend)?|bishop|elder|deacon|minister|'
    r'apostle|prophet(?:ess)?|evangelist|preacher|teacher|'
    r'brother|bro|sister|sis|'
    r'dr|mr|mrs|ms|miss|mister|prof(?:essor)?|'
    r'saint|st'
    r')\b',
    re.IGNORECASE,
)

# Relational/descriptive suffixes that identify a person rather than a book
# e.g. "John the Baptist", "Joel the prophet", "Matthew the tax collector",
#       "Peter the apostle", "James the brother of the Lord"
_PERSON_SUFFIX_RE = re.compile(
    r'\b(?:'
    r'the\s+(?:baptist|prophet(?:ess)?|apostle|disciple|evangelist|elder|'
    r'tax\s+collector|zealot|son\s+of|brother\s+of|daughter\s+of|'
    r'king|priest|servant|scribe|pharisee|sadducee|'
    r'righteous|blessed|holy|great|good)'
    r'|(?:his|her|their|the)\s+(?:son|daughter|wife|mother|father|brother|sister|servant|disciple)'
    r'|said|spoke|answered|replied|wept|prayed|wrote|declared|preached'
    r'|\'s\s+(?:letter|gospel|epistle|vision|book|prophecy|account|narrative)'
    r')\b',
    re.IGNORECASE,
)

# Possessive/biographical patterns:  "John's mother",  "the ministry of Joel",
# "the book of Matthew" as narrative description (not an explicit reading command)
_PERSON_POSSESSIVE_RE = re.compile(
    r'\b(?:john|matthew|mark|luke|james|ruth|joel|job|amos|jonah|micah|peter|'
    r'jude|hosea|nahum|philemon|timothy|titus)\b'
    r'(?:\'s\b)',
    re.IGNORECASE,
)

# Dual-use tokens that require extra evidence before being treated as Bible books
_AMBIGUOUS_BOOK_TOKENS = frozenset({
    "john", "matthew", "mark", "luke", "james", "ruth",
    "joel", "job", "amos", "jonah", "micah", "peter",
    "jude", "hosea", "nahum", "philemon", "timothy", "titus",
})

# Evidence patterns that confirm a token IS being used as a Bible-book reference
# (chapter keyword, colon-verse notation, explicit reading command, or digit-after-name)
_BOOK_EVIDENCE_RE = re.compile(
    r'(?:'
    r'\b(?:chapter|chap|ch|verse|verses)\b'               # chapter/verse keyword
    r'|:\s*\d'                                             # colon-verse notation
    r'|\b(?:gospel|epistle|book|letter)\s+of\b'           # "gospel of John"
    r'|\b(?:open|turn|read(?:ing)?)\s+(?:your\s+)?bibles?' # reading command
    r'|\b(?:let[\'s]*\s+(?:now\s+)?read|I\s+will\s+read)'
    r')',
    re.IGNORECASE,
)


def _is_book_as_person(book_name: str, text: str) -> bool:
    """Return True if *book_name* appears in *text* as a person/topic reference
    rather than as a Bible-book anchor, making any verse lookup invalid.

    A token is treated as a person unless the text contains unambiguous
    book-reference evidence (chapter keyword, colon-verse, reading command,
    or a digit directly following the name).

    Rule priority (first match wins):
      1. A digit immediately follows the name  →  book reference (allow).
      2. A chapter/verse keyword or reading command is present  →  book reference (allow).
      3. A person-title prefix (Pastor John, Apostle Peter) is present  →  person (block).
      4. A person-suffix phrase (John the Baptist, Joel the prophet) is present  →  person (block).
      5. A possessive form (<name>'s) is present  →  person (block).
      6. Token is in _AMBIGUOUS_BOOK_TOKENS AND no book evidence → person (block).
    """
    if not book_name:
        return False
    token = book_name.strip().lower()
    if token not in _AMBIGUOUS_BOOK_TOKENS:
        return False  # unambiguous book name (e.g. Philippians, Revelation) — allow

    # Rule 1: digit immediately following the name → book reference
    if (re.search(rf'\b{re.escape(book_name)}\s+\d', text, re.IGNORECASE)
            or _has_malayalam_book_anchor(text, book_name, require_number=True)):
        return False

    # Rule 2: chapter/verse keyword or reading command present → book reference
    if re.search(rf'\b{re.escape(book_name)}\s+(?:chapter|chap|ch|verse|verses)\b', text, re.IGNORECASE):
        return False
    if re.search(rf'\b(?:book|gospel|epistle|letter)\s+of\s+{re.escape(book_name)}\b', text, re.IGNORECASE):
        return False
    if re.search(rf'\b(?:turn\s+to|open|read(?:ing)?)\s+(?:the\s+)?(?:book\s+of\s+)?{re.escape(book_name)}\s+(?:chapter|chap|ch|\d)', text, re.IGNORECASE):
        return False

    # Rule 3: person-title prefix preceding the name
    m_title = _PERSON_TITLE_RE.search(text)
    if m_title:
        # Title must appear at or before the book-name token
        m_name = re.search(rf'\b{re.escape(book_name)}\b', text, re.IGNORECASE)
        if m_name and m_title.start() <= m_name.start():
            logger.debug(
                f"🚫 PERSON-GUARD: '{book_name}' preceded by title '{m_title.group(0)}'"
                f" in '{text[:80]}'"
            )
            return True

    # Rule 4: person-suffix phrase following the name
    m_name = re.search(rf'\b{re.escape(book_name)}\b', text, re.IGNORECASE)
    if m_name:
        suffix_window = text[m_name.end():m_name.end() + 60]
        if _PERSON_SUFFIX_RE.search(suffix_window):
            logger.debug(
                f"🚫 PERSON-GUARD: '{book_name}' followed by person-suffix"
                f" in '{text[:80]}'"
            )
            return True

    # Rule 5: possessive form
    if _PERSON_POSSESSIVE_RE.search(text):
        logger.debug(
            f"🚫 PERSON-GUARD: possessive form of '{book_name}'"
            f" in '{text[:80]}'"
        )
        return True

    # Malayalam book aliases are not English tokens, so the English chapter /
    # verse wording checks above cannot recognize an explicit code-switched
    # reference. Require the exact book alias plus both structural cues and a
    # number before allowing the parser's full reference through this guard.
    if _has_malayalam_full_reference_evidence(text, book_name):
        return False

    # Rule 6: ambiguous token with no book evidence → default to person
    logger.debug(
        f"🚫 PERSON-GUARD (default): '{book_name}' in _AMBIGUOUS_BOOK_TOKENS"
        f" with no chapter/verse evidence in '{text[:80]}'"
    )
    return True


# ── Structural-impossibility check ───────────────────────────────────────────
# If the current anchor makes a parsed ref structurally impossible — e.g. the
# engine is at Matthew 28 and the parser returns Matthew 29 (which doesn't
# exist) — the ref is rejected outright.  No "nearby valid verse" substitution
# is attempted; silence is always preferable to a wrong presentation.

def _is_structurally_impossible(ref: str, text: str) -> bool:
    """Return True if *ref* is structurally impossible given what we know about
    the Bible's verse counts AND the current anchor context.

    This is a stronger form of _reject_verse_out_of_range:
      • _reject_verse_out_of_range checks only the ref itself (per-chapter table).
      • This function additionally checks whether the parsed chapter is plausible
        given the active anchor — e.g. a parser artefact producing Matthew 29
        when the active context is Matthew 28 (Matthew only has 28 chapters).

    Returns True (impossible) and logs the reason.  Returns False (plausible).
    No substitution is ever performed here; callers must drop the ref entirely.
    """
    if ":" not in ref:
        return False  # chapter-only refs are handled elsewhere
    try:
        ref_parts   = ref.split()
        book_key    = " ".join(ref_parts[:-1]).lower().strip()
        chap_str, verse_str = ref_parts[-1].split(":")
        chap_num    = int(chap_str)
        verse_num   = int(verse_str.split()[0])
    except (ValueError, IndexError):
        return False

    # Reuse the per-chapter table already defined in _reject_verse_out_of_range
    # (we access it inline to avoid code duplication)
    _CHAPTER_VERSE_COUNTS: dict = {
        "genesis":       [31,25,24,26,32,22,24,22,29,32,32,20,18,24,21,16,27,33,38,18,34,24,20,67,34,35,46,22,35,43,55,32,20,31,29,43,36,30,23,23,57,38,34,34,28,34,31,22,33,26],
        "job":           [22,13,26,21,27,30,21,22,35,22,20,25,28,22,35,22,16,21,29,29,34,30,17,25,6,14,23,28,25,31,40,22,33,37,16,33,24,41,30,24,34,17],
        "joel":          [20,32,21],
        "jonah":         [17,10,10,11],
        "matthew":       [25,23,17,25,48,34,29,34,38,42,30,50,58,36,39,28,27,35,30,34,46,46,39,51,46,75,66,20],
        "mark":          [45,28,35,41,43,56,37,38,50,52,33,44,37,72,47,20],
        "luke":          [80,52,38,44,39,49,50,56,62,42,54,59,35,35,32,31,37,43,48,47,38,71,56,53],
        "john":          [51,25,36,54,47,71,53,59,41,42,57,50,38,31,27,33,26,40,42,31,25],
        "acts":          [26,47,26,37,42,15,60,40,43,48,30,25,52,28,41,40,34,28,41,38,40,30,35,27,27,32,44,31],
        "romans":        [32,29,31,25,21,23,25,39,33,21,36,21,14,23,33,27],
        "revelation":    [20,29,22,11,14,17,17,13,21,11,19,17,18,20,8,21,18,24,21,15,27,21],
        "ruth":          [22,23,18,22],
        "hosea":         [11,23,5,19,15,11,16,14,17,15,12,14,16,9],
        "amos":          [15,16,15,13,27,14,17,14,15],
        "micah":         [16,13,12,13,15,16,20],
        "nahum":         [15,13,19],
        "philemon":      [25],
        "james":         [27,26,18,17,20],
        "1 peter":       [25,25,22,19,14],
        "2 peter":       [21,22,18],
        "1 john":        [10,29,24,21,21],
        "2 john":        [13],
        "3 john":        [15],
        "jude":          [25],
        "1 timothy":     [20,15,16,16,25,21],
        "2 timothy":     [18,26,17,22],
        "titus":         [16,15,15],
    }

    if str(BIBLE_TRANSLATION).lower() == "kjv":
        from bible_metadata import KJV_CHAPTER_SIZES
        _CHAPTER_VERSE_COUNTS = {**KJV_CHAPTER_SIZES, "psalms": KJV_CHAPTER_SIZES["psalm"]}
    counts = _CHAPTER_VERSE_COUNTS.get(book_key)

    # 1. Chapter exceeds total chapters for the book
    if counts and chap_num > len(counts):
        logger.info(
            f"🚫 STRUCTURALLY IMPOSSIBLE: {ref} — {book_key.title()} only has "
            f"{len(counts)} chapter(s) (got ch{chap_num}); dropping without substitution"
        )
        return True

    # 2. Verse exceeds the chapter's verse count
    if counts and 1 <= chap_num <= len(counts):
        max_v = counts[chap_num - 1]
        if verse_num > max_v:
            logger.info(
                f"🚫 STRUCTURALLY IMPOSSIBLE: {ref} — {book_key.title()} {chap_num} "
                f"only has {max_v} verses (got v{verse_num}); dropping without substitution"
            )
            return True

    # 3. Active anchor contradicts the parsed chapter (parser artefact)
    #    Only fire when: same book, explicit anchor, chapter clearly wrong,
    #    AND no chapter keyword in text (so "Matthew chapter 5" is never blocked).
    if (current_book and current_chapter and
            book_key == current_book.lower() and
            not re.search(r'\b(?:chapter|chap|ch)\b', text, re.IGNORECASE)):
        try:
            anchor_ch = int(current_chapter)
            # Block if the parsed chapter is more than 2 ahead of the anchor
            # with no forward-advance evidence, or simply non-existent for the book
            if counts and chap_num > len(counts):
                logger.info(
                    f"🚫 STRUCTURALLY IMPOSSIBLE (anchor): {ref} — anchor "
                    f"{current_book} {current_chapter}, parsed ch{chap_num} doesn't exist"
                )
                return True
        except ValueError:
            pass

    return False

def detect_verse_hybrid(text, controller, confidence=1.0, parser=None) -> bool:
    # NOTE: WORSHIP_MODE does NOT bail here — detection runs fully for debug logging.
    # The display gate is inside send_verse / VerseController.send_verse.
    global current_book, current_chapter, current_verse, _last_explicit_ref_time

    if not text or len(text.strip()) < 3:
        return False

    fixes = {
        r"\b(?:sam's|sams|sam)\b": "psalms",
        r"\bnayan\b":              "nine",
    }
    for pattern, replacement in fixes.items():
        text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)

    # Bug ML-2 fix: Sarvam STT (Malayalam) often emits English number words mid-transcript,
    # e.g. "verse Eight disobedient people" instead of "verse 8".
    # SPOKEN_NUMERAL_MODE handles Malayalam numeral words but not English ones.
    # Replace English cardinal/ordinal words with digits before any parser sees the text.
    if SPOKEN_NUMERAL_MODE and USE_SARVAM:
        _ML2_EN_NUMS = {
            "zero":"0","one":"1","two":"2","three":"3","four":"4","five":"5",
            "six":"6","seven":"7","eight":"8","nine":"9","ten":"10",
            "eleven":"11","twelve":"12","thirteen":"13","fourteen":"14",
            "fifteen":"15","sixteen":"16","seventeen":"17","eighteen":"18",
            "nineteen":"19","twenty":"20","twenty one":"21","twenty two":"22",
            "twenty three":"23","twenty four":"24","twenty five":"25",
            "twenty six":"26","twenty seven":"27","twenty eight":"28",
            "twenty nine":"29","thirty":"30",
            # ordinal forms that Sarvam/Deepgram sometimes emits
            "first":"1","second":"2","third":"3","fourth":"4","fifth":"5",
            "sixth":"6","seventh":"7","eighth":"8","ninth":"9","tenth":"10",
            "eleventh":"11","twelfth":"12","thirteenth":"13","fourteenth":"14",
            "fifteenth":"15","sixteenth":"16","seventeenth":"17","eighteenth":"18",
            "nineteenth":"19","twentieth":"20",
        }
        _ml2_re = re.compile(
            r'\b(' + '|'.join(re.escape(k) for k in sorted(_ML2_EN_NUMS, key=len, reverse=True)) + r')\b',
            re.IGNORECASE
        )
        text = _ml2_re.sub(lambda m: _ML2_EN_NUMS[m.group(1).lower()], text)

    def trigger_onwards_if_needed(ref_string, original_text):
        if any(kw in original_text.lower() for kw in ONWARDS_KEYWORDS):
            parts = ref_string.split()
            if ":" in parts[-1]:
                ch, vs = parts[-1].split(":")
                bk     = " ".join(parts[:-1])
                # Bug 1: Override with current context if parser resolved a different book/chapter
                if current_book and current_chapter:
                    if bk != current_book or ch != current_chapter:
                        logger.warning(
                            f"⚠️ ONWARDS context override: parser said {bk} {ch}:{vs}, "
                            f"but active context is {current_book} {current_chapter} — using context"
                        )
                        bk = current_book
                        ch = current_chapter
                _start_onwards(bk, ch, vs, controller=controller)

    try:
        _apply_book_context_if_mentioned(text)
        if check_verse_queue(text, controller):
            return True
        if _check_onwards_advance(text, controller):
            return True
        # If Verse Interrupt is on, we may be waiting for speaker to say the verse
        if VERSE_INTERRUPT_ENABLED and check_vtc(text, controller):
            return True

        num_norm = normalize_numbers_only(text)
        
        # Bug 2: Suppress compound numbers like "hundred and fifty" to prevent false positives
        # When a number is part of a compound (preceded by magnitude words), ignore it
        compound_pattern = re.compile(
            r'\b(?:hundred|thousand|million|billion)\s+and\s+(\d{1,3})\b',
            re.IGNORECASE
        )
        if compound_pattern.search(num_norm):
            # If we find a compound number, skip number extraction for this text
            logger.debug("Compound number detected - suppressing number extraction")
            num_norm = re.sub(r'\b\d{1,3}\b', '', num_norm)  # Remove all digits
        
        num_norm = re.sub(
            r'\b(20|30|40|50|60|70|80|90)\s+([1-9])\b',
            lambda m: str(int(m.group(1)) + int(m.group(2))),
            num_norm,
        )
        # Bug 6: "X and Y" → "X:Y" in num_norm so Layer 2+ can detect spoken chapter:verse
        num_norm = re.sub(r'\b(\d{1,3})\s+and\s+(\d{1,3})\b', r'\1:\2', num_norm)

        _active_parser = parser or PRIMARY_PARSER
        text_for_parser = _strip_ordinal_occasions(text)
        _preliminary_refs = _active_parser(text_for_parser)
        _has_full_reference_candidate = any(':' in str(ref) for ref in _preliminary_refs)
        _named_other_chapter = any(
            (_chapter_ref := _explicit_book_chapter(text, ref))
            and current_book and _chapter_ref[0].lower() != current_book.lower()
            for ref in _preliminary_refs
        )

        # Context helper — if we already know the book, allow "chapter 3" / "ch 3" to set
        # (or UPDATE) the chapter context.  Previously this only fired when current_chapter
        # was None, so a preacher saying "that's what happens in chapter 8" while the context
        # was still stuck on chapter 6 would never advance.
        # Bug 3 fix: run whenever current_book is set, regardless of whether current_chapter
        # already has a value.  A safety check prevents nonsensical backward jumps.
        if current_book and not _named_other_chapter and not _has_full_reference_candidate:
            m_ch = re.search(r'\b(?:chapter|chap|ch)\s+(\d{1,3})\b', num_norm.lower())
            if m_ch:
                proposed_chapter = m_ch.group(1)
                _chapter_limit = BOOK_CHAPTER_COUNTS.get(current_book)
                if not _chapter_limit or not 1 <= int(proposed_chapter) <= _chapter_limit:
                    _delivery_event(None, f"{current_book} {proposed_chapter}", "CONTEXT", _safe_stream_role(),
                                    "chapter_context", "SUPPRESSED", "Chapter is outside the book's valid range",
                                    guard="chapter_range")
                    proposed_chapter = None
                # Issue 1 fix: Reject a chapter that is suspiciously lower than the session
                # high-water mark for this book.  "chapter nine" in a Revelation 19 sermon
                # is almost always a mishear of "chapter nineteen" — don't let a low chapter
                # number silently clobber a chapter we've already progressed past.
                _best_hw_for_book = max(
                    (v for k, v in _session_verse_high_water.items()
                     if k.startswith(current_book + " ")),
                    default=0,
                )
                _best_hw_chapter = 0
                for k in _session_verse_high_water:
                    if k.startswith(current_book + " "):
                        try:
                            _best_hw_chapter = max(_best_hw_chapter, int(k.split()[-1]))
                        except ValueError:
                            pass
                if proposed_chapter is None:
                    pass
                elif _best_hw_chapter > 0 and int(proposed_chapter) < _best_hw_chapter - 2:
                    logger.warning(
                        f"⚠️ Chapter downgrade blocked: '{current_book} {proposed_chapter}' "
                        f"contradicts session high-water chapter {_best_hw_chapter} — "
                        f"likely mishear (e.g. 'nine' for 'nineteen')"
                    )
                elif current_chapter == proposed_chapter:
                    pass  # already set — no-op, avoid noisy log spam
                else:
                    old_ch = current_chapter
                    current_chapter = proposed_chapter
                    current_verse   = None
                    if old_ch is None:
                        logger.info(f"📌 Chapter context set: {current_book} {current_chapter}")
                    else:
                        logger.info(f"📌 Chapter context updated: {current_book} {old_ch} → {current_chapter} (narrative mention)")

        # Bug 5: Log and skip if text is purely a chapter/verse range description
        _range_desc = re.search(
            r'\b(?:chapters?|verses?)\s+\d+\s+(?:to|through|thru)\s+\d+\b',
            num_norm, re.IGNORECASE,
        )
        if _range_desc and not re.search(r'\b(?:verse|verses)\s+\d+\s*[:\-]', num_norm):
            # Bug 1: latch to prevent repeated RANGE_DETECTED on same passage
            global _range_latch_active, _range_latch_ref
            current_ref = f"{current_book} {current_chapter}" if current_book and current_chapter else None
            if _range_latch_active and _range_latch_ref == current_ref:
                # Already logged a range for this passage, skip
                pass
            else:
                logger.info(f"📋 RANGE_DETECTED (suppressed): {_range_desc.group()}")
                _range_latch_active = True
                _range_latch_ref = current_ref

        # Layer 0 — "Next Verse" command
        if current_book and current_chapter and current_verse:
            if re.search(r'\bnext\s+verse\b', text, re.IGNORECASE):
                # Do not fire if followed by an explicit number (e.g. "next verse fourteen")
                if not re.search(r'\bnext\s+verse\s+\d+\b', num_norm.lower(), re.IGNORECASE):
                    next_v = int(current_verse) + 1
                    ref = f"{current_book} {current_chapter}:{next_v}"
                    logger.info(f"🔍 NEXT VERSE: {ref} (100% Acc)")
                    deliver_verse(ref, controller, bypass_cooldown=True, confidence=1.0, source="NEXT VERSE")
                    trigger_onwards_if_needed(ref, text)
                    return True

        # BUG 5: Intercept multi-verse listings BEFORE Layer 1 parser
        # If there are 3+ numbers, no "chapter" keyword, and "verse" keyword is present
        # AND we have active book/chapter context -> force skip Layer 1 so Layer 2 handles it safely
        is_multi_verse_list = False
        if current_book and current_chapter:
            all_digits = re.findall(r'\b(\d{1,3})\b', num_norm)
            has_verse_kw = re.search(r'\b(?:verse|verses)\b', text, re.IGNORECASE)
            has_chap_kw  = re.search(r'\b(?:chapter|chap|ch)\b', text, re.IGNORECASE)
            if len(all_digits) >= 3 and has_verse_kw and not has_chap_kw:
                is_multi_verse_list = True

        # Bug Fix 2B: strip ordinal-occasion phrases before re-parsing
        refs = [] if is_multi_verse_list else _preliminary_refs
        if refs:
            verse      = refs[0]
            candidate_id = _delivery_candidate(
                verse, "PARSER", _safe_stream_role(),
                matched_evidence="validated_parser_reference",
                normalized_reference=verse,
            )
            blocked_reason = None
            is_blocked = False
            
            # BUG 3: Unconditional Revelation guard (blocks "revelation" in commentary)
            if "Revelation" in verse:
                _ml_chars  = sum(1 for c in text if '\u0D00' <= c <= '\u0D7F')
                _nospace    = len(text.replace(' ', ''))
                _is_ml_ctx  = _nospace > 0 and (_ml_chars / _nospace) > 0.40
                if _is_ml_ctx:
                    # Malayalam-dominant context — allow ONLY when "revelation" appears
                    # explicitly as an English word followed by a chapter number.
                    # This lets the preacher say "Revelation 13:8" in a Malayalam
                    # sermon without being blocked.  Generic transliteration noise
                    # ("വെളിപ്പാട്" etc.) will still be blocked.
                    _has_explicit_rev = bool(
                        re.search(r'\brevelation\s+\d+\b', text, re.IGNORECASE) or
                        re.search(r'\bbook\s+of\s+revelation\b', text, re.IGNORECASE)
                    )
                    if not _has_explicit_rev:
                        logger.debug(f"🚫 Revelation detection skipped: >40% Malayalam context in '{text[:60]}'")
                        is_blocked = True
                        blocked_reason = 'Revelation lacks explicit wording in Malayalam context'
                elif not re.search(r'\brevelation\b', text, re.IGNORECASE):
                    # "Revelation" does not appear as an isolated English word at all
                    if _dedup_blocked(text, "revelation"):
                        logger.info(f"\U0001f6ab BLOCKED: 'Revelation' not a standalone English word in '{text[:60]}'")
                    is_blocked = True
                    blocked_reason = 'Revelation is not a standalone book word'
                elif not (re.search(r'\bbook\s+of\s+revelation\b', text, re.IGNORECASE) or
                          re.search(r'\brevelation\s+(?:chapters?|chap|ch)\b', text, re.IGNORECASE) or
                          re.search(r'\brevelation\s+\d+\b', text, re.IGNORECASE)):
                    # Standalone "Revelation" without chapter/explicit phrasing
                    if _dedup_blocked(text, "revelation"):
                        logger.info(f"\U0001f6ab BLOCKED: 'Revelation' without chapter/explicit phrasing in '{text[:60]}'")
                    is_blocked = True
                    blocked_reason = 'Revelation lacks chapter or explicit book phrasing'

            # BUG 4: Unconditional Numbers guard (blocks bare numbers words mapped to book)
            if "Numbers " in verse:  # Note trailing space to only match the book "Numbers N"
                if not (re.search(r'\bNumbers\s+(?:chapter|chap|ch)\b', text, re.IGNORECASE) or
                        re.search(r'\bNumbers\s+\d+\b', text) or
                        re.search(r'\bbook\s+of\s+numbers\b', text, re.IGNORECASE)):
                    if _dedup_blocked(text, "numbers"):
                        logger.info(f"\U0001f6ab BLOCKED: 'Numbers' without chapter/explicit phrasing in '{text[:60]}'")
                    is_blocked = True
                    blocked_reason = 'Numbers lacks explicit book phrasing'

            # Bug 5: Require an explicit anchor — a book name, chapter/verse keyword, or colon.
            # A bare digit from casual speech ("one more thing", "three reasons") is not sufficient.
            has_ref_anchor = bool(
                re.search(r'\b(?:chapter|chap|ch|verse|verses)\b', text, re.IGNORECASE)
                or ':' in text
                or any(kw in text.lower() for kw in BOOK_KEYWORDS)
                or _has_malayalam_book_anchor(text, verse.rsplit(" ", 1)[0])
            )
            
            if not has_ref_anchor:
                # Issue 4 fix: a long utterance (≥8 words) with no anchor is still worth
                # sending to the LLM if we have active book context and a recent explicit
                # ref — it may be a near-verbatim verse quote (e.g. Psalm 19:14).
                # We skip the BLOCKED log and fall through to the LLM layer instead.
                _is_long_quote_candidate = (
                    len(text.split()) >= 8
                    and current_book
                    and current_chapter
                    and (time.time() - _last_explicit_ref_time) < _EXPLICIT_REF_EXPIRY
                )
                if not _is_long_quote_candidate:
                    if _dedup_blocked(text, "no-anchor"):
                        logger.info(f"\U0001f6ab BLOCKED: No book/chapter/verse anchor in '{text[:60]}'")
                    is_blocked = True
                    blocked_reason = 'No book, chapter or verse anchor'
            if not is_blocked:
                is_blocked = _reject_verse_out_of_range(verse)
                if is_blocked:
                    blocked_reason = "Reference is out of range"
            
            if not is_blocked:
                # Bug : Proper Name False Positive Guard (e.g. "Evangelist Daniel")
                person_prefixes = r"(?:pastor|evangelist|brother|bro|sister|sis|prophet|apostle|reverend|rev|bishop|dr|mr|mrs|mister|miss|ms|minister)"
                book_kw_pattern = '|'.join(re.escape(kw) for kw in sorted(BOOK_KEYWORDS, key=len, reverse=True))
                name_guard_re = re.compile(rf'\b{person_prefixes}\b(?:\s+[a-z\.]+){{0,3}}\s+({book_kw_pattern})\b', re.IGNORECASE)
                
                for m_person in name_guard_re.finditer(text):
                    book_kw_start = m_person.start(1)
                    book_kw_end = m_person.end(1)
                    text_without_name = text[:book_kw_start] + text[book_kw_end:]
                    
                    if verse not in _active_parser(text_without_name):
                        logger.info(f"🚫 BLOCKED Layer 1 False Positive: {verse} (Person Name Prefix: '{m_person.group(0).strip()}')")
                        is_blocked = True
                        blocked_reason = 'Book name is preceded by a person title'
                        break

            if not is_blocked:
                # Bug Fix 1: Block chapter refs where the chapter number is a book-count
                # e.g. "Deuteronomy...the last three books" → Deuteronomy 3 is wrong
                chap_token = verse.split()[-1].split(":")[0]
                if _is_book_count_number(text, chap_token):
                    logger.info(f"🚫 BLOCKED: {verse} — chapter number is a book-count in '{text[:60]}'")
                    is_blocked = True
                    blocked_reason = 'Chapter number is a book count'

            if not is_blocked:
                # Bug Fix 2A (extended): Verse-keyword takes priority over chapter interpretation.
                #
                # If the text contains an explicit verse keyword ("verse", "verses", Malayalam
                # equivalents) AND we have an active book+chapter anchor, the spoken number is
                # almost certainly a verse, not a chapter transition.  Block the Layer 1 result
                # and let Layer 2 resolve it as current_chapter:N.
                #
                # Two sub-cases are handled:
                #
                # Sub-case A — chapter-only ref (no colon in parsed result, e.g. "Daniel 8"):
                #   Block whenever verse keyword is present + same book, regardless of whether
                #   the parsed chapter number matches current_chapter.  The old guard
                #   `chap_token != current_chapter` missed the case where the chapter number
                #   equals the active chapter (speaker says "verse eight" in Daniel 8 context
                #   → parser returns "Daniel 8" → must still block so Layer 2 gives Daniel 8:8).
                #
                # Sub-case B — full ref with DIFFERENT chapter (colon present, e.g. "Daniel 2:8"
                #   when Daniel 12 is active):
                #   If the text has a verse keyword but NO chapter keyword ("chapter", "chap", "ch"),
                #   the parser likely grabbed a stale book+chapter from the text blob.  Block it so
                #   Layer 2 resolves the verse number against the active chapter instead.
                #   Explicit "Daniel chapter 8 verse 3" is protected by the has_chapter_kw guard.
                if current_book and current_chapter:
                    _has_verse_kw  = re.search(r'\b(?:verse|verses)\b|വാക്യ|വചന', text, re.IGNORECASE)
                    _has_chap_kw   = re.search(r'\b(?:chapter|chap|ch)\b', text, re.IGNORECASE)
                    _ref_book      = " ".join(verse.split()[:-1]).strip()
                    # strip verse part for both chapter-only and full refs
                    if ":" in verse:
                        _parts_v   = verse.split()
                        _ref_book  = " ".join(_parts_v[:-1]).strip()
                        _parsed_ch = _parts_v[-1].split(":")[0]
                    else:
                        _parsed_ch = verse.split()[-1]
                    _same_book = (_ref_book.lower() == (current_book or "").lower())

                    if _has_verse_kw and _same_book and not _has_chap_kw:
                        try:
                            _parsed_ch_int = int(_parsed_ch)
                            if ":" not in verse:
                                # Sub-case A: chapter-only ref + verse keyword → always block
                                logger.info(
                                    f"🚫 BLOCKED (2A-chap): {verse} — chapter-only ref with verse keyword; "
                                    f"anchor={current_book} {current_chapter} → Layer 2 will resolve verse"
                                )
                                is_blocked = True
                                blocked_reason = 'Chapter interpretation conflicts with spoken verse wording; deferring to contextual layer'
                            elif _parsed_ch != current_chapter and _parsed_ch_int <= 150:
                                # Sub-case B: full ref with different chapter + verse keyword → block
                                logger.info(
                                    f"🚫 BLOCKED (2A-full): {verse} — full ref chapter {_parsed_ch} differs "
                                    f"from anchor chapter {current_chapter}; verse keyword present but no "
                                    f"chapter keyword → Layer 2 will resolve verse in active chapter"
                                )
                                is_blocked = True
                                blocked_reason = 'Parsed chapter conflicts with active anchor; deferring to contextual layer'
                            else:
                                logger.debug(
                                    f"✅ ALLOWED (2A): {verse} — same chapter or chapter keyword present; "
                                    f"anchor={current_book} {current_chapter}"
                                )
                        except ValueError:
                            pass

            if not is_blocked:
                # Unified ambiguous-book-as-person guard (covers John, Matthew, Mark,
                # Luke, James, Ruth, Joel, Job, Amos, Jonah, Micah, Peter, Jude, …).
                # Replaces the old "John the Baptist" + "John gospel cue" pair with a
                # single call that applies the same logic to all dual-use name tokens.
                _ref_book_token = (_chapter_parts(verse) or (" ".join(verse.split()[:-1]), None))[0]
                # Take just the last word of the book name for single-word books
                _book_last_word = _ref_book_token.split()[-1] if _ref_book_token else ""
                if _is_book_as_person(_book_last_word, text):
                    if _dedup_blocked(text, f"person-guard-{_book_last_word.lower()}"):
                        logger.info(
                            f"🚫 BLOCKED (person-guard): '{verse}' — "
                            f"'{_book_last_word}' treated as person/topic name in '{text[:80]}'"
                        )
                    is_blocked = True
                    blocked_reason = 'Book name is a person or topic'

            if not is_blocked:
                # Structural-impossibility check — verse/chapter doesn't exist for this book.
                # Unlike _reject_verse_out_of_range (which already ran above), this also
                # considers anchor context and logs explicitly that NO substitution is made.
                if _is_structurally_impossible(verse, text):
                    is_blocked = True
                    blocked_reason = 'Reference is structurally impossible'

            if not is_blocked:
                chap_num = verse.split()[-1]
                blockers = [
                    "days", "weeks", "months", "years", "minutes", "hours",
                    "people", "men", "women", "points", "dollars",
                ]
                # Don't block legit "Book chapter N" just because "N days" appears nearby.
                is_explicit_chapter = bool(re.search(rf'\b(?:chapter|chap|ch)\s+{re.escape(chap_num)}\b', num_norm.lower()))
                if (not is_explicit_chapter) and any(re.search(rf'\b{chap_num}\s+{b}\b', num_norm) for b in blockers):
                    logger.info(f"🚫 BLOCKED Layer 1 False Positive: {verse} (Time/People phrase)")
                    is_blocked = True
                    blocked_reason = 'Number belongs to a time or people phrase'
            if not is_blocked:
                # Bug 1 fix: Narrative-reading guard — block a book-switch caused by a
                # third-person narrative phrase ("he was reading Isaiah 53").  Only apply
                # when the parsed ref is in a DIFFERENT book than the active context;
                # same-book refs are unaffected.
                if current_book:
                    _parsed_book = " ".join(verse.split()[:-1]) if ":" in verse else " ".join(verse.split()[:-1])
                    if _parsed_book.lower() != current_book.lower():
                        if _is_narrative_reading_context(text, _parsed_book):
                            logger.info(f"🚫 BLOCKED Layer 1 (narrative reading): '{verse}' — active context stays {current_book} {current_chapter}")
                            is_blocked = True
                            blocked_reason = 'Third-person narrative reading is not a passage switch'
            if is_blocked:
                _delivery_event(candidate_id, verse, "PARSER", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", blocked_reason, guard="false_positive_protection")
                # An invalid full reference is not a contextual verse request.
                # Reusing its number with the sermon anchor can present a different
                # passage (recorded Matthew 15:90 -> Psalm 44:90).
                if blocked_reason == "Reference is out of range" and ":" in verse:
                    return False
            if not is_blocked:
                if ':' not in verse:
                    _chapter_only = _chapter_parts(verse)
                    _chapter_limit = BOOK_CHAPTER_COUNTS.get(_chapter_only[0]) if _chapter_only else None
                    if (_chapter_only and
                            (not _chapter_limit or not 1 <= int(_chapter_only[1]) <= _chapter_limit)):
                        _delivery_event(candidate_id, verse, 'PARSER', _safe_stream_role(), 'parser_guard',
                                        'SUPPRESSED', "Chapter is outside the book's valid range",
                                        guard='chapter_range')
                        return False
                _explicit_chapter = _explicit_book_chapter(text, verse)
                if _explicit_chapter and _chapter_pair_is_ambiguous(text, _explicit_chapter[1]):
                    _delivery_event(candidate_id, verse, 'PARSER', _safe_stream_role(), 'parser_guard',
                                    'SUPPRESSED', 'Spoken chapter choices are ambiguous',
                                    guard='ambiguous_chapter_choices')
                    return False
                logger.info(f"🔍 PARSER: {verse} ({int(confidence*100)}% Acc)")
                accepted = deliver_verse(verse, controller, bypass_cooldown=False,
                                         confidence=confidence, source="PARSER", candidate_id=candidate_id)
                range_queued = check_and_queue_range(text, verse, controller) if accepted and ':' in verse else False
                if accepted and ':' in verse and not range_queued:
                    _remember_split_range_start({
                        'ref': verse, 'sentence': text, 'source': 'PARSER',
                        'stream': _safe_stream_role() or 'primary',
                    })
                if _explicit_chapter and ':' not in verse:
                    _record_explicit_chapter_context(*_explicit_chapter, text=text,
                                                     stream=_safe_stream_role())
                _last_explicit_ref_time = time.time()
                trigger_onwards_if_needed(verse, text)
                return True

        # Fix 12: Verse range → capture first verse ("verses 7 8 9" or "verse 7 to 9")
        m_range_first = re.search(
            r'\bverse[s]?\s+(\d{1,3})(?:\s+(?:to|through|thru|and)\s+\d+|(?:\s+\d+){1,4})',
            num_norm, re.IGNORECASE
        )
        if m_range_first and current_book and current_chapter:
            first_v = m_range_first.group(1)
            ref = f"{current_book} {current_chapter}:{first_v}"
            logger.info(f"\U0001f50d VERSE-RANGE-FIRST: {ref} (first verse of range)")
            deliver_verse(ref, controller, bypass_cooldown=False,
                          confidence=confidence, source="VERSE-RANGE-FIRST")
            return True

        # VERSE-OF-CHAPTER (e.g. "verse 13 of 25")
        m_vof = re.search(
            r'\bverse\s+(\d{1,3})\s+of\s+(?:chapter\s+)?(\d{1,3})\b',
            num_norm, re.IGNORECASE
        )
        if m_vof and current_book:
            verse_n = m_vof.group(1)
            chap_n = m_vof.group(2)
            ref = f"{current_book} {chap_n}:{verse_n}"
            logger.info(f"🔍 VERSE-OF-CHAPTER: {ref} (100% Acc)")
            _arbitrate_contextual_reference(
                ref, text, controller, source="VERSE-OF-CHAPTER",
                confidence=confidence, bypass_cooldown=False, queue_range=False,
            )
            return True

        # Layer 2 — contextual (number only, same book/chapter)
        # Use _get_contextual_anchor() so "verse N" prefers the sermon anchor
        # over any active cross-reference overlay.
        _ctx_book, _ctx_chapter, _ctx_verse = _get_contextual_anchor()
        if _ctx_book and _ctx_chapter:
            text_lower = num_norm.lower()
            ml_verse_cues = re.findall(r'വാക്യ\S*|വചന\S*|വേഴ്സ്', text, re.IGNORECASE)
            ml_jump = parse_verse_jump(text)
            if ml_verse_cues and ml_jump is not None and 1 <= ml_jump <= _MAX_VERSE_NUMBER:
                ref = f"{_ctx_book} {_ctx_chapter}:{ml_jump}"
                logger.info(f"🔍 MALAYALAM VERSE-JUMP: {ref} ({int(confidence*100)}% Acc)")
                _arbitrate_contextual_reference(
                    ref, text, controller, source="CONTEXTUAL-ML-JUMP",
                    confidence=confidence, bypass_cooldown=False,
                )
                return True
            # Issue 5: Check if multiple numbers appear in a short phrase
            all_numbers = re.findall(r'\b(\d{1,3})\b', num_norm)
            has_multiple_numbers = len(all_numbers) > 1
            
            # Bug 3: Prioritise explicit "verse N" keyword so the verse digit is never confused
            # with an earlier number in the blob (e.g. "number two" → "2" earlier in the text).
            m_vkw = re.search(r'\b(?:verse|verses)\s+(\d{1,3})\b', text_lower)
            
            # Issue 5: If multiple numbers, only allow with explicit verse keyword
            _READ_INTENT_CUE = re.search(
                r"\b(?:read|reading|let\s*['\u2019]?s\s+read|we\s+read|let\s+us\s+read)\b",
                text, re.IGNORECASE,
            )
            _read_intent_has_target = False
            if _READ_INTENT_CUE:
                _read_intent_text = normalize_numbers_only(text)
                _read_intent_tail = _read_intent_text[_READ_INTENT_CUE.end():]
                _read_intent_has_target = bool(re.match(
                    r"^\s*(?:(?:from|at)\s+)?(?:the\s+)?(?:verses?\s+)?"
                    r"\d{1,3}(?:\s*(?:and|to|through|[-–])\s*\d{1,3})?\b",
                    _read_intent_tail, re.IGNORECASE,
                ))
            if has_multiple_numbers and not m_vkw and not _read_intent_has_target:
                logger.debug(f"🚫 Multiple numbers without verse keyword - ignoring: '{text[:60]}'")
                return False
            
            if m_vkw:
                candidate = m_vkw.group(1)
                # Bug ML-3 fix: reject backward jumps > 5 verses unless the speaker
                # explicitly signals going back (e.g. "let's go back to verse 1").
                # This prevents the LLM/contextual path from jumping to Hosea 4:1
                # when the sermon has already progressed to verse 17+.
                _ctx_key = f"{_ctx_book} {_ctx_chapter}"
                _explicit_backward = bool(re.search(
                    r'\b(?:go(?:ing)?\s+back|let\s*[\'s]*\s*(?:go\s+)?back|return\s+to|'
                    r'back\s+to\s+verse|revisit|re-?read|again\s+from)\b',
                    text_lower))
                # ── Contextual-floor bypass checks ──
                _floor_bypass_reason = None
                if CONTEXT_FLOOR_EXPLICIT_BYPASS and _is_explicit_full_ref(text):
                    _floor_bypass_reason = "explicit full ref (book+chapter+verse) in transcript"
                # NOTE: The old CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS floor-lowering
                # branch has been removed.  Manual context events are now metadata
                # only; they open a quarantine (checked in deliver_verse) rather
                # than lowering the detection floor here.
                elif _sermon_anchor_book and _ctx_key == f"{_sermon_anchor_book} {_sermon_anchor_chapter}":
                    # ── Same-chapter sermon-anchor bypass (this fix) ──────────
                    # When the speaker uses clear verse wording ("verse ten",
                    # "look at verse nine") AND we have an active sermon anchor
                    # in this exact chapter, treat same-chapter backreferences as
                    # intentional.  The floor still blocks bare random numbers
                    # (bare-digit path below) — only the keyword path gets this.
                    _STRONG_VERSE_RE = re.compile(
                        r'\b(?:look\s+at\s+verse|read\s+verse|see\s+verse|'
                        r'at\s+verse|in\s+verse|the\s+verse|verse\s+says?|'
                        r'verse)\s+(?:\d|one|two|three|four|five|six|seven|eight|nine|ten|'
                        r'eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|'
                        r'eighteen|nineteen|twenty|thirty|forty|fifty)',
                        re.IGNORECASE,
                    )
                    # Search both raw text and num_norm so "verse nine" and "verse 9" both match
                    if _STRONG_VERSE_RE.search(text) or _STRONG_VERSE_RE.search(num_norm):
                        _floor_bypass_reason = (
                            f"explicit verse keyword + active sermon anchor "
                            f"({_sermon_anchor_book} {_sermon_anchor_chapter}) — "
                            f"same-chapter backreference allowed"
                        )
                if (not _explicit_backward
                        and _last_presented_verse_book_chap == _ctx_key
                        and _last_presented_verse_num > 0
                        and int(candidate) < _last_presented_verse_num - 5):
                    if _floor_bypass_reason:
                        logger.info(
                            f"✅ CONTEXTUAL FLOOR bypassed for {_ctx_book} {_ctx_chapter}:{candidate} "
                            f"— {_floor_bypass_reason} "
                            f"(anchor={_ctx_book} {_ctx_chapter}, "
                            f"candidate=v{candidate}, last_presented=v{_last_presented_verse_num})"
                        )
                    else:
                        logger.info(
                            f"🚫 CONTEXTUAL FLOOR (ML-3): {_ctx_book} {_ctx_chapter}:{candidate} "
                            f"rejected — too far back "
                            f"(anchor={_ctx_book} {_ctx_chapter}, "
                            f"candidate=v{candidate}, last_presented=v{_last_presented_verse_num}, "
                            f"floor=v{_last_presented_verse_num - 5}); "
                            f"no strong verse keyword or sermon-anchor match — floor enforced"
                        )
                        return False
                ref = f"{_ctx_book} {_ctx_chapter}:{candidate}"
                logger.info(f"🔍 CONTEXTUAL: {ref} ({int(confidence*100)}% Acc) "
                            f"[anchor={_ctx_book} {_ctx_chapter}, floor rule: "
                            f"{'bypassed: ' + _floor_bypass_reason if _floor_bypass_reason else 'passed normally'}]")
                _arbitrate_contextual_reference(
                    ref, text, controller, source="CONTEXTUAL",
                    confidence=confidence, bypass_cooldown=False,
                )
                return True
            
            # Fallback: bare digit — only for short utterances or other explicit patterns
            m = re.search(r'\b(\d+)\b', num_norm)
            if m:
                candidate = m.group(1)
                is_valid  = False
                # A number plus another word is ordinary speech as often as it
                # is a verse target ("two tablets", "two thousand"). Keep a
                # bare numeric jump limited to a single-number utterance; all
                # longer phrases need a verse/reading/navigation cue above.
                if len(text.split()) == 1:
                    is_valid = True
                elif re.search(r'\b(?:v|vs)\s+' + candidate + r'\b', text_lower):
                    is_valid = True
                elif re.search(r'\b' + re.escape(candidate) + r'\s*(?:st|nd|rd|th)?\s+verse\b', text_lower):
                    is_valid = True
                elif re.search(r'\b(?:back|return|going)\b', text_lower) and re.search(r'\bverse\b', text_lower):
                    is_valid = True
                elif any(kw in text_lower for kw in ["വാക്യം", "വചനം", "വചന", "वचन", "पद"]):
                    is_valid = True
                if is_valid:
                    # Bug ML-3 fix: apply the same backward-jump floor to bare-digit path.
                    # Bare digits are the most likely to produce spurious low verse numbers.
                    _ctx_key2 = f"{_ctx_book} {_ctx_chapter}"
                    _explicit_bwd2 = bool(re.search(
                        r'\b(?:go(?:ing)?\s+back|let\s*[\'s]*\s*(?:go\s+)?back|return\s+to|'
                        r'back\s+to\s+verse|revisit|re-?read|again\s+from)\b',
                        text_lower))
                    # ── Contextual-floor bypass checks (bare-digit path) ──
                    _floor_bypass_reason2 = None
                    if CONTEXT_FLOOR_EXPLICIT_BYPASS and _is_explicit_full_ref(text):
                        _floor_bypass_reason2 = "explicit full ref (book+chapter+verse) in transcript"
                    # NOTE: The old CONTEXT_FLOOR_MANUAL_CONTEXT_BYPASS branch
                    # has been removed from the bare-digit path.  Manual/system
                    # context events open a quarantine (checked in deliver_verse)
                    # and must not lower the backward-jump floor here — bare
                    # digits are the highest false-positive risk and need the
                    # strongest protection during a quarantine window.
                    if (not _explicit_bwd2
                            and _last_presented_verse_book_chap == _ctx_key2
                            and _last_presented_verse_num > 0
                            and int(candidate) < _last_presented_verse_num - 5):
                        if _floor_bypass_reason2:
                            logger.info(
                                f"✅ CONTEXTUAL FLOOR bypassed (bare) for {_ctx_book} {_ctx_chapter}:{candidate} "
                                f"— {_floor_bypass_reason2}"
                            )
                        else:
                            logger.info(
                                f"🚫 CONTEXTUAL FLOOR (ML-3 bare): {_ctx_book} {_ctx_chapter}:{candidate} "
                                f"rejected — too far back (last presented v{_last_presented_verse_num}); "
                                f"bare digits are the highest false-positive risk — floor enforced"
                            )
                            return False
                    ref = f"{_ctx_book} {_ctx_chapter}:{candidate}"
                    logger.info(f"🔍 CONTEXTUAL: {ref} ({int(confidence*100)}% Acc)")
                    deliver_verse(ref, controller, bypass_cooldown=False, confidence=confidence, source="CONTEXTUAL")
                    trigger_onwards_if_needed(ref, text)
                    check_and_queue_range(num_norm, ref, controller)
                    return True

        # Layer 3 — Hindi devanagari digits
        m_hi = re.search(r'([\u0966-\u096F]+)', text)
        if m_hi and _ctx_book and _ctx_chapter:
            ref = f"{_ctx_book} {_ctx_chapter}:{m_hi.group(1)}"
            logger.info(f"🔍 HINDI CTX: {ref} ({int(confidence*100)}% Acc)")
            deliver_verse(ref, controller, bypass_cooldown=False, confidence=confidence, source="CONTEXTUAL")
            trigger_onwards_if_needed(ref, text)
            return True

        # Layer 4 — Malayalam digits
        m_ml = re.search(r'([\u0D66-\u0D6F]+)', text)
        if m_ml and _ctx_book and _ctx_chapter:
            ref = f"{_ctx_book} {_ctx_chapter}:{m_ml.group(1)}"
            logger.info(f"🔍 MALAYALAM CTX: {ref} ({int(confidence*100)}% Acc)")
            deliver_verse(ref, controller, bypass_cooldown=False, confidence=confidence, source="CONTEXTUAL")
            trigger_onwards_if_needed(ref, text)
            return True

        # Layer 5 — sequential (next verse)
        if _ctx_book and _ctx_chapter and _ctx_verse:
            m_num = re.search(r'\b(\d{1,3})\b', num_norm)
            if m_num:
                candidate = m_num.group(1)
                try:
                    if int(candidate) == int(_ctx_verse) + 1:
                        # Issue 3 fix: don't fire sequential on quantity phrases like
                        # "ten minutes", "ten points", "ten seconds", etc.
                        # Scan 3 tokens after the matched number for blocker words.
                        _seq_after = num_norm[m_num.end():].strip().split()
                        _SEQ_BLOCKERS = {
                            "minutes", "minute", "seconds", "second", "hours", "hour",
                            "days", "day", "weeks", "week", "months", "month", "years", "year",
                            "points", "point", "reasons", "reason", "things", "thing",
                            "times", "people", "men", "women", "dollars", "percent",
                            "members", "steps", "ways", "items", "chapters", "churches",
                        }
                        _seq_nearby = {w.lower().rstrip(".,!?;:") for w in _seq_after[:3]}
                        _number_start, _number_end = m_num.span(1)
                        _seq_window = num_norm[max(0, _number_start - 32):min(len(num_norm), _number_end + 32)]
                        _navigation_evidence = bool(re.search(
                            rf'(?:\b(?:verse|verses|v)\s+{re.escape(candidate)}\b'
                            rf'|\b{re.escape(candidate)}\s+(?:verse|verses)\b'
                            rf'|\b(?:next|go\s+to|turn\s+to|read|move\s+to|look\s+at)\s+'
                            rf'(?:the\s+)?(?:verse\s+)?{re.escape(candidate)}\b)',
                            _seq_window, re.IGNORECASE))
                        if _seq_nearby & _SEQ_BLOCKERS:
                            logger.debug(
                                f"🚫 SEQUENTIAL suppressed: '{candidate}' followed by "
                                f"quantity word in '{text[:60]}'"
                            )
                        elif not _navigation_evidence:
                            _delivery_event(None, f"{_ctx_book} {_ctx_chapter}:{candidate}", "CONTEXT",
                                            _safe_stream_role(), "sequential_guard", "SUPPRESSED",
                                            "Next number lacks nearby verse navigation evidence",
                                            guard="sequential_navigation_evidence")
                        else:
                            ref = f"{_ctx_book} {_ctx_chapter}:{candidate}"
                            logger.info(f"🔍 SEQUENTIAL: {ref} ({int(confidence*100)}% Acc)")
                            deliver_verse(ref, controller, bypass_cooldown=False, confidence=confidence, source="SEQUENTIAL")
                            trigger_onwards_if_needed(ref, text)
                            return True
                except ValueError:
                    pass

        # Layer 5b — "read-intent" range/single verse without explicit verse keyword.
        # Catches "let's read four and five", "read from verse four", "reading three and four"
        # when we have chapter context but no current verse yet.
        # This fires BEFORE Layer 6 so the strict "no current_verse" guard there doesn't block it.
        _READ_INTENT_RE = re.compile(
            r"\b(?:read|reading|let\s*['\u2019]?s\s+read|we\s+read|let\s+us\s+read)\b",
            re.IGNORECASE,
        )
        if current_book and current_chapter and not current_verse:
            read_intent = _READ_INTENT_RE.search(text)
            if read_intent:
                num_norm_ri = normalize_numbers_only(text)
                # Bind the verse number to the reading instruction. Picking the
                # first number anywhere in accumulated speech let enumerations
                # such as "second thing ... from your mouth" become verse 2.
                read_tail = num_norm_ri[read_intent.end():]
                read_target = re.compile(
                    r"^\s*(?:(?:from|at)\s+)?(?:the\s+)?(?:verses?\s+)?"
                    r"(?P<start>\d{1,3})"
                    r"(?:\s*(?:and|to|through|[-–])\s*(?P<end>\d{1,3}))?\b",
                    re.IGNORECASE,
                ).search(read_tail)
                # Multi-verse: "read four and five" / "read three to seven"
                range_ri = read_target if read_target and read_target.group("end") else None
                if range_ri:
                    start_ri = int(range_ri.group("start"))
                    end_ri   = int(range_ri.group("end"))
                    if 1 <= start_ri < end_ri <= start_ri + 30:
                        ref_start = f"{current_book} {current_chapter}:{start_ri}"
                        logger.info(
                            f"🔍 READ-INTENT RANGE: {current_book} {current_chapter}:{start_ri}→{end_ri} "
                            f"({int(confidence*100)}% Acc)"
                        )
                        _arbitrate_contextual_reference(
                            ref_start, text, controller, source="READ-INTENT-RANGE",
                            confidence=confidence, bypass_cooldown=False,
                            queue_range=False, range_end=end_ri,
                        )
                        return True
                # Single verse: "let's read verse four" / "read from four"
                if read_target:
                    candidate_ri = read_target.group("start")
                    ref_ri = f"{current_book} {current_chapter}:{candidate_ri}"
                    logger.info(
                        f"🔍 READ-INTENT: {ref_ri} ({int(confidence*100)}% Acc)"
                    )
                    _arbitrate_contextual_reference(
                        ref_ri, text, controller, source="READ-INTENT",
                        confidence=confidence, bypass_cooldown=False,
                    )
                    return True

        # Layer 6 — range without explicit verse
        if current_book and current_chapter:
            range_m = RANGE_RE.search(num_norm)
            if range_m:
                start_v    = int(range_m.group("start"))
                end_v      = int(range_m.group("end"))
                text_after = num_norm[range_m.end():].strip()
                blockers   = [
                    "bibles", "dollars", "days", "weeks", "months", "years",
                    "minutes", "hours", "times", "people", "men", "women",
                    "students", "countries", "churches", "teams",
                ]
                # If we only have chapter context (no current_verse), be very strict.
                # "seven to twelve" when we just said "Daniel 1" is almost certainly chapters.
                # Only accept as verse range if "verse" or "v" is in the text near the range.
                is_explicit_v = bool(re.search(r'\b(?:verse|verses|v|vs)\b', num_norm.lower()))
                
                if not any(text_after.startswith(b) for b in blockers):
                    # If no verse is active, require "verse" keyword to avoid chapter-range confusion
                    if not current_verse and not is_explicit_v:
                        return False

                    if 1 <= start_v < end_v <= start_v + 30:
                        ref_start = f"{current_book} {current_chapter}:{start_v}"
                        logger.info(
                            f"🔍 RANGE: {current_book} {current_chapter}:{start_v}→{end_v} "
                            f"({int(confidence*100)}% Acc)"
                        )
                        deliver_verse(ref_start, controller, bypass_cooldown=False, confidence=confidence, source="RANGE")
                        queue_verse_range(current_book, current_chapter, start_v, end_v, controller)
                        trigger_onwards_if_needed(ref_start, text)
                        return True

        # Layer 8 — simple "Book chapter" pattern
        # Bug 3: require an explicit reference cue so casual words like "acts" don't fire
        m_simple = re.search(
            r'\b((?:[1-3]\s*)?(?:' + '|'.join(BOOK_KEYWORDS[:40]) + r'))\s+(\d{1,3})\b',
            text, re.IGNORECASE,
        )
        if m_simple:
            # Require that the match is preceded by a reference cue OR the raw text has a colon/digit
            pre_text   = text[:m_simple.start()].lower()
            post_digit = m_simple.group(2)  # the chapter number
            has_ref_cue = bool(re.search(
                r'\b(?:book of|chapter|chap|ch|turn to|open to|read|verse)\s*$', pre_text.strip()
            ))
            # Also accept if a digit directly follows (e.g. "Acts 13:2" has ":" in raw text)
            has_colon_verse = bool(re.search(
                rf'{re.escape(post_digit)}\s*[:v]\s*\d', text[m_simple.start():m_simple.end()+5], re.IGNORECASE
            ))
            if not has_ref_cue and not has_colon_verse:
                logger.debug(
                    f"🚫 BLOCKED Layer 8 False Positive (no ref cue): "
                    f"{m_simple.group(1).strip()} {post_digit}"
                )
            else:
                ref = f"{m_simple.group(1).strip().title()} {post_digit}"
                logger.info(f"🔍 SIMPLE: {ref} ({int(confidence*100)}% Acc)")
                deliver_verse(ref, controller, bypass_cooldown=False, confidence=confidence)
                trigger_onwards_if_needed(ref, text)
                return True

        # Layer 9 — LLM fallback (Groq only)
        if not LLM_ENABLED:
            _model_decision_event("SKIPPED", "LLM detection is disabled",
                                  input_chars=len(text), reason_code="llm_disabled")
            return False

        text_lower = text.lower()
        has_book   = any(kw in text_lower for kw in BOOK_KEYWORDS)
        has_number = bool(re.search(r'\d+', text)) or any(w in text_lower for w in NUMBER_WORDS)

        # Issue 4 fix: long verse-like text with active context gets one LLM attempt
        # even if it has no book keyword or number (e.g. "meditation of my heart be accepted").
        _is_verse_quote_candidate = (
            len(text.split()) >= 8
            and current_book
            and current_chapter
            and (time.time() - _last_explicit_ref_time) < _EXPLICIT_REF_EXPIRY
        )

        if not has_book and not has_number and not _is_verse_quote_candidate:
            _model_decision_event("SKIPPED", "No book, number, or recent verse-quote evidence",
                                  input_chars=len(text), has_book=False, has_number=False,
                                  verse_quote_candidate=False, reason_code="insufficient_reference_evidence")
            return False
        # Require BOTH a book name AND a number before burning an LLM call
        # (unless this is a verse-quote candidate)
        if not (has_book and has_number) and not _is_verse_quote_candidate:
            _model_decision_event("SKIPPED", "Book and number evidence were not both present",
                                  input_chars=len(text), has_book=bool(has_book),
                                  has_number=bool(has_number),
                                  verse_quote_candidate=bool(_is_verse_quote_candidate),
                                  reason_code="incomplete_reference_evidence")
            return False

        # Need at least 6 words so context is rich enough for LLM
        if len(text.split()) < 6:
            _model_decision_event("SKIPPED", "Input was shorter than the minimum model context",
                                  input_chars=len(text), word_count=len(text.split()),
                                  minimum_words=6, reason_code="short_context")
            return False

        # ── Paraphrase-content guard ──────────────────────────────────────────
        # If the active anchor is set and the text contains known verse-content
        # phrases (especially for a recently-displayed verse), skip LLM entirely.
        # This prevents the LLM from reverse-engineering a reference from
        # exposition text that merely resembles the verse being preached.
        _PARAPHRASE_PHRASES = [
            # Acts 1:8 family
            "you will be my witnesses", "you shall be my witnesses",
            "to the ends of the earth", "unto the uttermost part of the earth",
            "receive power when the holy spirit",
            # Common exposition patterns
            "jesus said", "the lord said", "god said",
            "in the beginning", "thus saith the lord",
        ]
        if current_book and current_chapter:
            text_lower_guard = text.lower()
            for phrase in _PARAPHRASE_PHRASES:
                if phrase in text_lower_guard:
                    # Only skip if there's NO explicit reference signal in the text
                    has_explicit = bool(
                        re.search(r'[A-Za-z]\w*\s+\d{1,3}:\d{1,3}', text)
                        or re.search(r'(?:chapter|chap|ch)\s+\d{1,3}\s+(?:verse|v)\s+\d{1,3}', text, re.IGNORECASE)
                    )
                    if not has_explicit:
                        _model_decision_event("SKIPPED", "Known paraphrase guard matched without explicit reference wording",
                                              input_chars=len(text), matched_guard="known_verse_paraphrase",
                                              reason_code="paraphrase_guard")
                        logger.debug(
                            f"🤖 LLM call BLOCKED (paraphrase-content guard): "
                            f"matched phrase '{phrase}' — no explicit ref signal in text"
                        )
                        return False
                    break  # explicit signal found, allow LLM to proceed

        global _llm_in_flight
        if _llm_in_flight:
            _model_decision_event("SKIPPED", "Another extraction request is already in flight",
                                  input_chars=len(text), reason_code="request_in_flight")
            return False  # let partial_context keep growing instead

        # Bug 5: Deduplication via MD5 hash + minimum transcript advancement threshold
        import hashlib as _hashlib
        global _llm_last_key, _llm_last_time, _llm_last_dispatch_len
        llm_hash = _hashlib.md5(text_lower.encode()).hexdigest()
        now_ts   = time.time()
        if _llm_last_key == llm_hash:
            _model_decision_event("SKIPPED", "Duplicate normalized context hash",
                                  input_chars=len(text), reason_code="duplicate_context")
            logger.warning("⚠️ Duplicate LLM call suppressed (same context hash).")
            return False
        # Require at least 30 new characters in the running transcript since last dispatch
        chars_added = len(full_sermon_transcript) - _llm_last_dispatch_len
        if chars_added < 30 and _llm_last_key is not None:
            _model_decision_event("SKIPPED", "Transcript had not advanced enough since the prior model dispatch",
                                  input_chars=len(text), chars_added=max(0, chars_added),
                                  minimum_new_chars=30, reason_code="insufficient_transcript_advance")
            logger.debug(f"LLM call skipped: only {chars_added} new chars since last dispatch (need 30)")
            return False
        if (now_ts - _llm_last_time) < 25:
            _model_decision_event("SKIPPED", "Model cooldown is active",
                                  input_chars=len(text), reason_code="model_cooldown")
            return False
        # Bug 3: Thematic-only hits (no book keyword in raw text) require a recent explicit ref
        if not has_book and (now_ts - _last_explicit_ref_time) > _EXPLICIT_REF_EXPIRY:
            _model_decision_event("SKIPPED", "Thematic candidate had no recent explicit reference",
                                  input_chars=len(text), reason_code="stale_thematic_context")
            logger.debug(f"LLM thematic hit suppressed: no explicit ref in last {int(_EXPLICIT_REF_EXPIRY)}s")
            return False
        _llm_last_key          = llm_hash
        _llm_last_time         = now_ts
        _llm_last_dispatch_len = len(full_sermon_transcript)

        logger.info("📞 LLM extraction dispatch (input_chars=%d)", len(text))
        _llm_decision_id = uuid.uuid4().hex[:12]
        _model_decision_event("DISPATCHED", "Reference extraction request dispatched",
                              stream=_safe_stream_role(), decision_id=_llm_decision_id,
                              input_chars=len(text), has_book=bool(has_book),
                              has_number=bool(has_number),
                              verse_quote_candidate=bool(_is_verse_quote_candidate))
        _llm_in_flight = True

        # Capture the stream role NOW, on the stream task's context, so the
        # threaded llm_task below can attribute the detection to the right STT
        # stream (a worker thread's fresh context would otherwise read None).
        _llm_stream = _safe_stream_role()
        _llm_epoch = _delivery_epoch
        _llm_transcript_id = ACTIVE_TRANSCRIPT_ID.get()

        def llm_task():
            global _llm_in_flight, _last_explicit_ref_time
            transcript_token = ACTIVE_TRANSCRIPT_ID.set(_llm_transcript_id)
            try:
                verse = extract_verse_with_llm(
                    text, cancellation_check=lambda: (_shutdown_flag.is_set() or _llm_epoch != _delivery_epoch))
                if verse:
                    candidate_id = _delivery_candidate(verse, "LLM", _llm_stream)
                    _model_decision_event("RESULT", "Model returned a normalized reference candidate",
                                          stream=_llm_stream, decision_id=candidate_id,
                                          normalized_reference=verse)
                    if _shutdown_flag.is_set() or _llm_epoch != _delivery_epoch:
                        _delivery_event(candidate_id, verse, "LLM", _llm_stream, "operator", "CANCELLED", "Delivery mode changed while model request was in flight")
                        return
                    # Bug 5 fix (refined): Suppress LLM verses that are genuinely stale —
                    # i.e. the sermon has moved well past them AND they are not a valid
                    # backreference within the *current* sermon passage.
                    #
                    # Original behaviour: suppress whenever high-water > detected verse.
                    # Problem: that incorrectly dropped valid same-sermon-chapter revisits
                    # (e.g. preacher at Daniel 12:12 re-emphasises Daniel 12:2).
                    #
                    # Refined rule:
                    #   SUPPRESS  — high-water is ahead AND the detected book+chapter does
                    #               NOT match the active sermon anchor (i.e. it is from an
                    #               older/unrelated passage, not the current one).
                    #   ACCEPT    — same book+chapter as the sermon anchor (backreference or
                    #               repeated emphasis within the active passage is intentional).
                    _suppress_stale_llm = False
                    if ":" in verse:
                        try:
                            _llm_parts   = verse.rsplit(":", 1)
                            _llm_book_ch = _llm_parts[0].strip()   # e.g. "Daniel 12"
                            _llm_v_num   = int(_llm_parts[1].split()[0])
                            _hw_key      = _llm_book_ch             # same key as _session_verse_high_water
                            _hw_verse    = _session_verse_high_water.get(_hw_key, 0)

                            # Active sermon anchor key, e.g. "Daniel 12"
                            _sa_key = (
                                f"{_sermon_anchor_book} {_sermon_anchor_chapter}"
                                if _sermon_anchor_book and _sermon_anchor_chapter
                                else None
                            )
                            _is_same_sermon_passage = (
                                _sa_key is not None
                                and _llm_book_ch.lower() == _sa_key.lower()
                            )

                            if _hw_verse > _llm_v_num:
                                if _is_same_sermon_passage:
                                    # Backreference within the active sermon chapter — the
                                    # preacher is revisiting or re-emphasising an earlier verse.
                                    # Accept it; do NOT set _suppress_stale_llm.
                                    logger.info(
                                        f"✅ LLM stale-check BYPASSED (same sermon passage): {verse} "
                                        f"| active_sermon={_sa_key} "
                                        f"| hw={_hw_verse} | extracted_v={_llm_v_num} "
                                        f"| decision=ACCEPTED "
                                        f"| reason=same-chapter backreference within active passage"
                                    )
                                else:
                                    # Genuinely stale: belongs to an earlier / unrelated section.
                                    logger.info(
                                        f"🔕 LLM result suppressed (stale): {verse} "
                                        f"| active_sermon={_sa_key or 'none'} "
                                        f"| hw={_hw_verse} | extracted_v={_llm_v_num} "
                                        f"| decision=SUPPRESSED "
                                        f"| reason=sermon has moved past this verse in a different passage"
                                    )
                                    _suppress_stale_llm = True
                            else:
                                logger.debug(
                                    f"✅ LLM stale-check passed (verse not behind hw): {verse} "
                                    f"| active_sermon={_sa_key or 'none'} "
                                    f"| hw={_hw_verse} | extracted_v={_llm_v_num} "
                                    f"| decision=ACCEPTED"
                                )
                        except (ValueError, IndexError, AttributeError):
                            pass
                    if _suppress_stale_llm:
                        _delivery_event(candidate_id, verse, "LLM", _llm_stream, "anchor", "SUPPRESSED",
                                        "Sermon moved past candidate in a different passage", guard="stale_llm_anchor")
                    if not _suppress_stale_llm:
                        _last_explicit_ref_time = time.time()
                        deliver_verse(verse, controller, bypass_cooldown=False, confidence=confidence, source="LLM", stream=_llm_stream, candidate_id=candidate_id, expected_epoch=_llm_epoch)
                        trigger_onwards_if_needed(verse, text)
                        check_and_queue_range(text, verse, controller)
                else:
                    _model_decision_event("NO_REFERENCE", "Model completed without an accepted reference",
                                          stream=_llm_stream, decision_id=_llm_decision_id,
                                          input_chars=len(text))
            except Exception as exc:
                _model_decision_event("ERROR", "LLM detection worker failed",
                                      stream=_llm_stream, decision_id=_llm_decision_id,
                                      error_type=type(exc).__name__)
            finally:
                ACTIVE_TRANSCRIPT_ID.reset(transcript_token)
                _llm_in_flight = False

        threading.Thread(target=llm_task, daemon=True).start()
        # Return False — partial_context keeps accumulating until a verse is confirmed
        return False


    except Exception as e:
        logger.error(f"Parse error: {e}")
        return False


# ── SENTENCE SPLITTER ─────────────────────────────────────────────────────────
_CLAUSE_SPLIT_RE = re.compile(r'(?<=[.!?।])\s+') 


def _is_explicit_full_ref(text: str) -> bool:
    """Return True when *text* contains a fully explicit book + chapter + verse
    reference that should bypass the contextual floor.

    Accepts all of:
      • Colon notation          — "Daniel 11:5", "Acts 9:15"
      • Spoken chapter+verse    — "Daniel chapter 11 verse 5"
      • Numbered-book variants  — "1 Corinthians 13:4", "2 Kings chapter 2 verse 11"

    Does NOT match bare "verse 5" or bare chapter-only refs like "Daniel 11"
    because those are inferred / contextual and the floor should still apply.
    """
    # Fast path: colon notation with a word before it (book name present)
    if re.search(r'[A-Za-z]\w*\s+\d{1,3}:\d{1,3}', text):
        return True
    # Spoken form: book ... chapter N ... verse N
    if re.search(
        r'[A-Za-z]\w*\s+(?:chapter|chap|ch)\s+\d{1,3}\s+(?:verse|v)\s+\d{1,3}',
        text, re.IGNORECASE
    ):
        return True
    # Numbered-book colon form: "1 Kings 2:3"
    if re.search(r'[1-3]\s+[A-Za-z]\w*\s+\d{1,3}:\d{1,3}', text):
        return True
    # Numbered-book spoken form: "1 Kings chapter 2 verse 3"
    if re.search(
        r'[1-3]\s+[A-Za-z]\w*\s+(?:chapter|chap|ch)\s+\d{1,3}\s+(?:verse|v)\s+\d{1,3}',
        text, re.IGNORECASE
    ):
        return True
    return False


def _has_ambiguous_verse_alternative(text: str) -> bool:
    normalized = normalize_numbers_only(text or "")
    return bool(re.search(
        r'\b(?:verses?\s+\d+\s+or\s+verses?\s+\d+'
        r'|verses?\s+\d+\s+or\s+\d+'
        r'|\d+\s+or\s+verses?\s+\d+)\b',
        normalized, re.IGNORECASE,
    ))


# Give the English stream up to two seconds to provide a credible paired
# reference. The fallback deadline is fixed per candidate; unrelated speech
# does not restart or extend it. STT providers expose no shared utterance ID,
# so candidates arriving after the deadline cannot be reliably paired.
_DUAL_EXPLICIT_ARBITRATION_WINDOW = 2.0
_dual_explicit_lock = threading.Lock()
_dual_explicit_pending = None
_SPLIT_RANGE_ATTACH_WINDOW = 5.0
_split_range_lock = threading.Lock()
_split_range_pending = None


def _stream_language_for_role(stream):
    return ((SECONDARY_LANGUAGE if stream == "secondary" else PRIMARY_LANGUAGE)
            or "unknown").lower().strip()


def _dispatch_explicit_candidate(candidate):
    with _split_range_lock:
        prior = _split_range_pending
    if prior and (candidate.get('stream') != prior['stream']
                  or _normalize_delivery_reference(candidate.get('ref'))
                  != _normalize_delivery_reference(prior.get('ref'))):
        _clear_split_range_pending('A different explicit reference arrived')
    accepted = deliver_verse(
        candidate["ref"], candidate["controller"],
        bypass_cooldown=candidate.get("bypass_cooldown", True),
        confidence=candidate.get("confidence", 1.0),
        source=candidate.get("source", "FAST-PATH"), stream=candidate["stream"],
        candidate_id=candidate["candidate_id"], explicit_reference=True,
    )
    if accepted:
        range_queued = False
        if candidate.get("range_end") is not None:
            book_chapter, verse_text = candidate["ref"].rsplit(":", 1)
            book, chapter = book_chapter.rsplit(" ", 1)
            queue_verse_range(book, chapter, int(verse_text), candidate["range_end"], candidate["controller"])
            range_queued = True
        elif candidate.get("queue_range", True):
            range_queued = check_and_queue_range(candidate["sentence"], candidate["ref"], candidate["controller"])
        if ':' in candidate["ref"] and candidate.get("range_end") is None and not range_queued:
            _remember_split_range_start(candidate)
        trigger_onwards_if_needed_standalone(candidate["ref"], candidate["sentence"])
    return accepted


def _clear_split_range_pending(reason):
    global _split_range_pending
    with _split_range_lock:
        pending, _split_range_pending = _split_range_pending, None
    if pending:
        _session_decision('range_attachment', 'CANCELLED', reason,
                          ref=pending['ref'], stream=pending['stream'],
                          window_s=_SPLIT_RANGE_ATTACH_WINDOW)


def _remember_split_range_start(candidate):
    """Remember one accepted full reference for a tightly bounded range tail."""
    global _split_range_pending
    ref = candidate.get('ref', '')
    sentence = candidate.get('sentence', '')
    stream = candidate.get('stream', 'unknown')
    if (':' not in ref or stream not in ('primary', 'secondary')
            or candidate.get('source', 'FAST-PATH') not in ('PARSER', 'FAST-PATH')):
        return
    try:
        book_chapter, verse_text = ref.rsplit(':', 1)
        book, chapter = book_chapter.rsplit(' ', 1)
        start = int(verse_text)
    except (ValueError, TypeError):
        return
    with _split_range_lock:
        _split_range_pending = {
            'ref': ref, 'book': book, 'chapter': chapter, 'start': start,
            'stream': stream, 'accepted_at': time.monotonic(),
            'delivery_epoch': _delivery_epoch,
        }


def _split_range_end(text, start, book, chapter):
    """Accept only a leading, unambiguous spoken range continuation."""
    normalized = normalize_numbers_only(text or '').strip().lower()
    match = re.match(r'^\s*(?:to|through|thru|ടു|മുതൽ)\s+(\d{1,3})(?=$|[\s.,!?;:])', normalized)
    if not match or _is_explicit_full_ref(text):
        return None
    numbers = re.findall(r'(?<!\d)(\d{1,3})(?!\d)', normalized)
    if len(numbers) != 1:
        return None
    end = int(match.group(1))
    if end <= start or end > start + 30:
        return None
    try:
        from bible_metadata import verse_count
        chapter_size = verse_count(book, chapter)
    except Exception:
        chapter_size = None
    if chapter_size is not None and (start > chapter_size or end > chapter_size):
        return None
    following = normalized[match.end():].split()[:3]
    if {word.strip('.,!?;:') for word in following} & {
            'people', 'men', 'women', 'points', 'reasons', 'things', 'colors', 'sorrows', 'thousand'}:
        return None
    return end


def _attach_split_range_tail(text, controller, stream):
    """Attach an immediate range tail to its accepted same-stream start once."""
    global _split_range_pending
    now = time.monotonic()
    with _split_range_lock:
        pending = _split_range_pending
        if pending and (now - pending['accepted_at'] > _SPLIT_RANGE_ATTACH_WINDOW
                        or pending['delivery_epoch'] != _delivery_epoch):
            _split_range_pending = None
            pending = None
    if pending is None:
        with _dual_explicit_lock:
            rows = _dual_explicit_pending if isinstance(_dual_explicit_pending, list) else []
            row = next((item for item in reversed(rows)
                        if item.get('stream') == stream and ':' in item.get('ref', '')
                        and item.get('_arbitration_status') == 'pending'
                        and now - item.get('_queued_at', now) <= _SPLIT_RANGE_ATTACH_WINDOW), None)
            if row:
                try:
                    book, chapter_verse = row['ref'].rsplit(' ', 1)
                    chapter, verse_text = chapter_verse.split(':', 1)
                    start = int(verse_text)
                except (ValueError, IndexError):
                    row = None
                if row:
                    end = _split_range_end(text, start, book, chapter)
                    if end is not None:
                        row['range_end'] = end
                        _session_decision('range_attachment', 'ATTACHED_PENDING',
                                          'Range tail bound to same-stream candidate awaiting arbitration',
                                          ref=row['ref'], stream=stream, end_verse=end,
                                          window_s=_SPLIT_RANGE_ATTACH_WINDOW,
                                          correlation_basis='same_stream_candidate')
                        return True
        return False
    if stream != pending['stream']:
        _clear_split_range_pending('A different STT stream spoke before the split range tail')
        return False
    end = _split_range_end(text, pending['start'], pending['book'], pending['chapter'])
    if end is None:
        _clear_split_range_pending('Speech did not begin with a valid range continuation')
        return False
    with _split_range_lock:
        if _split_range_pending is not pending:
            return False
        _split_range_pending = None
    _session_decision('range_attachment', 'ATTACHED', 'Bounded same-stream range tail matched accepted start',
                      ref=pending['ref'], stream=stream, end_verse=end,
                      window_s=_SPLIT_RANGE_ATTACH_WINDOW,
                      correlation_basis='same_stream_immediate_range_tail')
    queue_verse_range(pending['book'], pending['chapter'], pending['start'], end, controller)
    return True


def _arbitrate_contextual_reference(ref, sentence, controller, *, source, confidence=1.0,
                                    bypass_cooldown=False, queue_range=True, candidate_id=None,
                                    range_end=None):
    """Apply bilingual selection to an explicit verse cue resolved from context."""
    stream = _safe_stream_role() or "unknown"
    if candidate_id is None:
        candidate_id = _delivery_candidate(
            ref, source, stream, matched_evidence="explicit_contextual_verse_cue",
            normalized_reference=_normalize_delivery_reference(ref),
        )
    return _arbitrate_explicit_candidate({
        "ref": ref, "sentence": sentence, "controller": controller,
        "candidate_id": candidate_id, "stream": stream, "source": source,
        "confidence": confidence, "bypass_cooldown": bypass_cooldown,
        "queue_range": queue_range, "range_end": range_end,
    })


def _flush_dual_explicit_candidate(candidate_id):
    global _dual_explicit_pending
    with _dual_explicit_lock:
        pending_rows = _dual_explicit_pending if isinstance(_dual_explicit_pending, list) else []
        pending = next((row for row in pending_rows if row["candidate_id"] == candidate_id), None)
        if pending is None or pending.get("_arbitration_status") != "pending":
            return
        now = time.monotonic()
        pending["_arbitration_status"] = "ready"
        pending["_ready_candidate"] = pending
        pending["_fallback_reason"] = "No exact normalized cross-language reference match arrived before timeout"
        _mark_expired_dual_candidates(pending_rows, now)
    _drain_dual_explicit_ready()


def _mark_expired_dual_candidates(pending_rows, now):
    """Mark every elapsed row ready so timer scheduling cannot extend a window."""
    for row in pending_rows:
        if (row.get("_arbitration_status") == "pending"
                and now - row.get("_queued_at", now) >= _DUAL_EXPLICIT_ARBITRATION_WINDOW):
            row["timer"].cancel()
            row["_arbitration_status"] = "ready"
            row["_ready_candidate"] = row
            row["_fallback_reason"] = "No exact normalized cross-language reference match arrived before timeout"


def _drain_dual_explicit_ready():
    """Dispatch completed arbitration rows in original candidate arrival order."""
    global _dual_explicit_pending
    with _dual_explicit_lock:
        pending_rows = _dual_explicit_pending if isinstance(_dual_explicit_pending, list) else []
        ready_rows = []
        while pending_rows and pending_rows[0].get("_arbitration_status") == "ready":
            ready_rows.append(pending_rows.pop(0))
    for row in ready_rows:
        candidate = row.get("_ready_candidate") or row
        reason = row.get("_fallback_reason")
        if reason:
            _delivery_event(candidate["candidate_id"], candidate["ref"],
                            candidate.get("source", "FAST-PATH"), candidate["stream"],
                            "stream_arbitration", "FALLBACK", reason,
                            window_ms=int(_DUAL_EXPLICIT_ARBITRATION_WINDOW * 1000),
                            correlation_basis="exact_normalized_reference")
        _dispatch_explicit_candidate(candidate)


def _clear_dual_explicit_pending(reason):
    """Cancel unresolved candidates at a session boundary so they cannot leak."""
    global _dual_explicit_pending
    with _dual_explicit_lock:
        pending_rows = _dual_explicit_pending if isinstance(_dual_explicit_pending, list) else []
        _dual_explicit_pending = []
        for candidate in pending_rows:
            if candidate.get("_arbitration_status") == "pending":
                candidate["timer"].cancel()
    for candidate in pending_rows:
        row = candidate.get("_ready_candidate") or candidate
        _delivery_event(row["candidate_id"], row["ref"],
                        row.get("source", "FAST-PATH"), row["stream"],
                        "stream_arbitration", "CANCELLED", reason,
                        correlation_basis=("exact_normalized_reference"
                                           if candidate.get("_ready_candidate") else "unresolved"))


def _arbitrate_explicit_candidate(candidate):
    """Prefer an explicit English candidate when both configured streams race.

    Single-language sessions remain immediate. In dual-language sessions a
    lone explicit candidate is held briefly so callback order does not decide
    whether the English or non-English parser wins.
    """
    global _dual_explicit_pending
    if not DUAL_STT_ENABLED:
        _dispatch_explicit_candidate(candidate)
        return
    language = _stream_language_for_role(candidate["stream"])
    other_language = ((PRIMARY_LANGUAGE if candidate["stream"] == "secondary" else SECONDARY_LANGUAGE)
                      or "unknown").lower().strip()
    if not ((language in ("en", "english") and other_language not in ("en", "english", "unknown"))
            or (language not in ("en", "english", "unknown") and other_language in ("en", "english"))):
        _dispatch_explicit_candidate(candidate)
        return

    selected = None
    discarded = None
    paired_row = None
    queued = False
    now = time.monotonic()
    normalized_ref = _normalize_delivery_reference(candidate.get("ref"))
    with _dual_explicit_lock:
        pending_rows = _dual_explicit_pending if isinstance(_dual_explicit_pending, list) else []
        _dual_explicit_pending = pending_rows
        # A delayed timer callback must not extend any candidate's deadline.
        _mark_expired_dual_candidates(pending_rows, now)
        # Pair only exact normalized references. Different verses can be
        # adjacent independent requests; arrival proximity alone is not enough
        # evidence to suppress either stream.
        paired_row = next((row for row in pending_rows
                           if row.get("_arbitration_status") == "pending"
                           and row["stream"] != candidate["stream"]
                           and normalized_ref
                           and _normalize_delivery_reference(row.get("ref")) == normalized_ref), None)
        if paired_row is None:
            timer = threading.Timer(
                _DUAL_EXPLICIT_ARBITRATION_WINDOW,
                lambda candidate_id=candidate["candidate_id"]: _flush_dual_explicit_candidate(candidate_id),
            )
            timer.daemon = True
            candidate["timer"] = timer
            candidate["_queued_at"] = now
            candidate["_arbitration_status"] = "pending"
            pending_rows.append(candidate)
            queued = True
        else:
            language_is_english = language in ("en", "english")
            pending_language = _stream_language_for_role(paired_row["stream"])
            pending_is_english = pending_language in ("en", "english")
            paired_row["timer"].cancel()
            if language_is_english and not pending_is_english:
                selected, discarded = candidate, paired_row
            elif pending_is_english and not language_is_english:
                selected, discarded = paired_row, candidate
            else:
                selected, discarded = paired_row, candidate
            paired_row["_arbitration_status"] = "ready"
            paired_row["_ready_candidate"] = selected
            paired_row["_fallback_reason"] = None

    if queued:
        _delivery_event(candidate["candidate_id"], candidate["ref"], candidate.get("source", "FAST-PATH"), candidate["stream"],
                        "stream_arbitration", "QUEUED",
                        "Waiting for an exact normalized cross-language reference match or timeout",
                        window_ms=int(_DUAL_EXPLICIT_ARBITRATION_WINDOW * 1000),
                        correlation_basis="exact_normalized_reference",
                        normalized_reference=normalized_ref)
        _drain_dual_explicit_ready()
        candidate["timer"].start()
        return

    if discarded:
        _delivery_event(discarded["candidate_id"], discarded["ref"], discarded.get("source", "FAST-PATH"), discarded["stream"],
                        "stream_arbitration", "SUPPRESSED",
                        "Exact normalized reference matched; English candidate selected",
                        selected_candidate_id=selected["candidate_id"],
                        selected_language=_stream_language_for_role(selected["stream"]),
                        correlation_basis="exact_normalized_reference",
                        normalized_reference=normalized_ref)
    if selected:
        _delivery_event(selected["candidate_id"], selected["ref"], selected.get("source", "FAST-PATH"), selected["stream"],
                        "stream_arbitration", "SELECTED",
                        "Exact normalized reference matched across streams; English candidate selected",
                        selected_language=_stream_language_for_role(selected["stream"]),
                        paired_candidate_id=discarded["candidate_id"],
                        correlation_basis="exact_normalized_reference",
                        normalized_reference=normalized_ref)
        _drain_dual_explicit_ready()


def _detect_explicit_reference(sentence: str, controller, parser=None) -> bool:
    """Bug 7: Fast-path for fully explicit references (book + chapter + verse).
    Runs the parser directly on the raw sentence and delivers immediately,
    bypassing the LLM window queue. Only fires when chapter AND verse are present."""
    if current_book and current_chapter and _has_ambiguous_verse_alternative(sentence):
        candidate_id = uuid.uuid4().hex[:12]
        _delivery_event(candidate_id, None, "CONTEXTUAL", _safe_stream_role(), "parser_guard",
                        "SUPPRESSED", "Alternative verse choices are ambiguous",
                        matched_evidence="alternative_verse_choices")
        return True
    # Bug Fix 2B: strip ordinal-occasion phrases before parsing
    clean = _strip_ordinal_occasions(sentence)
    refs = (parser or PRIMARY_PARSER)(clean)
    if not refs:
        return False
    for ref in refs:
        if ":" in ref:  # must have chapter:verse — not just a chapter
            candidate_id = _delivery_candidate(
                ref, "FAST-PATH", _safe_stream_role(),
                matched_evidence="validated_full_reference",
                normalized_reference=ref,
            )
            parts = ref.rsplit(":", 1)
            chap  = parts[0].split()[-1]
            verse = parts[1]
            if _is_range_not_verse(sentence, chap, verse):
                logger.debug(f"⚡ FAST-PATH skipped: '{ref}' looks like chapter range in '{sentence[:60]}'")
                _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", 'Spoken numbers describe a chapter range', guard="false_positive_protection")
                continue
            if _is_book_count_number(sentence, chap):
                logger.debug(f"⚡ FAST-PATH skipped: '{ref}' chapter is a book-count in '{sentence[:60]}'")
                _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", 'Chapter number is a book count', guard="false_positive_protection")
                continue
            # Unified ambiguous-book-as-person guard (replaces John-only checks).
            # Covers John, Matthew, Mark, Luke, James, Ruth, Joel, Job, Amos, Jonah,
            # Micah, Peter, Jude, Hosea, Nahum, Philemon, Timothy, Titus.
            _fp_ref_book      = " ".join(ref.split()[:-1])
            _fp_book_last     = _fp_ref_book.split()[-1] if _fp_ref_book else ""
            if _is_book_as_person(_fp_book_last, sentence):
                logger.debug(
                    f"⚡ FAST-PATH skipped: '{_fp_book_last}' is a person/topic name"
                    f" in '{sentence[:60]}'"
                )
                _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", 'Book name is a person or topic', guard="false_positive_protection")
                continue
            # Structural-impossibility check — no substitution; drop entirely.
            if _is_structurally_impossible(ref, sentence):
                logger.debug(f"⚡ FAST-PATH skipped: '{ref}' is structurally impossible")
                _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", 'Reference is structurally impossible', guard="false_positive_protection")
                continue
            if _reject_verse_out_of_range(ref):
                _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                "SUPPRESSED", 'Reference is out of range', guard="false_positive_protection")
                continue

            # Bug 1 fix: Narrative-reading guard — if the sentence describes someone
            # ELSE reading a passage (e.g. "he was reading Isaiah 53"), do NOT treat
            # this as the preacher announcing a new passage.  The detected ref would
            # silently switch context so that all subsequent bare-verse numbers map to
            # the narrative book (the Isaiah 53 / Acts 8 contamination bug).
            ref_book = " ".join(ref.split()[:-1])   # everything before "chapter:verse"
            if current_book and ref_book.lower() != current_book.lower():
                if _is_narrative_reading_context(sentence, ref_book):
                    logger.info(f"⚡ FAST-PATH skipped: narrative reading context for '{ref}' (active context: {current_book} {current_chapter})")
                    _delivery_event(candidate_id, ref, "FAST-PATH", _safe_stream_role(), "parser_guard",
                                    "SUPPRESSED", 'Third-person narrative reading is not a passage switch', guard="false_positive_protection")
                    continue

            logger.info(f"⚡ FAST-PATH explicit ref: {ref}")
            _arbitrate_explicit_candidate({
                "ref": ref, "sentence": sentence, "controller": controller,
                "candidate_id": candidate_id, "stream": _safe_stream_role() or "unknown",
            })
            return True

    # Bug EN-3 fix: catch "chapter N ... [verse] X and Y" patterns where the parser
    # either missed it or only returned a chapter-only ref.
    # Example: "Second Corinthians chapter ten... let's read four and five"
    # The parser returns "2 Corinthians 10" (no verse). We extract the first verse
    # from "X and Y" using current context, then queue the second.
    if current_book and current_chapter:
        m_and = re.search(r'\b(?:verse[s]?\s+)?(\d+)\s+and\s+(\d+)\b', clean, re.IGNORECASE)
        if m_and:
            first_v  = m_and.group(1)
            second_v = m_and.group(2)
            ref_first = f"{current_book} {current_chapter}:{first_v}"
            if not _reject_verse_out_of_range(ref_first):
                logger.info(f"⚡ FAST-PATH (X-and-Y): {ref_first} (plus v{second_v} queued)")
                deliver_verse(ref_first, controller, bypass_cooldown=True, confidence=1.0, source="FAST-PATH")
                trigger_onwards_if_needed_standalone(ref_first, sentence)
                # Queue the second verse so it auto-advances
                ref_second = f"{current_book} {current_chapter}:{second_v}"
                if not _reject_verse_out_of_range(ref_second):
                    check_and_queue_range(clean, ref_second, controller)
                return True

        # Issue 2 fix: "Book chapter N V" — parser returns chapter-only ref but a bare
        # verse number follows immediately (e.g. "Acts chapter one eight" → Acts 1:8).
        # Look for a second standalone digit right after the chapter number in num_norm.
        _clean_norm = normalize_numbers_only(clean)
        _chap_v_m = re.search(
            r'\b(?:chapter|chap|ch)\s+(\d{1,3})\s+(\d{1,3})\b',
            _clean_norm, re.IGNORECASE,
        )
        if _chap_v_m:
            chap_n  = _chap_v_m.group(1)
            verse_n = _chap_v_m.group(2)
            # Only fire if the chapter matches current context (or no chapter yet set)
            if not current_chapter or current_chapter == chap_n:
                ref_cv = f"{current_book} {chap_n}:{verse_n}"
                if not _reject_verse_out_of_range(ref_cv):
                    logger.info(f"⚡ FAST-PATH (chap-verse-adjacent): {ref_cv}")
                    deliver_verse(ref_cv, controller, bypass_cooldown=True, confidence=1.0, source="FAST-PATH")
                    trigger_onwards_if_needed_standalone(ref_cv, sentence)
                    return True

    return False


def trigger_onwards_if_needed_standalone(ref_string: str, original_text: str):
    """Standalone version of trigger_onwards_if_needed for fast-path use (no closure over detect_verse_hybrid)."""
    if any(kw in original_text.lower() for kw in ONWARDS_KEYWORDS):
        parts = ref_string.split()
        if ":" in parts[-1]:
            ch, vs = parts[-1].split(":")
            bk     = " ".join(parts[:-1])
            if current_book and current_chapter:
                if bk != current_book or ch != current_chapter:
                    bk = current_book
                    ch = current_chapter
            _start_onwards(bk, ch, vs, controller=controller)


def _detect_from_translation(english_text: str, controller, *, sarvam_stream=False) -> bool:
    """Bug 1 Fix: When Sarvam auto-translates Malayalam → English it may produce
    colon-notation references (e.g. "John 12:27", "Matthew 3:5") that are not
    present in the raw Malayalam blob.  This helper runs parse_eng on the
    translated text and delivers ONLY high-confidence chapter:verse hits
    (colon required) to avoid false positives from hallucinated book names.
    It is called in addition to — not instead of — the Malayalam processing.
    """
    if not english_text or not english_text.strip():
        return False
    if not (USE_SARVAM or sarvam_stream):
        return False
    try:
        refs = parse_eng(english_text)
    except Exception:
        return False
    for ref in refs:
        candidate_id = _delivery_candidate(ref, "TRANSLATION-PATH", _safe_stream_role())
        if ":" not in ref:
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Chapter-only translations require more evidence', guard="translation_evidence")
            continue  # chapter-only guesses from translated text are too risky
        # Require the translated text to be substantial enough to be reliable.
        # Very short translations (e.g. hallucinated "Joel 3:5") are discarded.
        if len(english_text.split()) < 5:
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Translated text is too short', guard="translation_evidence")
            continue
        if _is_book_count_number(english_text, ref.split()[-1].split(":")[0]):
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Chapter number is a book count', guard="translation_evidence")
            continue
        if _reject_verse_out_of_range(ref):
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Reference is out of range', guard="translation_evidence")
            continue
        # Unified ambiguous-book-as-person guard — same logic as FAST-PATH.
        _tr_ref_book  = " ".join(ref.split()[:-1])
        _tr_book_last = _tr_ref_book.split()[-1] if _tr_ref_book else ""
        if _is_book_as_person(_tr_book_last, english_text):
            logger.debug(
                f"⚡ TRANSLATION-PATH skipped: '{_tr_book_last}' is a person/topic"
                f" name in translated text '{english_text[:60]}'"
            )
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Book name is a person or topic', guard="translation_evidence")
            continue
        # Structural-impossibility check — no substitution; drop the ref entirely.
        if _is_structurally_impossible(ref, english_text):
            logger.debug(f"⚡ TRANSLATION-PATH skipped: '{ref}' is structurally impossible")
            _delivery_event(candidate_id, ref, "TRANSLATION-PATH", _safe_stream_role(), "translation_guard",
                            "SUPPRESSED", 'Reference is structurally impossible', guard="translation_evidence")
            continue
        logger.info(f"⚡ TRANSLATION-PATH ref: {ref}")
        _arbitrate_contextual_reference(
            ref, english_text, controller, source="TRANSLATION-PATH",
            confidence=1.0, bypass_cooldown=True, candidate_id=candidate_id,
        )
        return True
    return False


def _process_transcript_blob(sentence: str, partial_context_ref: list, controller, parser=None):
    # NOTE: WORSHIP_MODE does NOT bail here — detection runs fully for debug logging.
    # The display gate is inside send_verse / VerseController.send_verse.

    # ── SCRIPTURE-READ: check entry/exit triggers on every sentence ──────────
    # Runs before any detection so the mode flag is correct for all downstream
    # filtering.  Entry phrases like "open your Bibles" or "let's read" flip the
    # flag on; exit phrases (topic shift, new anchor in a different book) flip it
    # off.  This does NOT short-circuit the detection pipeline — WORSHIP_MODE
    # semantics apply here too: the run completes, the gate decides what shows.
    _scripture_read_check_entry_exit(sentence)

    # ── SCRIPTURE-READ: scrub stray numerals from the sentence ────────────────
    # Timestamps, sermon point numbers, statistics, year references and similar
    # noise are stripped so the detection layers never see them as verse numbers
    # while the mode is active.
    sentence = _scripture_read_filter(sentence)

    # Bug 5: Self-correction detector — if the speaker says 'sorry' / 'I mean' / 'I meant',
    # discard the text before the correction and only parse what follows it.
    _corr_m = _CORRECTION_RE.search(sentence)
    if _corr_m:
        corrected = sentence[_corr_m.end():].strip()
        if corrected:
            logger.debug(f"🔄 Self-correction detected — using: '{corrected}'")
            sentence = corrected

    partial_context = partial_context_ref[0]

    # Bug 7: Explicit full reference fast-path — fires before partial context even accumulates
    if _detect_explicit_reference(sentence, controller, parser=parser):
        partial_context_ref[0] = ""  # clear context after an explicit hit
        return

    parts = _CLAUSE_SPLIT_RE.split(sentence.strip())
    found_any = False
    smart_amen_handled = False
    for part in parts:
        part = part.strip()
        if not part:
            continue
        if check_smart_amen(part, controller):
            partial_context = ""
            smart_amen_handled = True
            break
        if _attach_split_range_tail(part, controller, _safe_stream_role() or 'primary'):
            partial_context = ''
            found_any = True
            break
        check_verse_queue(part, controller)
        partial_context += " " + part
        # Ambiguity penalty: very short blobs (≤3 words) are high-ambiguity fragments.
        # Reduce confidence so the contextual / sequential layers can't fire from a
        # 2-word burst alone — they need a stronger signal.
        _blob_words    = len(partial_context.split())
        _blob_conf     = 1.0 if _blob_words > 3 else 0.75
        found = detect_verse_hybrid(partial_context.strip(), controller, confidence=_blob_conf, parser=parser)
        if found:
            found_any = True
            partial_context = ""
            break
    if partial_context:
        words = partial_context.split()
        if len(words) > 50:
            partial_context = " ".join(words[-25:])
    partial_context_ref[0] = partial_context
    if not found_any and not smart_amen_handled:
        _delivery_event(
            uuid.uuid4().hex[:12], None, "DETECTOR", _safe_stream_role(),
            "no_candidate", "NO_CANDIDATE",
            "No validated reference candidate was produced by the active detection layers",
            input_chars=len(sentence), partial_words=len(partial_context.split()),
            context_book=current_book or "", context_chapter=current_chapter or "",
            scripture_read_mode=bool(SCRIPTURE_READ_MODE),
            model_pending=bool(_llm_in_flight),
        )



# ── Issue B: repetition / noise guard ────────────────────────────────────────

def _is_degenerate_chunk(text: str) -> tuple[bool, str]:
    """Return (True, reason) when *text* looks like a degenerate token-loop.

    Checks two patterns:
      1. Single-token or two-token loops repeated >= _REP_MIN_TOKEN_LOOP times.
         e.g. "I I I I I I" (6× "I") or "go to go to go to go to" (4× "go to")
      2. Three-token phrase loops repeated >= _REP_MIN_PHRASE_LOOP times.
         e.g. "and he said and he said and he said and he said"

    Normal speech with incidental repetition (stutters, emphasis) will not trigger
    because the thresholds are intentionally high.
    """
    words = text.strip().split()
    if len(words) < _REP_MIN_TOKEN_LOOP:
        return False, ""

    # ── 1-token loop ──────────────────────────────────────────────────────────
    if len(set(words)) == 1:
        if len(words) >= _REP_MIN_TOKEN_LOOP:
            return True, f"single-token loop '{words[0]}' ×{len(words)}"

    # ── 2-token and 3-token phrase loops ─────────────────────────────────────
    for phrase_len, threshold in ((2, _REP_MIN_TOKEN_LOOP), (3, _REP_MIN_PHRASE_LOOP)):
        if len(words) < phrase_len * threshold:
            continue
        for start in range(phrase_len):
            chunks = [
                " ".join(words[i : i + phrase_len])
                for i in range(start, len(words) - phrase_len + 1, phrase_len)
            ]
            if not chunks:
                continue
            # All chunks identical → pure loop
            if len(set(chunks)) == 1 and len(chunks) >= threshold:
                return True, f"{phrase_len}-token loop '{chunks[0]}' ×{len(chunks)}"

    return False, ""


def _drop_if_degenerate(text: str, tag: str) -> bool:
    """Return True (and log) if *text* is degenerate and should be dropped.

    Also enforces a per-tag throttle window: if a drop was just triggered,
    the next _REP_DROP_WINDOW_SEC of chunks from the same tag are dropped too,
    giving the STT model time to recover before we resume processing.
    """
    now = time.time()

    # Still inside the throttle window from a previous drop?
    if now < _rep_drop_until.get(tag, 0.0):
        _delivery_event(uuid.uuid4().hex[:12], None, "STT-FILTER", _safe_stream_role(),
                        "input_filter", "DISCARDED", "Repetition throttle window active",
                        input_chars=len(text), tag=tag,
                        retry_after_seconds=max(0, int(_rep_drop_until[tag] - now)))
        logger.debug(
            f"🔇 {tag} chunk dropped (throttle window active, "
            f"{_rep_drop_until[tag] - now:.1f}s remaining): '{text[:60]}'"
        )
        return True

    degenerate, reason = _is_degenerate_chunk(text)
    if degenerate:
        _delivery_event(uuid.uuid4().hex[:12], None, "STT-FILTER", _safe_stream_role(),
                        "input_filter", "DISCARDED", "Degenerate repeated-token input",
                        input_chars=len(text), tag=tag)
        logger.warning(
            f"♻️ {tag} repetition detected — chunk dropped | "
            f"reason={reason} | text='{text[:80]}'"
        )
        _rep_drop_until[tag] = now + _REP_DROP_WINDOW_SEC
        logger.info(
            f"⏳ {tag} throttle window active for {_REP_DROP_WINDOW_SEC:.0f}s "
            f"(allowing STT model to recover)"
        )
        return True

    return False



# ── SILENCE WATCHDOG (Feature 6) ──────────────────────────────────────────────
def _capture_timeout_expired(now, started, roles, states, last_audio, timeout):
    if timeout <= 0 or any(state in ('starting', 'capture_ready', 'connecting', 'reconnecting', 'degraded')
                           for state in states.values()):
        return False
    active_roles = [role for role in roles
                    if states.get(role) in ('connected', 'receiving_audio', 'transcript_received')]
    return bool(active_roles) and all(
        now - (last_audio.get(role) if last_audio.get(role) is not None else started) > timeout
        for role in active_roles)


async def _silence_watchdog():
    """Stop after capture stalls, while treating quiet audio as valid activity."""
    global _last_transcript_time
    _last_transcript_time = time.time()   # reset at session start
    started = time.monotonic()
    roles = ['primary'] + (['secondary'] if DUAL_STT_ENABLED and SECONDARY_LANGUAGE else [])
    while not stop_event.is_set():
        await asyncio.sleep(5)
        if SILENCE_TIMEOUT <= 0:
            continue
        now = time.monotonic()
        with _stream_lifecycle_lock:
            states = {role: _stream_lifecycle_states.get(role, 'starting') for role in roles}
            last_audio = {role: _last_audio_frame_monotonic.get(role) for role in roles}
        # Pending connection/recovery is not speech inactivity. A terminal
        # failure remains recoverable through Stop/settings/manual retry.
        if _capture_timeout_expired(now, started, roles, states, last_audio, SILENCE_TIMEOUT):
            logger.info(f"⏱️ Auto-stopped: no microphone frames arrived from active streams for {SILENCE_TIMEOUT:g}s")
            _shutdown_flag.set()  # BUG 2: Signal all background threads to exit before teardown
            stop_event.set()
            return


# ── STT LAUNCH HELPERS ────────────────────────────────────────────────────────

_STREAM_LIFECYCLE_VALUES = {
    'configured', 'disabled', 'starting', 'capture_ready', 'connecting',
    'connected', 'receiving_audio', 'transcript_received', 'reconnecting',
    'degraded', 'failed', 'stopped',
}


def _emit_stream_lifecycle(role, generation, state, details=None):
    """Publish a generation-bound stream state without provider error payloads."""
    if role not in ('primary', 'secondary') or state not in _STREAM_LIFECYCLE_VALUES:
        return False
    if generation != _stream_generations.get(role):
        return False
    details = details if isinstance(details, dict) else {}
    safe = {}
    if type(details.get('failure_count')) is int:
        safe['failure_count'] = max(0, min(details['failure_count'], 1000000))
    if type(details.get('retry_in')) in (int, float):
        safe['retry_in'] = round(max(0.0, min(float(details['retry_in']), 300.0)), 1)
    if type(details.get('retry_at')) in (int, float):
        safe['retry_at'] = round(max(0.0, min(float(details['retry_at']), time.time() + 86400)), 3)
    if type(details.get('degraded')) is bool:
        safe['degraded'] = details['degraded']
    if type(details.get('permanent')) is bool:
        safe['permanent'] = details['permanent']
    with _stream_lifecycle_lock:
        previous = _stream_lifecycle_states.get(role)
        _stream_lifecycle_states[role] = state
        if previous == state and state != 'receiving_audio' and not safe:
            return True
    _observer_emit('stream', stream=role, state=state, **safe)
    return True


# Explicit per-stream routing metadata.  Each STT asyncio task sets this
# contextvar once at startup ("primary" / "secondary").  Because asyncio tasks
# inherit a private copy of the context, EVERY log record emitted while that task
# runs — transcript text, status, startup, and reconnect messages from both the
# handler and the underlying provider — carries the correct stream role without
# any code having to parse the visible "[PRI-…]/[SEC-…]" debug tags.  The GUI log
# handler reads this value to route lines to the matching transcript pane.
# Default None == "not inside an STT stream" → shared/system log (neutral area).
STT_STREAM_ROLE: "contextvars.ContextVar[str | None]" = contextvars.ContextVar(
    "stt_stream_role", default=None
)
ACTIVE_TRANSCRIPT_ID = contextvars.ContextVar("active_transcript_id", default=None)

# Pass this as `extra=` on a logging call to mark the record as actual
# transcript text (the spoken words), as opposed to status/startup/reconnect
# noise.  Only records flagged this way are routed into a transcript pane.
# NOTE: this base flag carries NO stream role. Use _transcript_extra(is_secondary)
# below so every transcript record also carries an EXPLICIT, immutable
# `vv_stream_role` ("primary"/"secondary"). Pane routing must switch on that
# explicit value — never on STT_STREAM_ROLE (a contextvar that is lost the moment
# a transcript is logged outside the stream's asyncio task, e.g. from a provider
# SDK callback thread or a run_in_executor continuation, which is exactly how
# text leaked into the wrong pane). Everything else — each stream's own
# connect/reconnect messages — stays unflagged and lands in the neutral log area.
TRANSCRIPT_LOG_EXTRA = {"vv_transcript": True}


def _transcript_extra(is_secondary: bool) -> dict:
    """Return the `extra=` dict for a transcript log line, tagged with an
    explicit, immutable stream role so the GUI routes it deterministically
    without reading any implicit thread/task context."""
    return {"vv_transcript": True,
            "vv_stream_role": "secondary" if is_secondary else "primary"}


def _log_final_transcript_event(text: str, is_secondary: bool, transcript_id=None,
                                *, text_kind="transcription"):
    """Persist a structured final STT event; Discord upload remains opt-in."""
    if not DISCORD_LOG_INCLUDE_TRANSCRIPTS:
        return
    stream = "secondary" if is_secondary else "primary"
    event = {
        "transcript_id": transcript_id if isinstance(transcript_id, str) else None,
        "timestamp": _dt.datetime.now(_dt.timezone.utc).isoformat(),
        "stream": stream,
        "language": (SECONDARY_LANGUAGE or "unknown") if is_secondary else PRIMARY_LANGUAGE,
        "text_kind": text_kind,
        "text": str(text),
    }
    logger.info("SESSION_TRANSCRIPT %s", json.dumps(event, ensure_ascii=False),
                extra={"vv_transcript_event": True, "vv_stream_role": stream})


def _with_transcript_context(callback, is_secondary):
    role = "secondary" if is_secondary else "primary"

    def wrapped(*args, **kwargs):
        token = STT_STREAM_ROLE.set(role)
        transcript_token = ACTIVE_TRANSCRIPT_ID.set(None)
        try:
            return callback(*args, **kwargs)
        except Exception as exc:
            _delivery_event(uuid.uuid4().hex[:12], None, "TRANSCRIPT", role,
                            "transcript_callback", "ERROR", "Transcript callback failed",
                            error_type=type(exc).__name__)
            raise
        finally:
            ACTIVE_TRANSCRIPT_ID.reset(transcript_token)
            STT_STREAM_ROLE.reset(token)
    return wrapped


def create_transcript_handler(controller, is_secondary: bool, tag: str, parser):
    """Return a callback with the on_transcript(sentence, is_final, metadata) signature.

    Partials are fed to check_verse_queue only (no pipeline, no log).
    Finals go through the degenerate-chunk guard → full transcript pipeline.
    """
    partial_context = [""]
    # Immutable per-stream role, bound ONCE at handler creation (this function is
    # called separately for the primary and secondary streams, each with its own
    # is_secondary). Stamped on every transcript record so routing is airtight.
    _tx_extra = _transcript_extra(is_secondary)

    def handle_transcript(sentence: str, is_final: bool, metadata: dict = None):
        global full_sermon_transcript, full_sermon_transcript_secondary, _last_transcript_time

        if not sentence or not sentence.strip():
            return

        transcript_id = _observer_emit("transcript", stream="secondary" if is_secondary else "primary",
                                       text=sentence, is_final=is_final)
        if is_final and transcript_id:
            ACTIVE_TRANSCRIPT_ID.set(transcript_id)
        # Partial transcripts: feed verse-queue hints only.
        check_verse_queue(sentence, controller)

        if not is_final:
            return

        _log_final_transcript_event(sentence.strip(), is_secondary, transcript_id)

        # Finals: degenerate-chunk guard, then full detection pipeline.
        if _drop_if_degenerate(sentence, tag):
            return

        logger.info(f"📝 {tag} {sentence}", extra=_tx_extra)
        if is_secondary:
            full_sermon_transcript_secondary += " " + sentence.strip()
        else:
            full_sermon_transcript += " " + sentence.strip()

        # Contextual watcher: feed the same final line into the parallel watcher
        # (per-stream). Non-blocking — buffers only, never calls the LLM here.
        if _verse_watcher is not None:
            try:
                _verse_watcher.feed(sentence.strip(), is_secondary=is_secondary)
            except Exception:
                pass

        _last_transcript_time = time.time()
        _process_transcript_blob(sentence, partial_context, controller, parser=parser)

    return _with_transcript_context(handle_transcript, is_secondary)


def create_sarvam_transcript_handler(controller, is_secondary: bool, tag: str, parser):
    """Return a Sarvam-specific on_transcript callback.

    The SarvamProvider emits raw Malayalam or Manglish text.  This handler:
      • translates raw → English via translate_to_english()
      • logs in a mode-aware format (Manglish / Malayalam / translated)
      • feeds check_verse_queue on the English translation
      • appends English to full_sermon_transcript
      • runs _process_transcript_blob on the RAW text (preserves English book
        names the preacher spoke; avoids hallucinated names in the translation)
      • runs _detect_from_translation on the English translation for
        colon-notation references that only surface after translation
    """
    partial_context = [""]
    # Immutable per-stream role (see create_transcript_handler) — stamped on every
    # transcript record so routing never depends on implicit thread/task context.
    _tx_extra = _transcript_extra(is_secondary)

    def handle_transcript(sentence: str, is_final: bool, metadata: dict = None):
        global full_sermon_transcript, full_sermon_transcript_secondary, _last_transcript_time

        if not sentence or not sentence.strip():
            return

        mode            = (metadata or {}).get("mode", "transcribe")
        transliteration = (mode == "translit")

        _observer_transcript_id = _observer_emit(
            "transcript", stream="secondary" if is_secondary else "primary",
            text=sentence, is_final=is_final, text_kind='transliteration' if transliteration else 'transcription')
        if is_final and _observer_transcript_id:
            ACTIVE_TRANSCRIPT_ID.set(_observer_transcript_id)

        if is_final:
            _log_final_transcript_event(sentence.strip(), is_secondary, _observer_transcript_id,
                                        text_kind='transliteration' if transliteration else 'transcription')

        # Translate raw Malayalam/Manglish → English for verse detection.
        english_text = translate_to_english(sentence)

        _observer_emit("translation", transcript_id=_observer_transcript_id, translation=english_text)

        if transliteration:
            logger.info(f"📝 {tag} [Manglish] {sentence}", extra=_tx_extra)
            if english_text and english_text != sentence:
                logger.info(f"🔤 {tag} [Manglish→EN] {english_text}", extra=_tx_extra)
        else:
            display = sentence if show_malayalam_raw else english_text
            logger.info(f"📝 {tag} {display}", extra=_tx_extra)
            if show_malayalam_raw and english_text != sentence:
                logger.info(f"🔤 {tag} {english_text}", extra=_tx_extra)

        check_verse_queue(english_text, controller)

        if not is_final:
            return

        if is_secondary:
            full_sermon_transcript_secondary += " " + english_text.strip()
        else:
            full_sermon_transcript += " " + english_text.strip()

        # Contextual watcher: feed the English translation (matches what goes into
        # the sermon buffer for this Sarvam stream). Non-blocking.
        if _verse_watcher is not None:
            try:
                _verse_watcher.feed(english_text.strip(), is_secondary=is_secondary)
            except Exception:
                pass

        _last_transcript_time = time.time()

        # Parse the raw transcript for references (English book names survive here).
        _process_transcript_blob(sentence, partial_context, controller, parser=parser)

        # Also run colon-notation detection on the English translation.
        _detect_from_translation(english_text, controller, sarvam_stream=True)

    return _with_transcript_context(handle_transcript, is_secondary)


def launch_stt_task(controller, is_secondary: bool = False, *, prepared_provider=None, generation=None):
    engine_name = _stream_engine(is_secondary)
    role = "secondary" if is_secondary else "primary"
    if generation is None: generation = _stream_generations[role]

    try:
        provider = prepared_provider or build_stt_provider(engine_name, controller, is_secondary=is_secondary)
    except ValueError as exc:
        logger.error(f"❌ Cannot start {'secondary' if is_secondary else 'primary'} STT: {exc}")
        _observer_emit("stream", stream="secondary" if is_secondary else "primary", state="error")
        async def _noop():
            pass
        return asyncio.create_task(_noop())

    parser = _stream_parser(is_secondary)
    tag    = _stt_tag(engine_name, is_secondary)
    ready = asyncio.Event()
    connected = asyncio.Event()
    loop = asyncio.get_running_loop()
    provider._stream_ready_callback = lambda: loop.call_soon_threadsafe(ready.set)
    provider._audio_level_callback = lambda sample: _record_input_level(role, generation, sample)
    def provider_state(state, details):
        if _emit_stream_lifecycle(role, generation, state, details) and state == 'connected':
            if loop.is_running():
                loop.call_soon_threadsafe(connected.set)
    provider._stream_state_callback = provider_state

    if engine_name == "sarvam":
        handler = create_sarvam_transcript_handler(controller, is_secondary, tag, parser)
    else:
        handler = create_transcript_handler(controller, is_secondary, tag, parser)

    logger.info(
        f"🎤 Starting {'secondary' if is_secondary else 'primary'} STT via {engine_name}"
    )

    def generation_guard(sentence, is_final, metadata=None):
        if (_stream_generations.get(role) == generation and stop_event is not None
                and not stop_event.is_set()):
            result = handler(sentence, is_final, metadata)
            if sentence and sentence.strip():
                _emit_stream_lifecycle(role, generation, 'transcript_received')
            return result

    async def _run_stream():
        # Stamp this task's context so all logging done while the stream runs
        # (handler transcript lines + provider status/reconnect lines) is
        # attributed to the correct pane via STT_STREAM_ROLE.
        STT_STREAM_ROLE.set(role)
        _emit_stream_lifecycle(role, generation, 'starting')
        while not stop_event.is_set() and generation == _stream_generations.get(role):
            try:
                await provider.stream_audio(MIC_INDEX, stop_event, generation_guard)
            except asyncio.CancelledError:
                _emit_stream_lifecycle(role, generation, 'stopped')
                raise
            except Exception as exc:
                if stop_event.is_set() or generation != _stream_generations.get(role):
                    break
                if provider._permanent_failure:
                    _emit_stream_lifecycle(role, generation, 'failed', {'permanent': True})
                    return
                logger.warning("Speech stream ended with a recoverable %s (%s).", role, type(exc).__name__)
            else:
                if stop_event.is_set() or generation != _stream_generations.get(role):
                    break
                if provider._permanent_failure:
                    _emit_stream_lifecycle(role, generation, 'failed', {'permanent': True})
                    return
                logger.warning("Speech stream ended unexpectedly (%s); recovery will retry this stream.", role)
            if not await provider.wait_before_retry(stop_event):
                break
        _emit_stream_lifecycle(role, generation, 'stopped')

    task = asyncio.create_task(_run_stream())
    task._verseview_stream_ready = ready
    task._verseview_stream_connected = connected
    return task


def _record_input_level(role, generation, sample):
    if _stream_generations.get(role) != generation or stop_event is None or stop_event.is_set():
        return
    with _input_levels_lock:
        _input_levels[role] = dict(sample, generation=generation)
    with _stream_lifecycle_lock:
        _last_audio_frame_monotonic[role] = time.monotonic()


def get_input_levels():
    now = time.time()
    with _input_levels_lock:
        result = {}
        for role, sample in _input_levels.items():
            if not sample: continue
            age = max(0, now - float(sample.get('sampled_at', 0)))
            result[role] = {'level_dbfs': sample.get('level_dbfs') if age <= 2.0 else None,
                            'has_frames': age <= 2.0 and sample.get('frames', 0) > 0,
                            'age_seconds': round(age, 1)}
        return result


def install_live_stt_settings(values):
    """Install only STT globals after replacement providers have been staged."""
    global MIC_INDEX, RATE, CHUNK, STT_ENGINE, PRIMARY_LANGUAGE, PRIMARY_PARSER
    global DEEPGRAM_LANGUAGE, DEEPGRAM_MODEL, AAI_LANGUAGE, USE_SARVAM, SARVAM_LANGUAGE
    global SECONDARY_LANGUAGE, SECONDARY_STT_ENGINE, SECONDARY_PARSER, SECONDARY_USE_SARVAM
    global SECONDARY_DEEPGRAM_LANGUAGE, SECONDARY_DEEPGRAM_MODEL, DUAL_STT_ENABLED
    global DEEPGRAM_API_KEY, SARVAM_API_KEY, SARVAM_API_KEY_BACKUP, ASSEMBLYAI_API_KEY
    global GLADIA_API_KEY, GLADIA_REGION, AZURE_SPEECH_KEY, AZURE_SPEECH_REGION, AI4BHARAT_MODEL_PATH, GCP_CREDENTIALS_PATH, MALAYALAM_TRANSLITERATION
    global AAI_TURN_CUTOFF_SEC, GCP_INTERIM_FLUSH_SEC
    MIC_INDEX, RATE, CHUNK = values.get('mic_index', MIC_INDEX), values.get('rate', RATE), values.get('chunk', CHUNK)
    DEEPGRAM_API_KEY = values.get('deepgram_api_key', DEEPGRAM_API_KEY)
    SARVAM_API_KEY = values.get('sarvam_api_key', SARVAM_API_KEY)
    SARVAM_API_KEY_BACKUP = values.get('sarvam_api_key_backup', SARVAM_API_KEY_BACKUP)
    ASSEMBLYAI_API_KEY = values.get('assemblyai_api_key', ASSEMBLYAI_API_KEY)
    GLADIA_API_KEY = values.get('gladia_api_key', GLADIA_API_KEY)
    GLADIA_REGION = values.get('gladia_region', GLADIA_REGION)
    AZURE_SPEECH_KEY = values.get('azure_speech_key', AZURE_SPEECH_KEY)
    AZURE_SPEECH_REGION = values.get('azure_speech_region', AZURE_SPEECH_REGION)
    AI4BHARAT_MODEL_PATH = values.get('ai4bharat_model_path', AI4BHARAT_MODEL_PATH)
    GCP_CREDENTIALS_PATH = values.get('gcp_credentials_path', GCP_CREDENTIALS_PATH)
    MALAYALAM_TRANSLITERATION = bool(values.get('malayalam_transliteration', MALAYALAM_TRANSLITERATION))
    AAI_TURN_CUTOFF_SEC = max(3, min(11, int(values.get('aai_turn_cutoff', AAI_TURN_CUTOFF_SEC))))
    GCP_INTERIM_FLUSH_SEC = max(0, min(30, int(values.get('gcp_interim_flush', GCP_INTERIM_FLUSH_SEC))))
    language = {'English': 'en', 'Malayalam': 'ml', 'Hindi': 'hi', 'Multi-Language': 'multi',
                'Hindi Nova-3': 'hi', 'Hindi Sarvam AI': 'hi'}.get(values.get('language'), values.get('language', 'en'))
    raw_primary = values.get('stt_engine', 'deepgram')
    STT_ENGINE = 'assemblyai' if raw_primary.startswith('assemblyai') else raw_primary
    AAI_LANGUAGE = 'multi' if raw_primary == 'assemblyai_multilingual' else language
    PRIMARY_LANGUAGE = language
    if language == 'en':
        USE_SARVAM, DEEPGRAM_LANGUAGE, DEEPGRAM_MODEL = False, 'en', 'nova-3'
        PRIMARY_PARSER = parse_eng
    elif language == 'hi':
        USE_SARVAM, DEEPGRAM_LANGUAGE, DEEPGRAM_MODEL = False, 'hi', 'nova-3'
        PRIMARY_PARSER = parse_hindi
    elif language == 'ml':
        USE_SARVAM, SARVAM_LANGUAGE = STT_ENGINE == 'sarvam', 'ml-IN'
        PRIMARY_PARSER = parse_ml
    else:
        USE_SARVAM, DEEPGRAM_LANGUAGE, DEEPGRAM_MODEL = False, 'multi', 'nova-3'
        PRIMARY_PARSER = parse_eng
    if STT_ENGINE == 'deepgram' and values.get('stt_model') in ('nova-3', 'nova-2'):
        DEEPGRAM_MODEL = values['stt_model']
    SECONDARY_LANGUAGE = values.get('secondary_language')
    DUAL_STT_ENABLED = values.get('dual_stt_enabled') is True
    raw_secondary = values.get('secondary_stt_engine', 'deepgram')
    SECONDARY_STT_ENGINE = 'assemblyai' if raw_secondary.startswith('assemblyai') else raw_secondary
    SECONDARY_USE_SARVAM = SECONDARY_LANGUAGE == 'ml' and raw_secondary == 'sarvam'
    SECONDARY_DEEPGRAM_LANGUAGE = 'en' if SECONDARY_LANGUAGE == 'ml' else (SECONDARY_LANGUAGE or 'en')
    SECONDARY_DEEPGRAM_MODEL = 'nova-3'
    if SECONDARY_STT_ENGINE == 'deepgram' and values.get('secondary_stt_model') in ('nova-3', 'nova-2'):
        SECONDARY_DEEPGRAM_MODEL = values['secondary_stt_model']
    SECONDARY_PARSER = parse_ml if SECONDARY_LANGUAGE == 'ml' else parse_hindi if SECONDARY_LANGUAGE == 'hi' else parse_eng


async def _await_stream_ready(task, role, timeout=12):
    capture_ready = getattr(task, '_verseview_stream_ready', None)
    provider_connected = getattr(task, '_verseview_stream_connected', None)
    if capture_ready is None or provider_connected is None:
        raise RuntimeError(f'{role} provider did not expose capture and connection readiness.')
    async def wait_until_connected():
        await capture_ready.wait()
        await provider_connected.wait()
    waiter = asyncio.create_task(wait_until_connected())
    stopped = asyncio.create_task(stop_event.wait())
    done, _ = await asyncio.wait({waiter, stopped, task}, timeout=timeout,
                                 return_when=asyncio.FIRST_COMPLETED)
    if stopped in done:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        raise RuntimeError('Listening stopped during stream replacement.')
    stopped.cancel()
    await asyncio.gather(stopped, return_exceptions=True)
    if task in done:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        await task
        raise RuntimeError(f'{role} stream ended before microphone readiness.')
    if waiter not in done:
        waiter.cancel()
        await asyncio.gather(waiter, return_exceptions=True)
        if capture_ready.is_set():
            raise RuntimeError(f'{role} speech provider did not connect in time.')
        raise RuntimeError(f'{role} microphone capture did not become ready in time.')


async def _stage_streams(roles, values):
    prepared = {}
    for role in roles:
        if role == 'secondary' and not (values.get('dual_stt_enabled') is True and values.get('secondary_language')):
            continue
        prepared[role] = await asyncio.to_thread(build_stt_provider_for_settings, values, role == 'secondary')
    return prepared


async def restart_stt_streams(roles, values, *, secondary_enabled=None, rollback_values=None):
    """Replace selected providers without recreating the controller or sermon session."""
    global DUAL_STT_ENABLED, _stream_tasks, _stream_generations
    if stop_event is None or stop_event.is_set() or _controller is None:
        raise RuntimeError('The listening session is no longer active.')
    selected = sorted(set(roles) & {'primary', 'secondary'})
    if secondary_enabled is not None:
        if 'secondary' not in selected: selected.append('secondary')
    prepared = await _stage_streams(selected, values)
    if stop_event is None or stop_event.is_set():
        raise RuntimeError('Listening stopped before replacement providers were ready.')
    old_tasks = []
    for role in selected:
        _stream_generations[role] += 1  # invalidate callbacks before cancelling provider work
        task = _stream_tasks.get(role)
        if task is not None and not task.done():
            task.cancel()
            old_tasks.append(task)
    if old_tasks: await asyncio.gather(*old_tasks, return_exceptions=True)
    if stop_event is None or stop_event.is_set():
        _stream_tasks.update({role: None for role in selected})
        raise RuntimeError('Listening stopped during stream replacement.')
    launched = []
    try:
        install_live_stt_settings(values)
        for role in selected:
            if role in prepared:
                _stream_tasks[role] = launch_stt_task(_controller, role == 'secondary',
                    prepared_provider=prepared[role], generation=_stream_generations[role])
                launched.append(role)
            else:
                _stream_tasks[role] = None
                _observer_emit('stream', stream=role, state='stopped')
        for role in launched:
            await _await_stream_ready(_stream_tasks[role], role)
    except Exception as exc:
        failed_tasks = [_stream_tasks.get(role) for role in launched if _stream_tasks.get(role)]
        for role in launched:
            _stream_generations[role] += 1
        for task in failed_tasks:
            if not task.done(): task.cancel()
        if failed_tasks: await asyncio.gather(*failed_tasks, return_exceptions=True)
        for role in selected: _stream_tasks[role] = None
        if rollback_values and not stop_event.is_set():
            try:
                restored = await _stage_streams(selected, rollback_values)
                install_live_stt_settings(rollback_values)
                restored_tasks = []
                for role in selected:
                    if role in restored:
                        task = launch_stt_task(_controller, role == 'secondary',
                            prepared_provider=restored[role], generation=_stream_generations[role])
                        _stream_tasks[role] = task
                        restored_tasks.append((role, task))
                for role, task in restored_tasks: await _await_stream_ready(task, role)
                logger.warning('Live STT replacement failed; previous stream configuration was restored.')
            except Exception:
                logger.error('Live STT replacement and stream recovery both failed. Stop and restart listening.')
                if not stop_event.is_set():
                    for role in selected:
                        _emit_stream_lifecycle(role, _stream_generations[role], 'failed', {'permanent': False})
        raise RuntimeError('A replacement stream failed to open; previous streams were restored when possible.') from exc
    _observer_emit('config', value={'streams': {
        'primary': {'enabled': True, 'language': PRIMARY_LANGUAGE, 'provider': _stream_engine(False),
                    'model': DEEPGRAM_MODEL if STT_ENGINE == 'deepgram' else ''},
        'secondary': {'enabled': bool(DUAL_STT_ENABLED and SECONDARY_LANGUAGE),
                      'language': SECONDARY_LANGUAGE, 'provider': _stream_engine(True),
                      'model': SECONDARY_DEEPGRAM_MODEL if SECONDARY_STT_ENGINE == 'deepgram' else ''}}})
    return {'restarted': selected, 'secondary_enabled': bool(DUAL_STT_ENABLED and SECONDARY_LANGUAGE)}


def request_stt_restart(roles, values, *, secondary_enabled=None, rollback_values=None):
    """Schedule stream replacement on the engine loop without blocking Stop or panic."""
    if engine_loop is None or not engine_loop.is_running():
        raise RuntimeError('The engine event loop is unavailable.')
    return asyncio.run_coroutine_threadsafe(
        restart_stt_streams(roles, dict(values), secondary_enabled=secondary_enabled,
                            rollback_values=dict(rollback_values) if rollback_values else None), engine_loop)


async def cancel_active_stt_tasks():
    """Stop whichever tasks currently own capture, including live replacements."""
    global _stream_tasks
    tasks = list({task for task in _stream_tasks.values() if task is not None})
    for task in tasks:
        if not task.done(): task.cancel()
    if tasks: await asyncio.gather(*tasks, return_exceptions=True)
    _stream_tasks = {'primary': None, 'secondary': None}


def _stt_tag(engine: str, is_secondary: bool = False) -> str:
    prefix = "SEC" if is_secondary else "PRI"
    code = {
        "deepgram":      "DG",
        "assemblyai":    "AAI",
        "sarvam":        "ML",   # Malayalam — preserves [PRI-ML]/[SEC-ML] log format
        "gladia":        "GL",
        "gcp":           "GCP",
        "local_whisper": "WH",
    }.get((engine or "").lower(), (engine or "UNK").upper())
    return f"[{prefix}-{code}]"


def _stream_parser(is_secondary: bool = False):
    return SECONDARY_PARSER if is_secondary else PRIMARY_PARSER


def _stream_engine(is_secondary: bool = False) -> str:
    # Sarvam is selected via USE_SARVAM / SECONDARY_USE_SARVAM flags (set when
    # language == "ml") rather than STT_ENGINE, so normalise that here.
    if SECONDARY_USE_SARVAM if is_secondary else USE_SARVAM:
        return "sarvam"
    return (SECONDARY_STT_ENGINE if is_secondary else STT_ENGINE or "deepgram").lower().strip()


# ── Detection source attribution (which STT stream a verse came from) ─────────
# Human-readable names so a presented verse can say WHICH transcription found it
# when two STT streams are running (e.g. Malayalam GCP + English AssemblyAI).
_ENGINE_DISPLAY_NAMES = {
    "deepgram":      "Deepgram",
    "assemblyai":    "AssemblyAI",
    "sarvam":        "Sarvam AI",
    "gladia":        "Gladia",
    "gcp":           "Google Cloud STT",
    "local_whisper": "Local Whisper",
}
_LANG_DISPLAY_NAMES = {
    "en": "English", "hi": "Hindi", "ml": "Malayalam", "multi": "Multi-Language",
}


def _safe_stream_role():
    """Return the current STT stream role ('primary'/'secondary') from the
    contextvar, or None when called outside a stream task (e.g. a worker thread
    whose fresh context has no role set)."""
    try:
        return STT_STREAM_ROLE.get()
    except Exception:
        return None


def _describe_stream(role) -> str:
    """Human description of the STT stream a detection came from, e.g.
    'Primary STT · Google Cloud STT · Malayalam'. Returns '' when the role is
    unknown (so callers can omit the suffix rather than show a wrong source)."""
    if role not in ("primary", "secondary"):
        return ""
    is_sec    = (role == "secondary")
    engine    = _stream_engine(is_secondary=is_sec)
    lang      = (SECONDARY_LANGUAGE if is_sec else PRIMARY_LANGUAGE) or "en"
    pos       = "Secondary STT" if is_sec else "Primary STT"
    eng_name  = _ENGINE_DISPLAY_NAMES.get(engine, (engine or "Unknown").title())
    lang_name = _LANG_DISPLAY_NAMES.get(lang, lang)
    return f"{pos} · {eng_name} · {lang_name}"


def _gcp_language_code(lang: str) -> str:
    """Map a short session language code to the full BCP-47 code GCP STT requires.

    GCP's RecognitionConfig rejects bare codes like "en" or "hi"; it needs
    region-qualified codes like "en-US" or "hi-IN".  Unknown codes are passed
    through unchanged so non-Latin script codes (e.g. "cmn-Hans-CN") work too.
    """
    _MAP = {
        "en":    "en-US",
        "hi":    "hi-IN",
        "ml":    "ml-IN",
        "ta":    "ta-IN",
        "te":    "te-IN",
        "kn":    "kn-IN",
        "mr":    "mr-IN",
        "multi": "en-US",   # GCP has no single universal auto-detect mode
    }
    lang = (lang or "en").lower().strip()
    return _MAP.get(lang, lang)


def _gcp_language_config(lang: str) -> dict:
    """Build the GCP language settings for a VerseView short language code.

    Returns a dict with:
        language_code               – primary BCP-47 code GCP recognises with
        alternative_language_codes  – extra BCP-47 codes for multi-language mode
                                      (empty list for single-language modes)

    GCP streaming has no universal auto-detect language, so "Multi-Language"
    mode is implemented with GCP's documented multi-language mechanism: one
    primary language_code plus up to three alternative_language_codes.  We cover
    the three languages VerseView supports (English, Hindi, Malayalam), so GCP
    detects which of them is being spoken per utterance instead of being locked
    to a single hardcoded language.
    """
    lang = (lang or "en").lower().strip()
    if lang == "multi":
        return {
            "language_code": "en-US",
            "alternative_language_codes": ["hi-IN", "ml-IN"],
        }
    return {
        "language_code": _gcp_language_code(lang),
        "alternative_language_codes": [],
    }


def _mark_sarvam_backup_active():
    """Called by SarvamProvider once it falls back from the primary to the backup
    key, so the rest of the app can see which key is live this session."""
    global _sarvam_using_backup
    _sarvam_using_backup = True
    logger.info("🔁 Sarvam is now using the backup key for the rest of this session.")


def build_stt_provider(engine_name: str, controller, is_secondary: bool = False):
    engine_name = (engine_name or "deepgram").lower().strip()
    tag = _stt_tag(engine_name, is_secondary)

    if engine_name == "deepgram":
        return DeepgramProvider({
            "api_key":  DEEPGRAM_API_KEY,
            "language": SECONDARY_DEEPGRAM_LANGUAGE if is_secondary else DEEPGRAM_LANGUAGE,
            "model":    SECONDARY_DEEPGRAM_MODEL    if is_secondary else DEEPGRAM_MODEL,
            "rate":     RATE,
            "chunk":    CHUNK,
            "tag":      tag,
        })

    if engine_name == "assemblyai":
        return AssemblyAIProvider({
            "api_key":     ASSEMBLYAI_API_KEY,
            "language":    (SECONDARY_LANGUAGE or "en") if is_secondary else AAI_LANGUAGE,
            "turn_cutoff": AAI_TURN_CUTOFF_SEC,
            "rate":        RATE,
            "chunk":       CHUNK,
            "tag":         tag,
        })

    if engine_name == "sarvam":
        return SarvamProvider({
            "api_key":        SARVAM_API_KEY,
            # Backup/personal key — the provider switches to it (once per session)
            # if the primary key hits a credit/quota error, then notifies us via
            # on_key_switch so _sarvam_using_backup reflects the live key.
            "api_key_backup": SARVAM_API_KEY_BACKUP,
            "on_key_switch":  _mark_sarvam_backup_active,
            "language_code":  SARVAM_LANGUAGE,
            "transliteration": MALAYALAM_TRANSLITERATION and ((SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) == "ml"),
            "rate":           RATE,
            "chunk":          CHUNK,
            "tag":            tag,
            # Pass the degenerate-chunk guard so the provider can filter
            # hallucination garbage before making a translation API call.
            "drop_fn":        _drop_if_degenerate,
        })

    if engine_name == "gladia":
        language = (SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) or "en"
        return GladiaProvider({
            "api_key":  GLADIA_API_KEY,
            "language": language,
            "region": GLADIA_REGION,
            "rate":     RATE,
            "chunk":    CHUNK,
            "tag":      tag,
        })

    if engine_name == "gcp":
        # Primary uses the canonical session language (PRIMARY_LANGUAGE); the
        # secondary stream uses its own language.  Both are short codes
        # ("en" | "hi" | "ml" | "multi") that _gcp_language_config maps to GCP
        # BCP-47 codes — wiring real multi-language recognition (primary +
        # alternative_language_codes) when the mode is "multi".
        _lang = (SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) or "en"
        _gcfg = _gcp_language_config(_lang)
        # Interim flush is a Malayalam-only mitigation for GCP letting long
        # continuous speech run on without a natural-pause final.  Other GCP
        # languages (en/hi/multi) keep the original wait-for-final behaviour, so
        # this never changes English/Hindi or any non-GCP engine.
        _gcp_flush = GCP_INTERIM_FLUSH_SEC if _lang == "ml" else 0
        return GoogleCloudProvider({
            "credentials_path":           GCP_CREDENTIALS_PATH,
            "language_code":              _gcfg["language_code"],
            "alternative_language_codes": _gcfg["alternative_language_codes"],
            "rate":                       RATE,
            "chunk":                      CHUNK,
            "tag":                        tag,
            "interim_flush_sec":          _gcp_flush,
        })

    if engine_name == "local_whisper":
        from whisper_server_manager import ensure_whisper_server
        lang = (SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) or "en"
        endpoint = ensure_whisper_server(language=lang)
        return LocalWhisperProvider({
            "endpoint": endpoint,
            "language": "" if lang == "multi" else lang,
            "rate":     RATE,
            "chunk":    CHUNK,
            "tag":      tag,
        })

    if engine_name == "azure":
        language = (SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) or "en"
        return AzureSpeechProvider({"api_key": AZURE_SPEECH_KEY, "region": AZURE_SPEECH_REGION,
                                    "language": language, "rate": RATE, "chunk": CHUNK, "tag": tag})
    if engine_name == "ai4bharat":
        language = (SECONDARY_LANGUAGE if is_secondary else PRIMARY_LANGUAGE) or "en"
        return AI4BharatProvider({"model_path": AI4BHARAT_MODEL_PATH, "language": language,
                                  "rate": RATE, "chunk": CHUNK, "tag": tag})

    logger.error(f"❌ Unsupported STT engine '{engine_name}' — no provider built. "
                 "Check engine setting in Advanced Settings.")
    raise ValueError(f"Unsupported STT engine: {engine_name}")


def build_stt_provider_for_settings(values: dict, is_secondary: bool = False):
    """Stage a provider from a saved settings snapshot without mutating active globals."""
    lang_name = values.get('secondary_language') if is_secondary else values.get('language')
    language = {'English': 'en', 'Malayalam': 'ml', 'Hindi': 'hi', 'Multi-Language': 'multi',
                'Hindi Nova-3': 'hi', 'Hindi Sarvam AI': 'hi'}.get(lang_name, lang_name or 'en')
    raw_provider = values.get('secondary_stt_engine' if is_secondary else 'stt_engine') or 'deepgram'
    engine_name = 'assemblyai' if raw_provider.startswith('assemblyai') else raw_provider
    rate, chunk = values.get('rate', RATE), values.get('chunk', CHUNK)
    tag = _stt_tag(engine_name, is_secondary)
    if engine_name == 'deepgram':
        model_key = 'secondary_stt_model' if is_secondary else 'stt_model'
        model = values.get(model_key) if values.get(model_key) in ('nova-3', 'nova-2') else 'nova-3'
        return DeepgramProvider({'api_key': values.get('deepgram_api_key', ''), 'language': 'en' if language == 'ml' else language,
                                 'model': model, 'rate': rate, 'chunk': chunk, 'tag': tag})
    if engine_name == 'assemblyai':
        return AssemblyAIProvider({'api_key': values.get('assemblyai_api_key', ''),
            'language': ('multi' if raw_provider == 'assemblyai_multilingual' else language),
            'turn_cutoff': values.get('aai_turn_cutoff', AAI_TURN_CUTOFF_SEC), 'rate': rate, 'chunk': chunk, 'tag': tag})
    if engine_name == 'sarvam':
        return SarvamProvider({'api_key': values.get('sarvam_api_key', ''),
            'api_key_backup': values.get('sarvam_api_key_backup', ''), 'on_key_switch': _mark_sarvam_backup_active,
            'language_code': 'ml-IN' if language == 'ml' else 'hi-IN',
            'transliteration': values.get('malayalam_transliteration') is True and language == 'ml',
            'rate': rate, 'chunk': chunk, 'tag': tag, 'drop_fn': _drop_if_degenerate})
    if engine_name == 'gladia':
        return GladiaProvider({'api_key': values.get('gladia_api_key', ''), 'language': language,
                               'region': values.get('gladia_region', 'eu1'),
                               'rate': rate, 'chunk': chunk, 'tag': tag})
    if engine_name == 'gcp':
        gcfg = _gcp_language_config(language)
        return GoogleCloudProvider({'credentials_path': values.get('gcp_credentials_path', GCP_CREDENTIALS_PATH),
            'language_code': gcfg['language_code'], 'alternative_language_codes': gcfg['alternative_language_codes'],
            'rate': rate, 'chunk': chunk, 'tag': tag,
            'interim_flush_sec': values.get('gcp_interim_flush', GCP_INTERIM_FLUSH_SEC) if language == 'ml' else 0})
    if engine_name == 'local_whisper':
        from whisper_server_manager import ensure_whisper_server
        endpoint = ensure_whisper_server(language=language)
        return LocalWhisperProvider({'endpoint': endpoint, 'language': '' if language == 'multi' else language,
                                     'rate': rate, 'chunk': chunk, 'tag': tag})
    if engine_name == 'azure':
        return AzureSpeechProvider({'api_key': values.get('azure_speech_key', ''),
            'region': values.get('azure_speech_region', ''), 'language': language,
            'rate': rate, 'chunk': chunk, 'tag': tag})
    if engine_name == 'ai4bharat':
        return AI4BharatProvider({'model_path': values.get('ai4bharat_model_path', ''),
            'language': language, 'rate': rate, 'chunk': chunk, 'tag': tag})
    raise ValueError(f'Unsupported STT provider: {engine_name}')


def test_ai4bharat_model(model_path):
    """Load an explicitly selected local NeMo artifact without downloading."""
    from stt_providers.ai4bharat_provider import load_local_model
    model = load_local_model(model_path)
    del model
    return True, 'Local AI4Bharat NeMo model loaded successfully on CPU. No audio was captured or sent.'



# ── MAIN ──────────────────────────────────────────────────────────────────────
async def _connect_verseview(controller):
    """One bounded connection sequence; public progress contains no raw errors."""
    connected = False
    for attempt in range(1, 6):
        logger.info(f"Connection attempt {attempt}/5...")
        if stop_event.is_set():  # type: ignore
            logger.info("Stop requested — aborting connection.")
            _observer_emit('remote_connection', status='cancelled', attempt=attempt)
            _observer_emit("state", state="stopped")
            return False
        _observer_emit('remote_connection', status='connecting', attempt=attempt)
        success = controller.connect()
        if stop_event.is_set():  # type: ignore
            _observer_emit('remote_connection', status='cancelled', attempt=attempt)
            _observer_emit("state", state="stopped")
            return False
        if success:
            connected = True
            _observer_emit('remote_connection', status='connected', attempt=attempt)
            break
        if attempt < 5:
            logger.warning("Retrying in 5s...")
            _observer_emit('remote_connection', status='retrying', attempt=attempt,
                           reason=getattr(controller, 'connection_failure', ''), retry_seconds=5)
            await asyncio.sleep(5)

    if not connected:
        logger.error("Could not connect to VerseView after 5 attempts.")
        _observer_emit('remote_connection', status='failed', attempt=5,
                       reason=getattr(controller, 'connection_failure', ''))
        _observer_emit("state", state="connection_failed")
        return False

    return True


async def main():
    global stop_event, engine_loop, _controller, _stream_tasks
    _observer_emit("state", state="starting")
    stop_event  = asyncio.Event()
    engine_loop = asyncio.get_event_loop()

    panic_listener = None

    if IS_WINDOWS and PANIC_KEY:
        try:
            from pynput import keyboard as pynput_kb

            def on_press(key):
                try:
                    k = key.char
                except AttributeError:
                    k = key.name
                if k == PANIC_KEY:
                    trigger_panic()

            panic_listener = pynput_kb.Listener(on_press=on_press)
            panic_listener.daemon = True
            panic_listener.start()
            logger.info(f"🚨 Panic key active: '{PANIC_KEY}'")
        except Exception as e:
            logger.warning(f"⚠️ Could not bind panic key: {e}")
    elif not IS_WINDOWS:
        logger.info("🚨 macOS: use Shift+Escape in the app window")

    _controller = VerseController()
    connected   = False

    # Perform ChromeDriver version reconciliation once before the connection loop.
    # This prevents "session not created" errors when Chrome auto-updates.
    reconcile_chromedriver_cache()

    if not await _connect_verseview(_controller):
        return

    # ── Start Discord-bot bridge (port 50011) ─────────────────────────────────
    if BOT_BRIDGE_ENABLED and _start_bot_bridge is not None:
        try:
            _start_bot_bridge(_controller, port=50011, gui_app=_gui_app)
            logger.info("Bot bridge started — controller injected")
            if BRIDGE_READY_CALLBACK:
                BRIDGE_READY_CALLBACK()
        except Exception as _bridge_err:
            logger.warning(f"⚠️ Bot bridge failed to start: {_bridge_err}")

    logger.info("=" * 60)
    logger.info("🚀 VerseView Live Started")
    if USE_SARVAM:
        _engine_label = "Sarvam AI (Malayalam)"
    elif STT_ENGINE == "assemblyai":
        _engine_label = (
            "AssemblyAI Universal-3 Multilingual"
            if AAI_LANGUAGE in ("hi", "ml", "multi")
            else "AssemblyAI Universal-3 Pro"
        )
    elif STT_ENGINE == "gladia":
        _engine_label = "Gladia"
    elif STT_ENGINE == "gcp":
        _gcfg = _gcp_language_config(PRIMARY_LANGUAGE or "en")
        if _gcfg["alternative_language_codes"]:
            _engine_label = (
                f"Google Cloud STT (multi-language: {_gcfg['language_code']} + "
                f"{', '.join(_gcfg['alternative_language_codes'])})"
            )
        else:
            _engine_label = f"Google Cloud STT ({_gcfg['language_code']})"
    elif STT_ENGINE == "local_whisper":
        _engine_label = "Local Whisper (placeholder)"
    else:
        _engine_label = "Deepgram"
    logger.info(f"   Engine: {_engine_label}")
    logger.info("=" * 60)


    try:
        points_task   = asyncio.create_task(live_points_loop())
        watchdog_task = asyncio.create_task(_silence_watchdog())

        # ── Contextual Verse Watcher driver ───────────────────────────────────
        # Runs alongside live_points_loop; ticks on its own cadence and offloads
        # every LLM call to a thread executor, so it never blocks this loop or the
        # STT streams. Dormant/no-op if the watcher wasn't built.
        watcher_task = None
        if _verse_watcher is not None:
            watcher_task = asyncio.create_task(_verse_watcher.run(stop_event))

        # ── Primary stream task ───────────────────────────────────────────────
        primary_task = launch_stt_task(_controller, is_secondary=False)
        _stream_tasks['primary'] = primary_task

        # ── Optional secondary stream task ────────────────────────────────────
        secondary_task = None
        if DUAL_STT_ENABLED and SECONDARY_LANGUAGE:
            secondary_task = launch_stt_task(_controller, is_secondary=True)
            _stream_tasks['secondary'] = secondary_task
            logger.info(
                f"🌐 Secondary STT stream started (lang={SECONDARY_LANGUAGE}, engine={SECONDARY_STT_ENGINE})"
            )

        # Wait for stop signal, then cancel all stream tasks
        _observer_emit("state", state="running")
        await stop_event.wait()
        await cancel_active_stt_tasks()
    finally:
        # BUG 2: Set shutdown flag FIRST so background threads can see it and exit
        _shutdown_flag.set()
        _clear_dual_explicit_pending("Engine stopped before stream arbitration resolved")
        _cancel_vtc("Engine stopped")
        with verse_queue_lock:
            _clear_verse_queue("Engine stopped")
        # Join all active background threads with timeout before tearing down shared resources
        for _bg_t in list(_active_bg_threads):
            try:
                _bg_t.join(timeout=2)
            except Exception:
                pass
        _active_bg_threads.clear()

        try:
            from whisper_server_manager import stop_whisper_server
            stop_whisper_server()
        except Exception:
            pass

        try:
            points_task.cancel()
        except Exception:
            pass
        try:
            watchdog_task.cancel()
        except Exception:
            pass
        try:
            if watcher_task is not None:
                watcher_task.cancel()
        except Exception:
            pass
        if panic_listener:
            try:
                panic_listener.stop()
            except Exception:
                pass
        if _controller:
            try:
                _controller.cleanup()
            except Exception:
                pass
        _controller = None
        logger.info(f"📊 LLM calls: {LLM_CALL_COUNT}")
        logger.info("Shutdown complete")
        _observer_emit("state", state="stopped")
        _discord_live_log.stop()


if __name__ == "__main__":
    asyncio.run(main())
