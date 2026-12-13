# VerseView Detector

VerseView Detector recognizes spoken or streamed Bible references and resolves
them to verses. The Python application supports English, Malayalam, and Hindi
parsing, several speech-to-text providers, live streaming, and desktop/operator
workflows.

## Run from source

The Python desktop app requires Python 3.10 or newer. From this directory,
create an environment, install the listed dependencies, and launch the GUI:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe vv_gui.py
```

On macOS or Linux, create the environment with `python3 -m venv .venv`, then use
`./.venv/bin/python -m pip install -r requirements.txt` and
`./.venv/bin/python vv_gui.py`. Configure the speech provider, language, and
VerseVIEW control URL in the app before starting a live session. Provider
credentials may live in local settings or the managed credential store; do not
add local settings or credential files to Git.

## Code map

- `vv_gui.py` and `live_points_app.py` — desktop and live interfaces.
- `vv_streaming_master.py` and `vv_remote_control.py` — streaming, detection,
  presentation, and remote-control flows.
- `parse_reference_eng.py`, `parse_reference_ml.py`, and
  `parse_reference_hindi.py` — reference parsing and spoken-number handling.
- `bible_fetcher.py` — verse and chapter text retrieval through the configured
  Bible API sources.
- `stt_providers/` — speech-to-text provider adapters, including local Whisper.
- `desktop_*.py` and `desktop_backend.py` — desktop settings, operator, session,
  recovery, and backend workflows.
- `tests/` — automated tests. Run them only when the task requests verification.
- `docs/` — setup guidance, plans, audits, and verification records.

The Electron desktop companion is maintained separately in
[`desktop-preview/`](desktop-preview/README.md); its package scripts and scope
are documented there. It requires Node.js 22.12 or newer; from that directory,
run `npm ci` followed by `npm start` to launch the companion.

## Project notes

- Treat this directory as the active application. The parent workspace's
  `Normal Py files/` and `Old Stuff/` folders are historical or experimental.
- Read the relevant implementation and focused docs before changing behavior.
  Dated verification reports record what was checked at that time; they are not
  guarantees about the current source or packaged app.
- English book-name aliases include standard abbreviations from
  [Bible Gateway's book list](https://www.biblegateway.com/usage/linking/booklist/);
  the English aliases are shared into Malayalam and Hindi code-switch parsing.
- Malayalam and Hindi spellings, including selected short forms, are
  cross-checked against the [OpenBible.info language data](https://github.com/openbibleinfo/Bible-Passage-Reference-Parser-Languages),
  distributed under the [MIT license](https://github.com/openbibleinfo/Bible-Passage-Reference-Parser-Languages/blob/main/LICENSE.md).
  Malayalam headings also follow the [Open Malayalam Bible contents list](https://bibles.dbs.org/MALOMB/pdf/MALOMB.pdf#page=3).
- Reference parsing accepts a known book name directly followed by chapter
  digits (for example, `John3:16`, `യോഹന്നാൻ3:16`, or `यूहन्ना3:16`) and
  inserts the missing separator before normalizing the chapter and verse.
- Primary Multi-Language mode routes Malayalam or Devanagari script and
  recognized romanized Hindi/Malayalam references to the matching parser; other
  transcripts use the English parser. Each parser handles English book names
  for code-switching.
- In Malayalam code-switched and native references, a verse number needs an
  explicit separator (such as a colon or dash) or verse cue; an unmarked number
  after the chapter remains chapter-only, consistent with Hindi and default
  English parsing.
- Hindi parsing recognizes common romanized Hindi number words through 99 and
  hundred-plus forms through 199 when they are attached to explicit chapter or
  verse cues; it leaves the same words alone without a recognized book and cue.
- Deepgram Nova-3 can be selected for Malayalam (`ml`) in both primary and
  secondary streams; Malayalam uses its monolingual model route. See Deepgram's
  [model and language list](https://developers.deepgram.com/docs/models-languages-overview).
- Gladia uses the v2 live-session API. Its API URL is configurable in Advanced
  Settings and defaults to the EU endpoint; the provider selects Solaria 1 for
  Malayalam or multilingual sessions because Solaria 3 does not list Malayalam.
  See Gladia's [migration guide](https://eu.docs.gladia.io/migrations/from-v1/)
  and [supported languages](https://eu.docs.gladia.io/languages/supported-languages/).
  Live rates vary by model; check [current pricing](https://www.gladia.io/pricing)
  before using Gladia for long sessions.
- AssemblyAI uses STT-3.7 Realtime for live transcription. Its realtime model
  supports Hindi and code-switching across 32 languages; Malayalam is not
  listed, so Malayalam streams should use another provider. AssemblyAI output
  uses the script-aware parser even when English is the selected base language.
  The saved multilingual choice also enables per-turn language reporting. See
  AssemblyAI's [current realtime model guidance](https://www.assemblyai.com/blog/introducing-assemblyai-stt-3-7).
- Local settings may contain credentials. Do not share or commit them.
- The translation selector includes BSB (Berean Standard Bible), retrieved from
  HelloAO using its `BSB` catalog ID. The [publisher's licensing terms](https://berean.bible/licensing.htm)
  dedicate the text to the public domain; attribution is appreciated but not
  required.
- Local Whisper can start its managed server when the endpoint is blank; a
  configured URL continues to select a custom compatible speech server. The
  managed server installs [faster-whisper-server](https://pypi.org/project/faster-whisper-server/)
  and downloads the language model on first use. The managed server binds to
  loopback because VerseView only needs a local connection. Packaged app users
  also need Python 3.10 or newer available on `PATH` for that managed install;
  a custom compatible endpoint does not use the managed installer. When both live
  streams use the managed server for different languages, they share its
  multilingual checkpoint while each stream retains its own language hint.
  Transcription requests include the server model ID; custom OpenAI-compatible
  endpoints default to `whisper-1`.
