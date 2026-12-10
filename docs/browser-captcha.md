# Experimental browser CAPTCHA mode

Use `--solve-captcha` to keep Playwright's browser session while requesting
solutions from the configured 2Captcha provider. This is an explicit,
experimental option for **top-serveurs.net** (Turnstile),
**serveur-prive.net** (MTCaptcha), and **serveur-minecraft.com**
(standard reCAPTCHA v2). Headless and visible Chromium-based
browsers use the same workflow. Configuring a provider alone does not enable paid
tasks. Scheduler opt-in additionally requires an explicit task limit. This mode
cannot be combined with `--http`.

The successful Top-Serveurs live run used **Brave headless through Playwright**.
It runs a browser in the background; it is not the separate HTTP prototype.
The rollout goal is this automated 2Captcha workflow across the sites, with
serveur-prive.net reworked before continuing to the remaining priority sites.

## Limits and behavior

| Command | Maximum provider tasks | Vote behavior |
| --- | --- | --- |
| `inspect PROJECT --solve-captcha` | One browser page challenge | Never fills the nickname, solves the form widget, submits, or records a vote |
| `vote PROJECT --solve-captcha` | One page challenge and one form widget | Fills the nickname, completes verification, then submits once when ready |
| `vote PROJECT --solve-captcha --retry-csrf` | One page challenge and at most two form widgets | On serveur-minecraft.com only, permits one retry after a confirmed CSRF rejection and a new native form |
| `run --solve-captcha --max-captcha-tasks N` | N attempts across the whole invocation; the per-vote limits still apply | Processes selected due projects until interrupted or the budget is exhausted |

If the page is already accessible, inspection makes no provider request. A vote
can use zero, one, or two tasks depending on the page. Provider errors, timeouts,
ambiguous captures and rejected verification stop the run. There is no automatic
paid retry by default or fallback to another route. A timed-out task may still be charged.
`--force` only retries local blocked states; existing cooldowns and unresolved
submission journals still apply.

`--retry-csrf` explicitly allows one additional form task, so a vote may use
up to three tasks if it also encounters a page challenge. It requires
`--solve-captcha`. The scheduler accepts the same flag but always respects its
existing `--max-captcha-tasks N` ceiling; recovery does not increase that budget.
Other sites retain their existing limits.

Recovery requires the exact serveur-minecraft CSRF rejection, one completed
HTML POST with no challenge or failed-request ambiguity, and a complete native
form returned on the same URL. The bridge requires a different CAPTCHA document
and an unused widget before rearming. It keeps the same context, identity, and
proxy route, fills the returned form, solves a fresh CAPTCHA, and submits once.
The retry waits for a new document so the old error banner cannot finalize
the new attempt. It stops after a second rejection or any uncertain outcome. A budget/provider
failure before the second POST leaves the first attempt explicitly rejected;
uncertainty after a second POST retains the unresolved-execution guard.
Both POSTs belong to one execution/history entry, with `submission_attempts`
and `csrf_retries` metadata. Only confirmed success schedules the vote cooldown.

## Read-only proxy browser diagnostic

After `auto-vote proxies test NAME` confirms basic HTTP connectivity, run:

```powershell
uv run --locked python -m tools.proxy_browser_probe NAME `
    "https://serveur-minecraft.com/123" --channel brave
```

Use the real numeric page URL and an existing enabled HTTP proxy profile. The
probe reads its secret from the keyring without changing project assignments,
proxy health, eligibility, history, or saved browser sessions. It never calls a
CAPTCHA provider, fills a nickname, or clicks Vote; its request gate blocks form
POSTs while allowing ordinary verification resources.

It checks `https://api.ipify.org/` through both HTTPX and headless Chromium,
waits 50 seconds, repeats through fresh connections, then reads the site once.
All connections use the same saved proxy credentials. Raw IPs, credentials,
cookies and HTML stay out of the output. Matching samples show short-term
consistency across these clients, not the IP of a separate provider worker,
the site's observed IP, or stability for the full configured sticky lifetime.
The probe stops on connectivity failure without a direct-route fallback.

