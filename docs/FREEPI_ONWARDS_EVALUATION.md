# FreePI ONWARDS integration evaluation

Reviewed 2026-12-28 against:
- https://freepi.ai/terms (Terms, effective 2026-12-11)
- https://freepi.ai/docs/api
- https://freepi.ai/docs/ads-and-privacy

## Checkout status before changes

Both folders are Git worktrees of the same repository (`KevinAwesomeCoding/VerseView-Detector`):

| Folder | Branch at inspection | Commit | ONWARDS AI present |
|---|---|---|---|
| `VerseView Detector Methods` | `codex/detector-methods` | `60a5bc8` | No |
| `Verse Detector App` | `codex/detector-context-guard` | `629fa25` (= `origin/main`) | Yes |

`Verse Detector App` was the source of truth for this work: it is the newer branch and matches `origin/main`, which already contains the `codex/ai-onwards` work (`8c46809`). Changes were made there only. `VerseView Detector Methods` still sits on the older feature branch and was not touched.

## Findings

### 1. Will FreePI grant written authorization for church or organizational use?

Not determinable from the published documents. The Terms require a separate written agreement **before** any other use begins and direct such requests to `legal@freepi.ai`. There is no self-service grant, no published authorization form, and no statement that churches or organizations are pre-approved. Until FreePI replies in writing, the answer must be treated as **not authorized**. A request email draft is in the appendix.

### 2. Is a per-operator key allowed through VerseView?

Only in the narrow personal-use case: a single operator running VerseView on their own computer for their own use, entering their own key that is never shared, embedded, or distributed. It is not clearly settled whether making VerseView the client that uses the key constitutes "putting a key behind an app"; the Terms name "an app, proxy, or service used by other people", so the conservative reading is:

- **Personal single-operator use**: allowed as personal use, provided the operator completes FreePI's own first-session consent and does not share the key.
- **Church / organizational / multi-operator use, or a key packaged in or distributed with VerseView**: requires prior written authorization from FreePI, regardless of who owns the key.

The app therefore now requires a recorded authorization reference whenever the operator selects "prior written authorization", and presents personal use as "single operator, own key only".

### 3. Required disclosure, consent flow, key handling, and provider behavior

- **Disclosure**: the operator must be told that prompts, excerpts, and responses may be stored as traces, used for training, shared or licensed/sold, and that ad excerpts may go to an advertising partner. VerseView shows this notice and links the Terms and Ads/Privacy pages.
- **Consent**: FreePI's consent is a first-turn/first-session exchange with FreePI itself. VerseView never accepts it on the operator's behalf; the operator must complete it directly with FreePI and confirm that fact with a separate toggle.
- **Key handling**: keys are write-only, never rendered back in settings snapshots, and never committed. No FreePI key is bundled in source, settings defaults, or the installer.
- **Provider behavior**: ONWARDS is a separate opt-in provider (`onwards_provider = freepi`), never a fallback. A synthetic `OK` probe is required once per session; readiness is cleared on session start, config change, ambiguous replies, tool calls, or malformed output. On any of those, the provider disables itself for the session instead of continuing.

### 4. Can consent be respected without auto-replying or sending sermon text early?

Yes, and the implementation does. The probe message is the fixed string `Reply with exactly the single word OK.`; no transcript, verse text, or reference is included. The request is not retried on a consent-like or non-`OK` reply. A consent prompt is treated as failure (`synthetic_probe` returns false / `completion_text` rejects) and the provider is disabled; no confirmation is ever sent. Real excerpt classification only runs after the operator's explicit consent confirmation and a successful synthetic probe.

### 5. If authorization is unavailable

Shared/organizational FreePI use stays disabled. The UI blocks it without an authorization reference, the settings layer rejects it, and the engine treats `written_authorization` with an empty reference as `unset`. Other ONWARDS providers are untouched and no silent switch happens.

## Residual limits

- A synthetic probe proves only that the endpoint answered `OK` to a fixed string; it does not prove what FreePI does with later requests and cannot recall excerpts already sent.
- The exact scope of "personal use" versus "app used by other people" is FreePI's call; the authorization request asks them to confirm or correct it in writing.

## Appendix: authorization request draft

Send from the VerseView maintainer's address to `legal@freepi.ai`:

> Subject: Written authorization request: VerseView ONWARDS feature using FreePI API
>
> Hello FreePI team,
>
> I maintain VerseView Detector, a desktop application used by churches to detect and display Bible verses during services. We are evaluating an optional, opt-in ONWARDS continuation feature that would call FreePI's OpenAI-compatible endpoint only when an operator enables it, supplies their own API key, reviews your Terms, and completes any consent FreePI requires directly with FreePI.
>
> We do not plan to bundle or share keys. We are not requesting a key from you.
>
> Please confirm in writing:
> 1. Whether an operator using their own key through the VerseView desktop application qualifies as personal use under your Terms, or whether VerseView needs a written agreement.
> 2. Whether use by a church, or distribution of the feature to multiple operators, requires a separate written agreement; if so, what terms and process apply.
> 3. Any additional disclosure, consent, retention, or attribution requirements you require for this use.
> 4. Whether the opt-in flow we describe (operator completes your first-session consent directly; VerseView never auto-accepts it; synthetic probe only before any content) is acceptable.
>
> Until we receive your written response, we will keep shared and organizational use of the FreePI route disabled.
>
> Thank you.
