# -*- coding: utf-8 -*-
"""
vv_shared — code shared by VerseView Main and VerseView Satellite.

PHASE 1 SCOPE: this package deliberately contains ONLY the wire protocol.
No STT providers, no microphone code, no LLM code, no parsers live here yet.
The STT provider extraction (stt_providers/ -> vv_shared/stt/) is Phase 2 work
and is intentionally NOT started: Main's existing imports and behaviour are
untouched by Phase 1.

Nothing in this package may import from the main application (vv_gui,
vv_streaming_master, settings, ...). The dependency arrow points one way only:
    Main      -> vv_shared
    Satellite -> vv_shared
That is what lets the Satellite app stay lightweight.
"""

from .protocol import PROTOCOL_VERSION

__all__ = ["PROTOCOL_VERSION"]