The output includes `http_ip_stable`, `browser_ip_stable`, `all_samples_match`,
and bounded site assessment fields. A recognized CAPTCHA form is useful access
evidence but does not establish vote success. This consumes ordinary proxy
traffic and can run while a project is waiting, without changing its cooldown.
Use `--wait-seconds 0` only for a quick check; the default exercises a delay
similar to a CAPTCHA solve. Supported waits are 0–60 seconds.

## Bounded scheduled runs

After the selected site's single-vote acceptance check, use the same headless
browser configuration for the scheduler. Both `--solve-captcha` and
`--max-captcha-tasks` are required. `--project` accepts a UUID or unambiguous
external ID and can be repeated. Without it, paid mode selects the projects
enabled at startup; every selected adapter must support provider assistance.
Projects added later enter a paid run only after a new invocation.

```powershell
$project = "PROJECT_UUID"
$previousProvider = $env:AVR_CAPTCHA__PROVIDER
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousHeadless = $env:AVR_BROWSER_HEADLESS
try {
    $env:AVR_CAPTCHA__PROVIDER = "2captcha"
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_BROWSER_HEADLESS = "true"
    uv run --locked auto-vote --json run --once --project $project --solve-captcha --max-captcha-tasks 2
} finally {
    $env:AVR_CAPTCHA__PROVIDER = $previousProvider
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_BROWSER_HEADLESS = $previousHeadless
}
```

Omit `--once` to keep processing eligible projects through their cooldowns. The
limit is shared across projects, challenge kinds and polling cycles. A slot is
reserved before calling the provider and is not refunded on failure or
cancellation. Actual charges can be lower than the number of reserved attempts.
Each new command invocation starts a fresh budget. The CLI prints used/limit
counts to stderr on normal exit; `--json run --once` retains its result-array
format.

When the budget is exhausted, the scheduler finishes the current execution and
exits before opening another project execution or waiting for the next poll.
If that execution needs a second challenge with no slot remaining, it stops with
`captcha_budget` and remains paused for explicit operator review. A budget
restart does not reactivate it. Cooldowns, disabled projects, uncertain
submissions and the database process lock retain their existing behavior.

## Capture and token delivery

Capture is installed before navigation and is limited to the project's exact page.
For Turnstile it uses explicit `turnstile.render` callbacks. It waits for the API script to load
before wrapping the API, using a document capture listener that runs before the
site's script-load callback. Resource load events do not reach `window`.
It does not create `window.turnstile` in advance, which would trigger the
loader's duplicate-installation check. Parser-inserted and dynamically appended
scripts are covered by offline browser fixtures. Inspection captures only a browser
challenge, leaving form widgets alone. Missing/implicit callbacks or multiple
ambiguous widgets stop with a diagnostic instead of guessing a token destination.
A reload, reset, changed widget or changed challenge data invalidates a pending
solution. The bridge delivers a solution to its captured callback once.

