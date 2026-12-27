# VerseView Detector Methods — Codex instructions

This directory is the current VerseView application and its Git repository. Follow the parent workspace's `AGENTS.md` when available; these instructions apply when this directory is opened directly in Codex.

## Before changing code
- Read `README.md` and the most relevant `docs/` files, then inspect the implementation and tests around the requested behavior.
- The README is currently minimal, so use current code and focused documentation as the source of truth. Do not infer that a historical plan or screenshot describes current behavior.
- Keep changes focused and preserve existing behavior outside the request, especially settings compatibility, provider interfaces, desktop UI behavior, and packaging.

## Project map
- `parse_reference_eng.py`, `parse_reference_ml.py`, `parse_reference_hindi.py`: reference parsers.
- `verse_match_benchmark.py`: matching benchmark support.
- `vv_gui.py`, `live_points_app.py`: desktop/live interfaces.
- `vv_streaming_master.py`, `vv_remote_control.py`: streaming and remote control.
- `stt_providers/`: speech recognition provider adapters.
- `desktop_*.py`, `desktop_backend.py`, `desktop_bot.py`: desktop workflows and support modules.
- `tests/`: automated tests.
- `docs/`: plans, audits, setup guides, and verification evidence.

## Safety and workflow
- Do not expose or commit credentials, API keys, or local settings. Inspect only the minimum needed and redact secrets from output.
- Avoid changing build artifacts, logs, caches, and evidence files unless requested.
- Do not run tests or builds unless the user asks. If requested, report the exact commands and outcomes.
- Do not commit, push, publish, or contact others unless explicitly requested.
- Explain changes and state assumptions plainly.
