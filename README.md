# Auto Vote

A Windows-first Python 3.14+ CLI for persistent voting schedules, browser
sessions, and fixed proxies or proxy pools. Managed with **uv**.

**Status: 0.1.0a2, development alpha.** The CLI and four priority workflows
have automated fixture tests. One direct Top-Serveurs vote with Brave headless
and 2Captcha form assistance, plus saved cooldown enforcement, has passed live
validation. Other sites and proxy routes remain release gates; this is not the
v0.1.0 release. A UI will follow the completed CLI release.

## Windows quick start

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then
run these commands in PowerShell from this checkout:

```powershell
uv sync --locked
uv run playwright install chromium
uv run auto-vote init
uv run auto-vote doctor
uv run auto-vote sites list
```

uv installs the required Python version and dependencies. `avr` is also an
alias for `auto-vote`. Linux is covered by CI as a secondary platform.

`doctor` checks the configured browser channel and headed/headless mode,
using `browser_timeout_seconds` for startup. With the default visible mode,
a blank browser window may briefly appear; no site is opened. Its browser
result includes the channel, mode, version when available, and a safe error
category. Use `uv run --locked auto-vote --json doctor` for structured output.
This is a startup check, not a test of site verification or proxy connectivity.

For an already installed Microsoft Edge, set `AVR_BROWSER_CHANNEL=msedge`;
for Google Chrome, use `chrome`. Omit `browser_channel` and its environment
override for bundled Chromium. A missing branded browser requires that
browser's installation or repair, not `playwright install chromium`. The CLI
does not install browsers or switch channels automatically.

Brave can be selected with `$env:AVR_BROWSER_CHANNEL = "brave"` or
`browser_channel = "brave"` in TOML. On Windows, the CLI checks the stable
Brave installation under `ProgramFiles`, `ProgramFiles(x86)`, then
`LOCALAPPDATA`. It passes the located executable to Playwright; `brave`
is an Auto Vote setting, not a Playwright distribution channel.

For a nonstandard installation, copy **Executable Path** from
`brave://version` into `AVR_BROWSER_EXECUTABLE_PATH` or the TOML setting:

```toml
browser_channel = "brave"
browser_executable_path = 'C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe'
```

An explicit executable path must be an absolute file path and takes precedence
over channel discovery. A missing path fails without trying another browser.
On other operating systems, use an explicit path for Brave. Other Chromium
executables can use the same path setting, with diagnostic label `custom`.
The CLI starts a separate automation session and restores only its own
project/route state; it does not open your personal browser profile.

