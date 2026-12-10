# Experimental Top Serveurs HTTP workflow

The default workflow still uses Playwright. `inspect --http` and `vote --http`
select an experimental implementation for **top-serveurs.net only**, using the
existing `top-games-net` project identity. This does not enable HTTP voting or
paid CAPTCHA solving in `run`, other sites, or ordinary `vote` commands.

This path is fixture-validated, not live-validated. A solver token does not
establish that Cloudflare will accept the HTTP client. Browser challenge pages,
dynamic widget configuration and unrecognized responses stop the prototype.
There is no browser fallback, token replay, clearance-cookie import or WAF
challenge solver in this implementation.

## Start with the free inspection

For an existing project, run:

```powershell
$project = "minecraft/example" # Replace with your project's UUID or external ID
uv run --locked auto-vote --json inspect $project --http
```

Inspection performs only a GET, never creates a provider task, never submits a
vote, and never changes voting history or eligibility. It needs neither a
provider account nor a browser installation. `completed` means the static form
and widget configuration were recognized, not that a future vote will succeed.
A browser challenge or unavailable form means stop here and inspect that result;
repeating paid attempts will not fix an unsupported preflight response.

The parser accepts one `form#voteForm`, the known POST action, a form-scoped
hidden `_token`, and one standalone Turnstile widget. It reads either
`.cf-turnstile[data-sitekey]` attributes or a simple literal inline
`turnstile.render` options object. External scripts, computed values, nested
JavaScript callbacks and ambiguous widgets require additional fixture-backed
support. Scripts are never evaluated by the parser.

## Optional provider setup

The initial provider is **2Captcha API v2**, behind a provider-neutral solver
interface. Selecting the provider is optional. No new dependency is needed.
The API key is stored in the operating system keyring:

```powershell
uv run --locked auto-vote captcha set-key
uv run --locked auto-vote --json captcha status
```

`set-key` prompts without echoing the key. Do not put it in command arguments,
TOML, logs or bug reports. Status checks are local and do not check the balance
or contact the provider. To remove it:

```powershell
uv run --locked auto-vote captcha delete-key
```

Select the provider through TOML:

```toml
[captcha]
provider = "2captcha"
timeout_seconds = 180
poll_interval_seconds = 5
```

Or temporarily set `AVR_CAPTCHA__PROVIDER=2captcha`. Nested environment settings
merge with TOML. Deadlines are 10–240 seconds; polling intervals are at least
5 seconds. Settings contain no API-key field.

## One explicitly requested paid attempt

Only run this after inspection recognizes the form and you choose to use your
provider balance. This command may create **one billable CAPTCHA task**:

```powershell
$previousProvider = $env:AVR_CAPTCHA__PROVIDER
try {
    $env:AVR_CAPTCHA__PROVIDER = "2captcha"
    uv run --locked auto-vote --json vote $project --http --force
    uv run --locked auto-vote --json projects show $project
    uv run --locked auto-vote --json history $project
    uv run --locked auto-vote --json executions $project
} finally {
    $env:AVR_CAPTCHA__PROVIDER = $previousProvider
}
```

`--force` allows one retry of a paused local failure. It still respects known
site cooldowns and unresolved executions. Omit it for a normally ready project.
Do not combine HTTP mode with `--keep-browser-open` or `--fresh-session`.

The adapter fetches a new form, creates at most one task, polls that task, and
submits one URL-encoded POST containing `_token`, `playername`,
`cf-turnstile-response` and `cloudflare-token-captcha`. Both CAPTCHA fields use
the fresh solution. No task creation or vote POST is automatically retried.
A timeout or lost provider response may still incur a provider charge.
Provider failures pause execution; another paid attempt requires an explicit
operator retry. No automatic refund/reporting or account balance checks exist.

All site requests share one cookie-preserving session and the selected proxy
route. HTTP and SOCKS5 proxy routes are passed to the provider task, including
credentials when present. This discloses the selected proxy credentials to
2Captcha. HTTPS proxies are rejected by this provider integration before task
creation, without silently changing the route. A rotating proxy endpoint must
provide a sticky session if matching egress is required; passing the same proxy
address does not guarantee the same exit IP.

Without an assigned proxy, the site requests are direct and the provider uses
its own proxy pool. Those are different egress routes; site acceptance is not
guaranteed. Provider control API requests always use a separate direct HTTPS
connection, and provider failures do not mark the site's proxy unhealthy.

HTTP redirects are not followed automatically. Only the exact project success
URL is followed after a 302/303, using GET. A 307/308 never replays the POST.
Success requires a submitted vote and recognized confirmation DOM. Missing or
ambiguous confirmation leaves `unconfirmed_submission` in the execution journal;
resolve that uncertainty before another attempt, even with `--force`.

API keys, cookies, CSRF values, solutions, provider task IDs and raw provider
responses are not included in diagnostics. HTTP debug-header logging is disabled.
HTTP sessions and CAPTCHA solutions are not persisted or shared across attempts.

## Validation and provider contracts

All automated tests use synthetic local HTTP responses and keyring stubs. They
exercise cookie scope, strict redirects, one-task billing, minimum polling,
timeouts, cancellation, credentials, no-charge inspection and execution recovery.
They do not contact a live voting site or a paid provider.

Contract references:

- [2Captcha Turnstile tasks](https://2captcha.com/api-docs/cloudflare-turnstile)
- [2Captcha createTask](https://2captcha.com/api-docs/create-task)
- [2Captcha getTaskResult](https://2captcha.com/api-docs/get-task-result)
- [Cloudflare token validation](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/)

Cloudflare documents single-use tokens with a five-minute validity window.
The prototype obtains a new solution for each eligible attempt and submits it
immediately; this does not guarantee acceptance of the site's HTTP session.
