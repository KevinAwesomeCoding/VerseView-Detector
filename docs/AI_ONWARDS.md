# AI ONWARDS continuation

## Modes and guards

- **Auto** starts after an accepted single verse and checks fresh speech for the immediately following verse.
- **Explicit only** waits for a spoken “Onwards” request.
- **Suggest** runs the same classifier and asks the operator before it sends.
- **Off** disables continuation, including explicit requests.

An advance requires a strict structured `NEXT` result with confidence at least 0.92 and a contiguous quote of at least four alphabetic words that is present in the fresh transcript. The classifier compares both the displayed and next verse. Numbers, elapsed time, commentary, malformed output, provider tool calls and uncertain results cannot advance. Commentary suspends the chain. Range queues, mode changes, passage/manual delivery, stop and panic invalidate pending continuation work. Final delivery still goes through the normal `deliver_verse` guards, including Scripture-Read, Worship, hold, Verse Interrupt, deduplication and browser acceptance.

Each stream keeps its own transcript offset. With the English-preferred setting, a non-English candidate waits at most two seconds for the configured English stream, then runs as an independent fallback. The deadline does not extend when unrelated speech arrives. When a model call is already running, another stream's candidate waits in arrival order and receives its own comparison. Without shared utterance IDs, the app cannot prove whether two transcriptions represent the same speech; it does not merge their text or discard one based on a guessed match.

## Provider selection

`inherit` uses the existing verse-role route and its configured routing policy. Choosing Groq, Cerebras, Mistral, Local, DeepSeek or a custom endpoint selects that route directly; a failed explicit route does not silently switch providers. Provider charges, quotas and terms apply to the selected service. The session request limits cap VerseView calls; they do not replace provider limits.

DeepSeek uses its documented OpenAI-compatible Chat Completions API and `deepseek-flash` model by default. Cerebras uses its current shared-inference `qwen-3.8-27b` model rather than the retired `llama3.1-8b` ID. Mistral uses `mistral-small-latest`. Model names can be overridden where exposed. Custom endpoints require HTTPS except loopback local endpoints; credentials are sent only to the selected endpoint, redirects are disabled, and errors do not include credentials or response bodies.

## Freepi eligibility and data

Freepi is a separate opt-in route and is never a fallback. Before selecting it, review the linked official [Terms](https://freepi.ai/terms) and [Privacy and Ads documentation](https://freepi.ai/docs/ads-and-privacy). Freepi's [API documentation](https://freepi.ai/docs/api) describes first-turn consent and says prompts may be stored for advertising and model training, sold or licensed, or shared with third-party inference and advertising providers. Its terms identify API keys as personal-use keys and require prior written authorization for other use.

VerseView records the operator's review, external-consent and use-basis choices, but it cannot accept consent for anyone. The operator must complete any required consent directly with Freepi and confirm the applicable key-use basis. `personal` means one operator using their own key on their own copy of VerseView; church or organizational use requires `written_authorization` plus a recorded agreement reference, and stays disabled without one. No Freepi key is shipped with the app. See [the FreePI integration evaluation](FREEPI_ONWARDS_EVALUATION.md) for the authorization status and request draft. A generic synthetic `OK` probe must succeed before transcript excerpts can be sent, and a probe is required for each new listening session. Stop, new configuration, changed provider settings or failed/ambiguous provider responses invalidate readiness. If the provider requests consent or does not return the expected generic response, the probe fails closed; no sermon content is sent. If a later request returns an unexpected or ambiguous response, further Freepi calls are disabled immediately. VerseView does not execute provider-suggested actions or reply to consent prompts. A successful probe cannot guarantee future provider behavior or retract an excerpt already sent.

## Diagnostics

Structured session decisions record the mode, stream, selected/effective provider and model, current/next reference, request and outcome, confidence and evidence length, limits, suppressions and cancellation. Transcript excerpts, Bible text, prompts, credentials and consent text are not copied into those decision records. A browser command accepted event still does not prove the verse became visible in VerseVIEW.