Brave integration is experimental: startup and site behavior still require
operator validation. [Playwright documents custom executable support and its
compatibility limits](https://playwright.dev/python/docs/api/class-browsertype#browser-type-launch-option-executable-path).
Changing the browser does not establish that a site's verification will pass.

Add your own server URLs and nickname; replace the examples below:

```powershell
uv run auto-vote projects add "https://top-serveurs.net/minecraft/vote/YOUR-SERVER" --nickname "YOUR-NAME"
uv run auto-vote projects add "https://serveur-prive.net/minecraft/YOUR-SERVER/vote" --nickname "YOUR-NAME"
uv run auto-vote projects add "https://serveur-minecraft.com/12345" --nickname "YOUR-NAME"
uv run auto-vote projects add "https://serveur-minecraft-vote.fr/serveurs/YOUR-SERVER.123/vote" --nickname "YOUR-NAME"
uv run auto-vote projects list
```

Use the returned project UUID in the following commands:

```powershell
uv run auto-vote inspect PROJECT_UUID
uv run auto-vote vote PROJECT_UUID
uv run auto-vote run --once
uv run auto-vote run
```

`inspect` reads the workflow without submitting. `vote` performs one attempt.
`run --once` processes the due snapshot; `run` keeps scheduling. Ctrl+C stops
scheduling after the current bounded execution and closes browser resources.
A process lock prevents two voters from using the same database concurrently.
Use repeatable `--project PROJECT_UUID` options to restrict a run. The optional
2Captcha scheduler requires both `--solve-captcha` and `--max-captcha-tasks N`;
it stops when that invocation's task budget is exhausted. See
[browser CAPTCHA mode](docs/browser-captcha.md) for headless setup and limits.

When updating an existing CLI alpha installation, stop the runner, run
`uv sync --locked`, then `uv run auto-vote init`. This upgrades the schema
while preserving projects, proxies, history, and cooldowns. The old discontinued
draft's data remains unsupported.

## Interrupted executions and recovery

Before an adapter starts, the CLI commits an execution intent to SQLite.
The guard is resolved in the same transaction as the recorded outcome.
A process crash, cancellation, persistence failure, or an explicitly uncertain
submission leaves the project blocked until reviewed. `--force`, enabling the
project, changing proxies, and restarting do not clear that guard.

Inspect the journal and the actual site's record after stopping the runner:

```powershell
uv run auto-vote executions PROJECT_UUID
uv run auto-vote projects show PROJECT_UUID
uv run auto-vote inspect PROJECT_UUID
```

If you confirmed nothing was submitted, explicitly acknowledge that:

```powershell
uv run auto-vote projects recover PROJECT_UUID --not-submitted
```

If a vote may have been accepted, choose a future time after the site's full
cooldown. Use an ISO 8601 timestamp with a timezone offset, for example:

```powershell
uv run auto-vote projects recover PROJECT_UUID --not-before "2099-01-01T12:00:00+01:00"
```

Replace that example with the actual safe retry time. Recovery retains any
later recorded eligibility, never records an invented success, and does not
enable a disabled project. Its decision remains in `executions`; `history`
contains only completed adapter outcomes. Journal state `started` means an
execution is either active or interrupted, not proof that a vote was submitted.
Recovery refuses to run while a voter holds the database lock.

## Priority site support

| Site | Adapter ID | Implemented workflow | Default cooldown |
| --- | --- | --- | --- |
| top-serveurs.net / top-games.net | `top-games-net` | Nickname form, success page, digital/relative countdown | 2 hours |
| serveur-prive.net | `serveur-prive-net` | AJAX form, EasyVote/token readiness, ISO/relative cooldown | 90 minutes |
| serveur-minecraft.com | `serveur-minecraft-com` | Username form, success alert, already-voted result | 3 hours |
| serveur-minecraft-vote.fr | `serveur-minecraft-vote-fr` | Nickname form, toast outcomes, relative cooldown | 90 minutes |

For serveur-minecraft-vote.fr, `/serveur/123` and `/serveur/123/voter`
identify the same project and open the latter vote URL. The older
`/serveurs/name.id/vote` format remains accepted.

A site's reported future cooldown takes precedence. Every adapter checks for
an existing cooldown before submission and requires explicit site-specific
confirmation after submission before counting a successful vote. A timeout
after submission is an **unknown outcome**, not an automatic resubmission.

The full inherited reference inventory contains 126 logical integrations.
`sites list` shows the 20 registered adapters, including one test adapter;
`sites catalog` shows the complete inventory and what remains unimplemented.
The other registered draft adapters remain experimental. Registration,
fixture coverage, executable code, and live validation are separate facts.
Supporting the entire catalog remains the long-term goal.

## Browser interaction and sessions

The default is a visible Chromium window. When verification, consent, or
login is needed, the priority adapters wait up to 180 seconds for you to
complete it in that window. Token-based site subscriptions are detected
through the site's normal form state. No external CAPTCHA solver is bundled.

`inspect` waits up to 20 seconds for delayed form content and allows the same
manual-verification window. It never fills fields or clicks Vote. Complete
verification or consent in the visible window when prompted, without submitting
a vote. A recognized form may still need its nickname before submission is
enabled; `completed` means inspection completed, not that a vote occurred.
Use `--json inspect PROJECT_UUID` for selector-presence diagnostics without
HTML, form values, cookies, or verification tokens.

Inspection diagnostics distinguish a `browser_challenge` from a `site_captcha`,
`login_or_consent`, or a `form_disabled` condition. A page can load normally and
still require its own CAPTCHA before voting. Complete that CAPTCHA yourself
when prompted, without clicking Vote during inspection. If the browser fails,
the result retains the last observed form/verification state and identifies the
operation and safe error category. Closing an inspection window is reported as
`browser_closed`, rather than claiming that the site could not load.

A Cloudflare page titled `Attention Required! | Cloudflare` with the visible
heading `Sorry, you have been blocked` is an access refusal. Priority workflows
report `manual_action_required` with `error_code: access_blocked` immediately.
Contact the site owner to resolve authorized test access. If the block appears
after a vote submission, the result remains `unconfirmed_submission` and
requires execution review before another attempt.

To observe a page after a failed inspection or vote, add
`--keep-browser-open` to that single command:

```powershell
uv run --locked auto-vote --json inspect PROJECT_UUID --keep-browser-open
```

This option requires a visible browser. The CLI finishes the bounded operation,
saves its session state and prints the result, then leaves the window open until
you close it or press Ctrl+C. Vote outcomes are recorded before this wait, and
the voter lock stays held. Automation has stopped: do not click Vote in this
observation window. Later page changes do not update the result or saved session;
after closing the window, a new `inspect` can reassess the page. Successful and
not-due results close normally. A closed or failed-to-launch browser cannot be
kept open. Scheduler runs and commands without the option retain their normal
timeouts and cleanup.

To check whether saved session state contributes to a browser problem, use
`inspect --fresh-session`. It creates a temporary context without loading or
saving the project's cookies or browser storage. The existing saved session,
configured URL and proxy route are preserved. This option is available only
for inspection and can be combined with `--keep-browser-open`:

```powershell
uv run --locked auto-vote --json inspect PROJECT_UUID --fresh-session --keep-browser-open
```

This comparison changes session persistence only; it does not make an
automated browser equivalent to a manually opened private window or establish
that verification will succeed.

To explicitly renew the saved session used by ordinary inspection and voting:

```powershell
uv run --locked auto-vote --json projects reset-session PROJECT_UUID
# For a pool, identify exactly one member by name or UUID:
uv run --locked auto-vote --json projects reset-session PROJECT_UUID --proxy primary
```

This archives only that project's direct or assigned fixed-proxy session. Pool
projects require `--proxy` and the named profile must belong to the assigned
pool; no member is selected automatically and the cursor does not advance.
The next ordinary run on that route starts without saved cookies/storage and
saves its new state normally. A missing state file is a successful no-op
(`reset: false`). An unreadable or malformed JSON session can also be archived
without loading its contents.

The JSON response includes `state_path` and a unique `backup_path`. Backups
retain the original bytes and permissions and contain private session data;
keep them local. To undo a reset before another run creates new state, with
all CLI browser operations stopped, use
`Move-Item -LiteralPath BACKUP_PATH -Destination STATE_PATH` with those exact
paths. If new state already exists, archive it with another `reset-session`
first. Previous backups are retained.

Resetting does not launch a browser, submit a vote, change project configuration,
reactivate a blocked project, alter cooldowns/history, or resolve an uncertain
execution. Inspection, session reset and voting share the database's execution
lock, including browser observation. Close the existing CLI operation before
starting another one. Session renewal is explicit; it never happens
automatically when a challenge or voting error occurs.

Keep the browser open during `vote`; the CLI fills the configured nickname
and submits after verification. JSON vote results identify the browser stage,
whether verification was seen, and whether submission was attempted. Browser
failures include a safe category (timeout, closed, navigation interrupted, or
other driver error), never raw driver logs or tokens. Only DOM reads interrupted
by navigation get a bounded retry; submission is never replayed. A failed
field fill or page read after loading is reported separately from an initial
navigation failure. See [operator validation](docs/operator-validation.md)
for the authorized test targets and current live validation status.

For priority adapters, `metadata.post_submit_requests` summarizes up to eight
same-origin, main-frame POST/PUT/PATCH/DELETE requests started after the CLI's
click (fetch/XHR or form navigation). It also includes document POSTs to exact
adapter-owned form destinations, currently the project's vote endpoint on
`vote.top-serveurs.net`. It reports only method, resource type,
HTTP status, response format (`json`, `html`, `other`), the Cloudflare challenge
header as a boolean, and a failure flag. A null status means no response headers
were observed yet. `requests_truncated` identifies a full buffer. These are
request candidates correlated by origin and time, not guaranteed vote endpoints.
No URL, payload, cookies, token values, raw headers or network error text is
included; other cross-origin requests and all iframe requests are excluded.
Observation stops before the finalized browser hold. An empty list does not
prove no request occurred.

Top-Serveurs form navigation can finish on `vote.top-serveurs.net`. After its
single submission, the adapter accepts only the current project's known POST
and success URLs there. It still requires visible site-specific confirmation;
a redirect or a `/success` URL alone cannot establish success. The vote host
is not a project URL alias. This does not change CAPTCHA handling or add an
HTTP submission mode.

Priority inspection and vote results also include `turnstile_error_codes` and
`turnstile_errors_truncated`. Passive observation starts before navigation,
so it can report verification errors even when submission never occurs. At
most eight distinct six-digit codes are retained, in arrival order, from
Turnstile-formatted Cloudflare script warnings/errors or unhandled
`TurnstileError` exceptions. Raw console messages, source URLs, exception
stacks, cookies and tokens are not exported. An empty list means no matching
error was observed; the site may handle errors without exposing them, or the
browser may hide cross-origin script error details. An observed code can
precede successful verification and never changes the vote outcome, causes a
retry, or resets a widget. Observation stops before
the finalized browser hold, so later interaction cannot update the result.
Interpret codes using the [Cloudflare error-code reference](https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/).

An internal-error message after submission now returns `site_error` with
`error_code: unconfirmed_submission` and `site_error_kind: internal_error`.
It leaves the execution unresolved and requires review before another vote;
`--force` and session reset cannot clear that guard. A generic internal error
does not establish whether the server recorded a vote. HTTP diagnostics alone
never turn an outcome into success or permit a retry. Older completed history
entries are not rewritten by this change.

In headless mode unresolved verification returns `manual_action_required`.
After resolving a blocked workflow, run `projects enable PROJECT_UUID` to
resume scheduling. `--force` clears local execution preconditions for one
attempt but never bypasses a known site cooldown.
An ordinary vote on a project paused for manual action returns `not_due`
without opening a browser or creating an attempt. Its message explains the
pause and explicit retry command; `metadata.execution_state` distinguishes
this local pause from a site eligibility deadline.

Browser cookies and local storage are restored separately for each project
and proxy route. A provider-specified page-challenge User-Agent is retained
with that state and restored before navigation. The state is stored under
`sessions/` beside the database;
these files contain session credentials and should stay private. The same
server can be configured with different nicknames. Use UUIDs when an external
server identifier becomes ambiguous.

## Fixed proxies and pools

Create profiles with HTTP, HTTPS, or SOCKS5 endpoints:

```powershell
uv run auto-vote proxies add primary proxy.example 8080
uv run auto-vote proxies add authenticated proxy.example 8080 --username alice --password
uv run auto-vote proxies test primary
uv run auto-vote proxies assign PROJECT_UUID primary
```

`--password` prompts without echoing the password or putting it in command
history. Proxy passwords go to the operating-system keyring (Windows
Credential Manager on Windows); the database stores only a secret reference.
Chromium supports authenticated HTTP proxies but not authenticated SOCKS5.

Pool mode selects a proxy round-robin **between scheduled executions**:

```powershell
uv run auto-vote pools create main
uv run auto-vote pools add main primary
uv run auto-vote pools add main authenticated
uv run auto-vote pools assign PROJECT_UUID main
uv run auto-vote pools show main
```

Assignments are exclusive: assigning a pool replaces a fixed assignment and
vice versa. `proxies unassign PROJECT_UUID` explicitly restores direct
routing. An empty, disabled, or quarantined pool never silently becomes a
direct connection. Assigned profiles/pools cannot be removed without first
changing their assignments.

Selection cursors and health survive restarts. Explicit proxy connection or
authentication failures are quarantined with bounded backoff. Generic timeouts,
site errors, and ambiguous tunnel failures do not penalize the proxy. The
scheduler waits for the earliest
quarantine expiry when all enabled members are temporarily unavailable.
A route remains fixed throughout the browser or HTTP session. Changing
routes does not reset a project's recorded site cooldown.

Import a list into an existing pool:

```powershell
uv run auto-vote proxies import .\proxies.txt main --prefix provider
```

Accepts one `host:port` or proxy URL per line. Blank lines and `#` comments
are ignored; usernames/passwords in URLs must be percent-encoded. Example:

```text
http://proxy-one.example:8080
http://username:encoded-password@proxy-two.example:8080
socks5://proxy-three.example:1080
```

The complete input is validated before writes, and new profiles are removed
if the import fails. Credentials are never included in import error messages.
Use a different prefix for subsequent imports to avoid name collisions.

## Configuration and automation

`init` prints the configuration and database paths. They use the current
user's platform-specific `auto-vote` directories. A custom configuration can
be selected with `auto-vote --config PATH ...` or `AVR_CONFIG`.
Environment overrides use `AVR_`, with `__` for nested settings:

```toml
browser_headless = false
# Optional installed browser: browser_channel = "brave" (or "msedge", "chrome")
browser_timeout_seconds = 30
manual_timeout_seconds = 180
poll_interval_seconds = 30
http_timeout_seconds = 20
logging_level = "INFO"

[retry]
maximum_attempts = 3
base_delay_seconds = 2
maximum_delay_seconds = 60
```

For example, `$env:AVR_DATABASE_PATH = "C:\AutoVote\state.sqlite3"` selects a
Windows data path. Nested environment settings merge with TOML values.
This alpha uses a new database schema and does not migrate the discontinued
draft's data. Alembic manages initialization and subsequent schema changes.

```powershell
uv run auto-vote projects enable PROJECT_UUID
uv run auto-vote projects disable PROJECT_UUID
uv run auto-vote projects show PROJECT_UUID
uv run auto-vote history PROJECT_UUID
uv run auto-vote status
uv run auto-vote --json projects list
uv run auto-vote --json sites catalog
```

Machine output uses `--json` before the command. `vote` exits with status 1
for a failed or manual outcome, 2 for configuration/usage errors, and 0 for
success, disabled, or not-due results. `run --once` emits its complete result
list; inspect individual statuses rather than treating process exit as vote
success. Every command has `--help`.

`projects list` includes execution state and the next eligible/attempt times;
`status` includes unresolved execution count. `executions` lists the latest
100 intents and their recovery decisions without proxy credentials.

## Development

```powershell
uv sync --locked
uv run playwright install chromium
uv run ruff format --check .
uv run ruff check .
uv run mypy src
uv run pytest
uv build
```

CI runs on Windows and Linux with Python 3.14, real Chromium against local
fixtures, strict type checking, lint/format checks, an 85% coverage gate, and
clean wheel installation. Tests never submit votes to live sites. New Python
releases require compatibility testing; `>=3.14` is not a promise about
unreleased runtimes.

See [release work](docs/reference/migration-plan.md),
[operator validation](docs/operator-validation.md), and
[adapter development](docs/adapters.md). Upstream provenance is recorded in
[third-party notices](THIRD_PARTY_NOTICES.md).

Experimental opt-in Top Serveurs HTTP voting and optional CAPTCHA-provider setup
are documented in [experimental HTTP](docs/experimental-http.md). Start with the
free `inspect --http` check; this path is not yet live-validated.


An experimental [browser CAPTCHA mode](docs/browser-captcha.md) keeps Playwright's
session and offers 2Captcha through `--solve-captcha`. It supports headless and
visible browsers on Top-Serveurs (Turnstile), serveur-prive.net (MTCaptcha),
and serveur-minecraft.com (standard reCAPTCHA v2),
with explicit paid-task limits. Start with browser inspection
before attempting a vote. Direct headless votes and persisted cooldowns have
passed live validation for Top-Serveurs and serveur-prive. Serveur-prive inspection
also passed; proxy routes remain unverified. The rollout target is automated
headless voting across the remaining sites. Serveur-minecraft.com provider
assistance still needs live acceptance; its earlier Cloudflare access refusal
is not a solvable CAPTCHA. Bounded provider-assisted scheduling
passed one direct Top-Serveurs run and a zero-task cooldown skip;
configuring 2Captcha alone does not enable paid tasks in `run`.
