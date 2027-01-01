"""Pure policies for per-stream lifecycle and callback ownership."""

STREAM_ROLES = frozenset(("primary", "secondary"))
STREAM_LIFECYCLE_STATES = frozenset((
    "configured", "disabled", "starting", "capture_ready", "connecting",
    "connected", "receiving_audio", "transcript_received", "reconnecting",
    "degraded", "failed", "stopped",
))
_PENDING_STATES = frozenset(("starting", "capture_ready", "connecting", "reconnecting", "degraded"))
_ACTIVE_STATES = frozenset(("connected", "receiving_audio", "transcript_received"))


def valid_stream_lifecycle_state(role, state):
    return role in STREAM_ROLES and state in STREAM_LIFECYCLE_STATES


def stream_generation_is_current(role, generation, generations):
    return role in STREAM_ROLES and generation == generations.get(role)


def stream_callback_is_current(role, generation, generations, stop_event):
    return (stream_generation_is_current(role, generation, generations)
            and stop_event is not None and not stop_event.is_set())


def capture_timeout_expired(now, started, roles, states, last_audio, timeout):
    """Return whether every active capture is stale, excluding pending retries."""
    if timeout <= 0 or any(state in _PENDING_STATES for state in states.values()):
        return False
    active_roles = [role for role in roles if states.get(role) in _ACTIVE_STATES]
    return bool(active_roles) and all(
        now - (last_audio.get(role) if last_audio.get(role) is not None else started) > timeout
        for role in active_roles)
