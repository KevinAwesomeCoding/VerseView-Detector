# AI Auto Mode provider research

Provider limits, catalogs, billing and terms change. This page records the
official sources reviewed for the Auto Mode work and separates published
ceilings from account-specific observations. It is not a live readiness check.

## Current review: 2026-12-30

### Groq

The public rate table lists the free-plan limits for `qwen/qwen3.8-27b` as
10 RPM, 100 RPD, 8K TPM and 200K TPD. Groq says limits are organization-level,
may vary by account, and exact limits appear in the account Limits page. The
response headers expose remaining daily requests and minute tokens. Auto Mode
must treat the public figures as ceilings and lower them when account evidence
or the operator's configured limits are lower.

Sources: [rate limits](https://console.groq.com/docs/rate-limits),
[Qwen 3.8 27B model](https://console.groq.com/docs/model/qwen/qwen3.8-27b).

### Cloudflare Workers AI

The prior English watcher default, `@cf/qwen/qwen3-30b-a3b-fp8`, was retired
on 2026-11-20. Cloudflare documents HTTP 410 / error code 5028 for retired
models. Do not retry that status as a temporary transport failure or silently
substitute a different model. Keep the saved selection visible and require the
operator to choose a replacement.

`@cf/ibm-granite/granite-4.0-h-micro` is in the current model catalog, supports
chat completions, has a 131K context window, and its model page does not require
a paid billing method. The current pricing table lists 1,542 input and 10,158
output neurons per million tokens. The shared free allocation is 10,000 neurons
per day and resets at 00:00 UTC. Neuron cost is an estimate; actual account
usage is authoritative when available. Do not offer models whose current docs
require paid billing as free-only Auto routes.

Sources: [retired model notice](https://developers.cloudflare.com/changelog/post/2026-11-05-planned-model-deprecations/),
[Granite model](https://developers.cloudflare.com/workers-ai/models/granite-4.0-h-micro/),
[Workers AI pricing and reset](https://developers.cloudflare.com/workers-ai/platform/pricing/).

### Gemini API

Model IDs currently listed include `gemini-3.5-flash-lite` and `gemini-3.8-flash`.
Google states quotas are set per project and vary by model and usage tier; a
client-side catalog ceiling cannot establish a user's available quota. Google's
terms for unpaid Gemini API use say submitted content and responses may be used
to provide, improve and develop products and machine-learning technologies;
human reviewers may process inputs and outputs. The terms say not to submit
sensitive, confidential or personal information to unpaid services. A role's
data permission must make this policy clear and block routes when the operator
cannot attest that submitted content is eligible.

Sources: [model catalog](https://ai.google.dev/gemini-api/docs/models),
[rate limits](https://ai.google.dev/gemini-api/docs/rate-limits),
[terms and data use](https://ai.google.dev/gemini-api/terms).

### OpenRouter free model variants

The `:free` suffix is a distinct catalog variant. A free model request can still
incur charges if paid fallbacks or paid add-ons are configured; Auto Mode must
only send exact `:free` IDs, with no provider-side paid fallback. Current public
limits are 20 RPM and 50 RPD, rising to 1,000 RPD after qualifying credit
purchases; the higher RPD limit must not be assumed from a key alone. Free-model
availability and provider limits vary. Confirm the selected model's current
privacy routing and require a privacy filter that rejects providers without
suitable logging/training terms. Do not use the random `openrouter/free` router
when an exact model identity is required for model-specific task validation.

Sources: [free variant behavior](https://openrouter.ai/docs/guides/routing/model-variants/free),
[limits and usage API](https://openrouter.ai/docs/api_reference/limits),
[free models catalog](https://openrouter.ai/collections/free-models/).

## Implementation constraints

- A key only proves that a string is configured. It does not prove free-plan
  entitlement, exact account quota, eligible use, or data permission.
- No startup catalog sweep or periodic provider polling. Cache only explicit
  connection checks and real response evidence; never place sermon text in a
  readiness probe.
- Distinguish published ceiling, server-reported remaining value, local estimate
  and unknown capacity in settings and diagnostics.
- No silent provider change. A negative/uncertain AI answer or privacy/consent
  block is final for that request; do not spend another route trying to overturn
  it.
- Local-only selection never falls through to a cloud provider.

## Auto Mode behavior

Auto Mode is opt-in per AI text feature and remains off for upgraded profiles.
The current role list is verse extraction and semantic verification, ONWARDS,
Contextual Watcher, Malayalam translation, Live Outline, and sermon notes and
summary. Speech recognition is not routed through this feature. Fixed routes,
disabled choices, ONWARDS mode, and saved provider credentials keep their
existing meaning unless the operator selects Auto for a specific role.

Each role has an ordered primary and at most one explicit fallback. A request
uses that fallback only for a transient transport/service failure, rate limit,
or a model-specific 404, within the original request deadline. Auth, permission,
quota, consent, context, malformed output, incomplete output, a negative or
uncertain model decision, and cancellation do not trigger another provider.
OpenRouter requests pin the exact `:free` model, deny provider data collection,
request zero data retention, and disable OpenRouter-side fallback. Those request
flags do not replace the separate provider terms and data-sharing review.

The local SQLite ledger reserves input and output estimates atomically across
roles and streams. Groq, Cloudflare, and OpenRouter use shared provider pools;
Gemini limits are counted per model. Gemini summary reserves both its token-count
and generation requests. Optional roles leave a proportional 10% request and
token reserve for verse and ONWARDS traffic. Groq response headers are shown as
provider-reported evidence; local rolling estimates and Cloudflare neuron use
remain estimates. The current Gemini and OpenRouter ceilings are safety bounds,
not claims about a particular account's actual quota. No provider health sweep
or transcript-bearing readiness call runs on startup.

Every selected role/provider pair has its own text-sharing acknowledgment.
Gemini also has a separate eligibility confirmation reflecting the unpaid API
terms. Local candidates require their own local-processing acknowledgment and
never send content to a provider unless the operator separately selected an
eligible cloud fallback. The operator must check the provider's current plan,
account quota, and terms; credentials alone do not prove free eligibility.