Serveur-prive uses a different form contract, reviewed against its public vote
page and JavaScript on 2026-10-18. The bridge reads MTCaptcha's public configuration,
requires one widget and one existing hidden `mtcaptcha-verifiedtoken` input in
`form#voteForm`, and verifies its POST action ends at the exact project's
`/vote/form/ajax` endpoint. The nickname is filled before requesting an
`MtCaptchaTaskProxyless` or fixed-route `MtCaptchaTask`. The returned token is
placed in that existing input once; the site's own AJAX handler builds `FormData`
and retains the session, CSRF fields and device cookie. No callback or success
response is fabricated. The declared `mtcaptchaConfig` must match the runtime
site key and must not configure a `verified-callback`. MTCaptcha's runtime
configuration includes a default no-op callback; that default is allowed and
is not mistaken for a callback explicitly configured by the site. Unsupported
callback-driven declarations stop before billing.
Changing the form, widget, token field, site key or document, calling `resetUI`,
or completing the widget naturally invalidates a pending solution. Inspection
does not install this form bridge and never solves MTCaptcha.
The provider task types and hidden-field API follow the
[2Captcha MTCaptcha contract](https://2captcha.com/api-docs/mtcaptcha) and
[MTCaptcha developer guide](https://docs.mtcaptcha.com/dev-guide).

Serveur-minecraft.com's public form was reviewed on 2026-10-18. It uses an
auto-rendered Google reCAPTCHA v2 checkbox and a native POST to the same numeric
server URL. The bridge requires one `form[name="form"]`, one widget, one existing
`g-recaptcha-response` textarea, and a matching Google v2 anchor/site key. It
fills the nickname before requesting one `RecaptchaV2TaskProxyless` or fixed-route
`RecaptchaV2Task`, then writes the response once and lets the browser submit the
original form, including `form[_token]`. Page GETs do not consume the one POST
permit per attempt. Inspection never installs the form bridge or requests a form solution.

Only the reviewed declarative checkbox contract is supported. Enterprise, v3,
invisible widgets, callbacks, `data-s` variants and explicit-render configurations
stop before a form task is created. Resetting or replacing the widget, changing
its form/key/anchor/field, or natural completion invalidates a pending solution.
The provider's `gRecaptchaResponse` and `token` response names are accepted; when
both occur they must agree. No browser cookies are sent to the provider.
The existing page-challenge identity handoff remains available, but an explicit
Cloudflare access refusal still stops without spending a CAPTCHA task.
See [2Captcha v2 tasks](https://2captcha.com/api-docs/recaptcha-v2) and
[Google's v2 form contract](https://developers.google.com/recaptcha/docs/display).

Headless sessions read the running Chromium browser's User-Agent through
`Browser.getVersion` before creating the project context. When it contains one
standard `HeadlessChrome/<version>` product token, that name becomes `Chrome`;
the reported platform and version remain unchanged. Playwright applies the
value to the context before its first request, and `navigator.userAgent` is
checked before navigation. No visible window or page reload is needed.
This shared transport behavior covers inspection, voting and scheduled runs.
A saved provider identity always takes precedence, including in visible mode.
Derived defaults are recomputed each launch rather than persisted as provider
requirements, so browser upgrades are reflected. Invalid or unapplied identity
stops before navigation; it does not trigger alternate routes or retries.
See [Playwright context User-Agent](https://playwright.dev/python/docs/api/class-browser#browser-new-context-option-user-agent).

The browser's current User-Agent is sent with Turnstile tasks. Standalone form widgets
accept a token through the captured callback even if the provider returns a
different User-Agent or omits it. The provider's solver identity does not impose
a matching requirement on this form workflow. The browser keeps its own identity.
MTCaptcha tasks use the provider's website URL/site-key contract without a
Turnstile-specific User-Agent field; browser identity is still checked locally
for capture freshness.

Cloudflare page challenges have a separate identity requirement in the
[provider contract](https://2captcha.com/api-docs/cloudflare-turnstile).
For those challenges only, the browser adopts the returned User-Agent through
Chromium's DevTools protocol before invoking the original callback. A missing,
invalid or unapplied identity stops with `captcha_user_agent`. The document,
widget and captured parameters are checked before and after the handoff; a
changed challenge is discarded without another paid task. No page is reloaded
or token callback invoked to accomplish the identity change itself.

The adopted identity is saved atomically with cookies/storage in the existing
project/route session file and restored before the next context's first request.
Older session files remain supported; session reset archives the identity along
with cookies. This does not import a personal browser profile, change routes,
or fabricate clearance cookies. Token delivery and identity adoption alone never
prove that the site accepted verification or recorded a vote.

The selected project proxy stays fixed. Where supported, that same proxy is sent
to the provider. Direct browser sessions request a proxyless task; the provider's
solver may use a different IP, which some sites may reject. No proxy is purchased,
rotated or substituted automatically. Provider control traffic uses a separate
HTTPS connection and does not affect the project's proxy health counters.

The opt-in context blocks service workers and guards requests before submission:
verification traffic is allowed, but form POSTs are blocked until the adapter grants
its one submit action. Inspection never grants that action. The guard remains
active during a finalized debug hold. A provider token, page load or redirect is
not vote success: the existing adapter still requires site confirmation and keeps
uncertain submissions in the execution journal.

## Setup and first check (PowerShell)

Store the API key using the hidden local prompt. Do not put it in TOML, environment
variables, command arguments, logs or an issue:

```powershell
uv run --locked auto-vote captcha set-key
uv run --locked auto-vote captcha status
```

Use the UUID from `projects list`. The existing saved project/route session is
used unless inspection includes `--fresh-session`. This first check can incur
**one paid task** but cannot cast a vote:

```powershell
$project = "PROJECT_UUID"
$previousProvider = $env:AVR_CAPTCHA__PROVIDER
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousHeadless = $env:AVR_BROWSER_HEADLESS
try {
    $env:AVR_CAPTCHA__PROVIDER = "2captcha"
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_BROWSER_HEADLESS = "true"
    uv run --locked auto-vote --json inspect $project --solve-captcha
} finally {
    $env:AVR_CAPTCHA__PROVIDER = $previousProvider
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_BROWSER_HEADLESS = $previousHeadless
}
```

A completed inspection with `nickname_found` and `submit_found` means the form is
recognizable. A message that the form CAPTCHA is left for voting is intentional;
inspection does not solve it. Share the sanitized CLI result when validation fails.
Do not repeatedly reset sessions or run paid attempts on the same unresolved error.

After inspection works, an eligible vote uses the same environment setup with:

```powershell
uv run --locked auto-vote --json vote $project --solve-captcha
```

Only add `--force` to explicitly reactivate a local failure after checking the
previous result. For observation, set `AVR_BROWSER_HEADLESS=false` and add
`--keep-browser-open`. Automation and paid tasks stop before the debug hold; later
page changes do not change the finalized result. With headless mode, inspect the
CLI result instead of using `--keep-browser-open`.

Priority-site JSON diagnostics include `page_status_code` and
`cloudflare_ray_id` from the latest matching main-frame document response.
These fields also work headlessly. The Ray ID is validated as a bounded
request identifier; other response headers, cookies and IP addresses are not
included. Missing or unrecognized values are `null`. Iframe/resource responses
cannot overwrite these facts, and a new navigation clears stale diagnostics.
Neither an HTTP status nor a Ray ID is evidence that a vote succeeded.

For an explicit `access_blocked` result, use a single free
`inspect PROJECT_UUID --fresh-session` to obtain these diagnostics.
See [Cloudflare Ray IDs](https://developers.cloudflare.com/fundamentals/reference/cloudflare-ray-id/).
Site-owner access is not a prerequisite for client-side investigation.

For the current direct-route serveur-minecraft.com investigation, run:

```powershell
uv run --locked python tools/headless_identity_probe.py "https://serveur-minecraft.com/PROJECT_ID" --channel brave --direct
```

The probe briefly opens a blank visible browser to read its real User-Agent,
then closes it before visiting the site. One headless browser runs three fresh
contexts: default User-Agent, the sampled visible User-Agent, and default again.
Only the User-Agent setting changes. The repeat control helps identify transient
access changes. It never loads/saves project sessions, accesses provider keys,
fills fields, submits votes or requests paid tasks. Form POSTs and off-page
top-level navigations are blocked; verification traffic remains available.
The explicit `--direct` is required because project proxy assignments are not
used by this developer tool. The probe deliberately bypasses production identity
normalization to retain its default-headless controls.
The JSON reports form recognition and status, plus whether the browser and
request User-Agents match; it omits raw User-Agents, HTML, tokens and request IDs.
This comparison can support or weaken a User-Agent hypothesis; it does not prove
that a site will accept a subsequent CAPTCHA solution or vote.

The operator's controlled comparison reached the form with the visible-mode
User-Agent while both default-headless controls were blocked. That supports
testing the browser-derived normalization in the production inspection path;
it is not yet acceptance of provider-assisted voting.

The subsequent production inspection reached the form headlessly, and the
operator passed all 67 browser regression tests on that revision. The first
assisted native POST was rejected for an invalid CSRF token. No successful
vote or cooldown is claimed. The synthetic native-form server now checks
the CSRF token against its session cookie, including an explicit rejection case.

Investigate this rejection without another paid task:

```powershell
uv run --locked python -m tools.csrf_session_probe "https://serveur-minecraft.com/PROJECT_ID" PROJECT_UUID --channel brave --direct
```

This headless developer tool loads a copy of the selected direct-route session
and compares it with a fresh isolated context. It waits 50 seconds to approximate
the previous solve window, attempts the native click with every vote POST
unconditionally blocked, then closes that tab and reads the page in a new tab
within the same context. This preserves session cookies while isolating the
aborted POST's pending error-page navigation; the submission blocker remains
installed throughout. The `after_reload` comparisons refer to that second GET.
Only token/cookie presence, counts and equality checks are printed; no token,
cookie value, nickname or request body is exported. Provider keys and the
database are not accessed, and neither context is saved. Explicit `--direct` is
required because this diagnostic
does not resolve project proxy assignments. The results can identify missing,
changed or mismatched client-side values; they cannot establish server-side
CSRF validity by themselves. `--wait-seconds` accepts 0 through 60 for fixture use.

The operator's baseline probe showed a stable fresh context, but a subsequent
vote after explicitly archiving the saved session still received the same CSRF
rejection. A session reset is therefore not an established fix. The baseline
probe does not exercise production nickname filling or CAPTCHA token insertion.
To compare those steps without another provider task, use:

```powershell
uv run --locked python -m tools.csrf_session_probe "https://serveur-minecraft.com/PROJECT_ID" PROJECT_UUID --channel brave --direct --simulate-form-captcha
```

This mode installs the production form capture/insertion bridge, fills a fixed
diagnostic nickname, and supplies an invalid local placeholder after the wait.
The unconditional POST blocker is registered last and remains active throughout;
the bridge never receives a submission permit. Output includes whether insertion
completed and whether the intercepted CAPTCHA field was populated, alongside
the token/cookie comparisons. No provider is contacted and no session is saved.
This tests client-side form preparation only: it cannot establish server-side
CSRF validity or reproduce a real provider solution's acceptance.

The operator subsequently reproduced the exact CSRF rejection in an ordinary
Brave window, then solved the returned form's CAPTCHA and successfully voted
on the second submission. This motivates the opt-in bounded recovery above;
it does not establish the site's internal cause or validate headless recovery.
The site displays one vote per three hours. A manual browser vote is not added
to the CLI database; leave the blocked project paused until its external
cooldown has elapsed before testing the assisted recovery path.

Keep the provider path unvalidated until headless access and a confirmed vote
have both passed; a visible form alone is not headless acceptance.

Provider timeout and polling settings remain under `[captcha]` in TOML, or
`AVR_CAPTCHA__TIMEOUT_SECONDS` and `AVR_CAPTCHA__POLL_INTERVAL_SECONDS`. The existing
keyring commands and supported proxy formats are documented in
[experimental HTTP](experimental-http.md).

## Data and validation

Only current page URL, widget sitekey, runtime action/context/page data, browser
User-Agent and any selected proxy credentials are sent to 2Captcha for the task.
API keys, solutions, callback parameters and request bodies are not added to
result metadata or logs. The implementation does not export browser cookies.
Saved browser state retains the existing per-project/per-route isolation.

Tests use minimized local pages, synthetic tokens and mocked provider responses.
No automated test contacts a voting site or purchases a task. On 2026-10-18 the
operator confirmed direct Top-Serveurs and serveur-prive votes using Brave
headless and 2Captcha on Windows, each followed by a fresh-process cooldown
check with unchanged history. Serveur-prive page-challenge inspection also
passed. A direct Top-Serveurs scheduled run also passed with one task, followed
by an empty cooldown run using zero tasks. Serveur-minecraft.com provider voting,
continuous multi-cycle operation and proxy routes remain unverified. See
[operator validation](operator-validation.md) for the precise scope and evidence.

Provider contract references:
- [2Captcha Turnstile task API](https://2captcha.com/api-docs/cloudflare-turnstile)
- [2Captcha Playwright challenge-page guide](https://2captcha.com/h/how-to-bypass-cloudflare-challenge-with-playwright)
- [Playwright initialization scripts](https://playwright.dev/python/docs/api/class-page#page-add-init-script)
