# AI providers: subscriptions, APIs, routing and fallbacks

Printport can use several AI providers at once. You choose which one handles each task, what to try when it is unavailable, and whether a separately billed API may ever be used automatically.

## Providers and billing

| Provider type | Sign-in | Who pays | Module |
|---|---|---|---|
| **ChatGPT plan** | Continue with ChatGPT (OpenAI's official Sign in with ChatGPT; see `CHATGPT-SIGNIN.md`) | Included in your ChatGPT Plus or Pro plan; no API bill | `services/printport_chatgpt/` + `ai.py` |
| **Anthropic API (Claude)** | API key from the Claude Console | Billed per token to the key's Console organisation | `ai_anthropic.py` |
| **Ollama** | None (your own server) | Free; photos stay on your network | `ai.py` |
| **OpenAI API** | API key | Billed per request to your OpenAI Platform account | `ai.py` |
| **OpenAI-compatible** | Optional key | Whatever that endpoint charges (treated as billed) | `ai.py` |

Settings shows the billing class as a pill on every provider, in the provider form, in comparisons and in the usage table.

## Claude: API yes, subscription no

**What Printport supports:** a native Anthropic API provider.
- It uses the official `anthropic` Python SDK (pinned) against the Messages API, with no OpenAI-compatible proxy.
- **Authentication:** an API key, stored encrypted (Fernet) like every other provider key. It is never returned to the browser, logs, history or errors, and is passed to the SDK explicitly, so no environment variable or local profile is ever used.
- **Models:** discovered through the Models API (paginated), with each model's capabilities. `image_input` drives the vision dropdown and check; `structured_outputs` and `effort` decide the request options.
- **Default model:** Claude Opus 5.5 when listed, otherwise the newest listed model.
- **Inference:** text and multiple images in one request, with the images placed before the question.
  - Structured output uses `output_config.format`, with Printport's schemas converted to the supported subset (`strict_schema`).
  - Effort is `low`, because this is extraction rather than open-ended reasoning.
  - Models without structured outputs get the schema in the prompt instead.
- **Recorded per request:** timing, token usage and Anthropic's request ID.
- **Error mapping:**

| Error | Treatment |
|---|---|
| Rate limit (429, honouring `retry-after`) | Short pause |
| Overloaded (529) | Short pause |
| Spend limit or billing (402) | Limit pause |
| Rejected key (401) | Credential pause |
| Refusal (`stop_reason: refusal`) | Reported; not retried |
| Unknown model (404) | Reported; reload the model list |

**What Printport does not do: use a Claude Free, Pro, Max or Ultra subscription.** Anthropic's current terms rule it out for an application like Printport, as of 2026-12-02:

- *Legal and compliance*, "Authentication and credential use" (code.claude.com/docs/en/legal-and-compliance):
  - *"OAuth authentication is intended exclusively for purchasers of Claude Free, Pro, Max, Ultra, Team, and Enterprise subscription plans and is designed to support ordinary use of Claude Code and other native Anthropic applications."*
  - *"Developers building products or services that interact with Claude's capabilities, including those using the Agent SDK, should use API key authentication … Anthropic does not permit third-party developers to offer Claude.ai login into their own applications, or to route requests through Free, Pro, Max, or Ultra plan credentials on behalf of their users. Moreover, developers may not collect, store, or intermediate Claude.ai credentials or session tokens."*
  - *"Advertised usage limits for Pro, Max, and Ultra plans assume ordinary, individual usage of Claude Code and the Agent SDK."*
- *Agent SDK overview* (code.claude.com/docs/en/agent-sdk/overview): *"Unless previously approved, Anthropic does not allow third party developers to offer claude.ai login or rate limits for their products, including agents built on the Claude Agent SDK. Use the API key authentication methods described in the Quickstart instead."*
  - The Agent SDK is governed by the Commercial Terms, *"including when you use it to power products and services."*

**How these apply to Printport:**
- **Running the unmodified Claude Code CLI or Agent SDK in the Printport container,** signed in with your subscription, would make Claude Code an automated inference backend for another application. That is not "ordinary, individual usage". It would also mean Printport storing or intermediating claude.ai session tokens, which the terms forbid.
  - The terms do allow an end user to sign in to the unmodified Claude Code binary hosted by a platform. That covers *you using Claude Code*, not Printport calling Claude through it.
  - Successful authentication would not change this: being able to sign in is not permission to use the subscription for app inference.
- **Extracting Claude Code credentials, reusing browser sessions or impersonating Anthropic's clients** is not permitted and is not done.
- **The only sanctioned route to subscription-style billing** is Anthropic's prior approval (contact sales, as both pages say). If that is ever granted, it would become a separate provider type next to the API provider, the way the ChatGPT plan sits next to the OpenAI API.
- **Practical consequence:** Claude in Printport is billed per request. Routing keeps it from being used automatically unless you allow it (see below). Your subscriptions are the ChatGPT plan, used through OpenAI's official app sign-in, and your own Ollama.

## Routing, fallbacks and the billing guard
Settings → AI providers → **Which provider does what** controls routing (`ai_router.py`, setting `ai_routing`).

- **Default provider:** used for every task without its own choice.
  - Without any routing, the earlier behaviour applies: the first enabled provider for the purpose, by priority.
- **Per task (optional):** photo identification, product page identification, specification research, label reading and print profiles can each name a provider and a model.
- **Fallback order:** up to 5 providers, tried in order when the task's provider fails or is paused.
- **Billing guard:**
  - An *automatic* switch never goes to a separately billed provider (`api` or `unknown` billing). There is no setting that allows it: a billed provider in the fallback list is always skipped there. To use one, choose it as the default, for a task, or for a single request.
  - A billed provider you chose yourself as the default or for a task is used as chosen, because there is no automatic switch involved.
  - A request that names a provider explicitly (test bench, comparison) never falls back.
- **Recommended setup:**
  - ChatGPT plan as default.
  - Ollama as fallback.
  - The Claude API only when you choose it for a request or a comparison. Separately billed providers are never
    used as automatic fallbacks, so listing one as a fallback has no effect.

## Usage limits and pauses
When a provider fails, Printport pauses it (setting `ai_provider_state`) and sends requests to the next provider in the fallback order:

| Failure | Pause |
|---|---|
| **Usage or spend limit:** ChatGPT `subscription_sharing_usage_limit_exceeded`; Anthropic spend limit or billing | 30 minutes. OpenAI documents no reset time, so none is guessed. |
| **Temporarily unavailable:** 429, 503, 529 | The server's `retry-after`, else 60 s (5 s to 15 min) |
| **Sign-in or key rejected** | Until fixed (sign in again, new key, or **Resume now**) |

- A paused provider shows **Paused until …** with the reason and a **Resume now** button.
- A successful request, a passing Test or a new ChatGPT sign-in clears the pause.
- All documented Sign in with ChatGPT error codes are mapped in `services/printport_chatgpt/errors.py`, including `{"detail": …}` admission errors. OpenAI's request ID is kept.

## History, statistics and the cache
- **History:** every attempt is recorded in `ai_requests` (PostgreSQL `pp_ai_request`, schema v4, additive). This includes fallbacks, failures, cache hits, test-bench runs and comparisons.
  - Each row holds: task, provider, model, billing class, outcome, error code, time, tokens, the provider's request ID, and whether it was a fallback or a cache hit.
  - It never stores prompts, photos or answers.
- **Statistics:** Settings → **Usage and response times** shows, per provider and model:
  - requests and success rate;
  - average, median and 95th-percentile response time;
  - tokens in and out;
  - limits hit;
  - plus cache hits and fallbacks overall.
  - API: `GET /api/ai/stats?days=30` and `GET /api/ai/history`.
- **Cache:** results are cached for 30 days (`ai_results`).
  - Photo identifications: by image set.
  - Product pages: by URL and page content.
  - Specification research: by normalised manufacturer, product, material, colour and diameter.
  - **Refresh** (`refresh: true`) asks again.

## Comparing providers
**AI Import → Test a provider → Compare providers side by side** sends identical input to 2–4 chosen providers at once (`POST /api/ai/compare`).
- **Inputs:** photos, a product link, or a product description for specification research.
- **The table shows,** per provider:
  - every field;
  - time, with the fastest marked;
  - tokens;
  - billing;
  - per-field agreement: agree, differ, or answered by only some providers.
- **Not cached, proposed or saved.** Each run is recorded in the history under `compare` and audited. Comparisons never pause a provider.
- A billed provider in the selection shows a warning first.

## Specification research
`POST /api/ai/research/specs` (and **Research specifications** on the test bench, or below a test result):
- The model recalls the manufacturer's published values for a named product: nozzle and bed temperatures, density, diameter, weights, drying, maximum flow. Each value comes with a confidence level, and `product_known` is false when the model does not recognise the product.
- The answer appears beside the Open Filament Database and SpoolmanDB matches.
- These are **unverified suggestions**: no web access is used, and nothing is applied without your confirmation.

## Reusing the ChatGPT integration in other applications
`services/printport_chatgpt/` has no Printport imports (see its README). Another application:
1. calls `auth.configure(AppIdentity(...))` with its own name, credential-file format and helper template;
2. passes any store implementing `CredentialStore` (encrypted secrets plus settings);
3. uses `models.parse_models` / `default_models` for discovery and `errors.describe` for error handling.

Each application keeps its **own** OpenAI app registration and host ID. Credentials are never shared between applications.
