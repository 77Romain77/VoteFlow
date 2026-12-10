# Operator validation before v0.1.0

Automated tests use minimized synthetic DOM fixtures and intercepted browser
requests. They establish parser, submission, persistence, and routing behavior;
they do not establish current live-site compatibility.

| Priority site | Python workflow | Synthetic tests | Live validation |
| --- | --- | --- | --- |
| top-serveurs.net | Implemented | Included | Direct Brave headless vote confirmed; saved cooldown respected |
| serveur-prive.net | Implemented; MTCaptcha provider path added | Included | Direct Brave headless vote confirmed; saved cooldown respected |
| serveur-minecraft.com | Implemented; standard reCAPTCHA v2 provider path added | Included | Earlier access block; new provider path awaits headless inspection |
| serveur-minecraft-vote.fr | Implemented | Included | Pending |

## Latest checkpoint — 2026-10-18

PR #24 is squash-merged after a successful selected Top-Serveurs scheduler run
at `1a0f7b7`. The 17:39:25 UTC execution completed at 17:39:47 UTC with site
confirmation, one successful document POST, and `CAPTCHA task attempts: 1/2`.
History gained one success (ID 18); the execution completed/resolved with no
unresolved guard and saved eligibility at 19:39:47 UTC. A fresh scheduler
invocation returned `[]`, `CAPTCHA task attempts: 0/2`, and unchanged history.
The "keep the browser open" messages printed by `history` were old entries
from October 17, not new messages from this headless run.

The next integration is serveur-minecraft.com. Its public page and scripts were
reviewed read-only: one standard Google reCAPTCHA v2 widget, no configured
callbacks, and a native POST to the same URL carrying `form[username]`,
`g-recaptcha-response`, and `form[_token]`. Provider opt-in now supports that
contract for inspection, voting and bounded scheduled runs. It does not claim
to resolve the earlier explicit Cloudflare access block. If that refusal
persists, inspection must return `access_blocked` without solving or submitting.

After the browser fixture gate, use the existing project
`db5e5f21-444f-49ae-a60b-f8cf1c11551a` (`https://serveur-minecraft.com/2934`) with
Brave headless and `inspect --solve-captcha`. Inspection may solve at most one
page challenge and must leave the form CAPTCHA and nickname untouched. Send the
result before attempting a live form vote. Do not reset existing sessions,
create a replacement project, or force votes to diagnose an access refusal.

The checkpoints below describe prior results and superseded gates.

PR #23 was squash-merged after the operator's successful serveur-prive validation
on combined branch `aeb24e6`. Its 17 MTCaptcha browser tests passed in 15.04
seconds on Windows/Python 3.14.7. Brave headless with 2Captcha then confirmed a
direct vote, started at 16:47:44 UTC and completed at 16:48:02 UTC. Diagnostics
recorded one successful AJAX POST (HTTP 200 JSON) plus the site's success
evidence. History gained exactly one success (ID 17); the execution completed
and resolved with no unresolved guard. The 90-minute cooldown was saved as
18:18:02 UTC. A fresh process at 16:48:05 UTC returned `not_due` with that
deadline, and history remained unchanged.

This closes serveur-prive's focused browser and direct provider-assisted
voting/cooldown gates. PR #24 now targets main and still needs a live scheduler
run. Use one eligible, explicitly selected project with `run --once --project
PROJECT_UUID --solve-captcha --max-captcha-tasks 2`. After confirmed success,
repeat the same scheduler command: it should return `[]`, report zero task
attempts, and leave history unchanged. A run selecting only cooling-down
projects validates skipping, but does not validate provider-assisted execution.
Proxy routes and the remaining priority sites are still unvalidated.

The checkpoints below record the preceding investigation and superseded gates.

The operator ran all five browser integration modules on Windows/Python 3.14.7
at the original combined PR #24 version: 38 tests passed in 38.66 seconds,
including all 36 cases previously blocked at browser startup here. PR #22 was
then squash-merged; #23 and #24 were restacked without any file changes.

The ensuing headless serveur-prive inspection at 16:01:49 UTC encountered a
Cloudflare page challenge, requested one provider task, and stopped with
`captcha_user_agent` because the provider returned a different User-Agent.
No form was reached and no vote was submitted; the pre-inspection project had
no unresolved execution. This differs from the earlier standalone form-token
issue: the page-challenge contract requires adopting the returned identity.

The shared browser bridge now performs that handoff in the same Chromium page,
checks capture freshness again, and persists the verified identity together
with project/route cookies. Regression fixtures bind synthetic clearance to
the User-Agent, exercise callback requests under the changed identity, and
restore it in a new context. The operator's previous 38 passing tests predate
this fix; its updated browser regressions must pass before another paid live
inspection. Serveur-prive and scheduler live acceptance remain pending.

After PR #21 was squash-merged as
`3adcfee3a88b773fe1727329504173f3b6e6d88c`, the operator's direct
top-serveurs.net run with Brave headless and 2Captcha form assistance returned
`success` and `Vote confirmed by the site`. One document POST with a 302
response was observed; the adapter additionally required the site's visible
success evidence. History recorded ID 15, and the execution completed with
no unresolved guard. The default two-hour cooldown was persisted from
14:29:09 UTC to 16:29:09 UTC. A fresh CLI process at 14:36:19 UTC returned
`not_due`, with history still ending at ID 15. This validates that direct
form workflow and cooldown persistence, not page challenges, proxy routes,
or unattended provider-assisted scheduling.

The subsequent serveur-minecraft.com inspection returned `site_changed` with
no recognized form controls. The operator's screenshot instead shows
`Attention Required! | Cloudflare` and the visible heading
`Sorry, you have been blocked`. This is an access refusal; the screenshot
does not identify the rule responsible. Recognition now reports
`manual_action_required` / `access_blocked` immediately, without a verification
wait, provider task, nickname fill or submission. If this page appears after
submission, `unconfirmed_submission` retains the recovery guard. The
operator reports that opening the same URL in normal Brave works. The difference
in the automated session remains undiagnosed; this evidence does not establish
that the site is generally inaccessible.

The target for all sites is the working Top-Serveurs model: headless browser
automation with 2Captcha. Serveur-prive must complete that rework and its live
acceptance before work continues to the other priority sites. Manual verification
instructions later in this document describe earlier investigations and the
optional interactive fallback, not the intended provider-assisted workflow.

Serveur-prive's new opt-in uses MTCaptcha's existing hidden token field and the
site's own AJAX form submission. Its public page and form JavaScript were read
on 2026-10-18; no live vote or paid provider task was made during development.
The next live gate, after local browser fixture validation, uses existing project
`8fe8d977-e87e-4e1d-af9e-d7ce828b7b10` with `AVR_BROWSER_CHANNEL=brave`,
`AVR_BROWSER_HEADLESS=true` and `AVR_CAPTCHA__PROVIDER=2captcha`:

1. Check `projects show` and `executions` for any unresolved prior submission.
   Recovery must reflect the actual prior outcome before any new vote.
2. Run `inspect PROJECT_UUID --solve-captcha`. An accessible form should return
   `completed` without solving MTCaptcha, filling the nickname or submitting.
3. Run one eligible `vote PROJECT_UUID --solve-captcha` (add `--force` only to
   reactivate a local blocked state). Cooldowns and unresolved guards still apply.
4. Require site confirmation, exactly one new successful history entry, a
   completed execution and persisted eligibility. Then a fresh CLI vote must
   return `not_due` without another provider task or history entry.

An MTCaptcha solution alone does not settle the previous internal-error outcome.
If that error recurs after submission, preserve `unconfirmed_submission` and
investigate the site's recorded result before recovery. Do not repeat paid tasks
to test whether the first submission took effect. Bounded provider-assisted
scheduling is implemented but remains a subsequent live validation gate:
start with `run --once --project PROJECT_UUID --solve-captcha
--max-captcha-tasks 2`, then verify its saved cooldown and task count before a
continuous run. Paid scope is fixed at startup and the task budget spans all
polling cycles in that invocation. Restarting creates a fresh budget.

Local checks for the MTCaptcha rework: locked dependency sync, Ruff formatting
and lint, strict mypy, JavaScript syntax, source/wheel build and clean installed
wheel smoke passed. Full pytest reported 804 passed and 36 browser-startup
failures, with 91.87% coverage. The Playwright CDN returned an HTML
`Site Unavailable` response instead of a ZIP. On continuation, the exact pinned
Chrome and headless-shell version (153.0.8010.12) were downloaded from Google's
official Chrome-for-Testing manifest and extracted successfully. Both report the
expected version but exit with SIGTRAP before page creation in this sandbox,
where `/proc` is absent. The environment automatically rejected the requested
outside-sandbox smoke test because sandbox escalation is disabled. The 27
targeted browser fixtures still fail at startup; their application assertions
have not been validated. Keep the browser gate open. GitHub Actions minutes are exhausted,
so those checks must be completed locally rather than inferred from CI status.

The subsequent scheduler opt-in passed 34 focused budget, CLI and scheduling
checks. Its full local run reported 827 passed and the same 36 browser-startup
failures, with 92.07% coverage. Locked dependency sync, formatting, lint, strict
mypy, source/wheel build and installed-wheel smoke all passed. No live vote or
paid CAPTCHA task was performed. The scheduler change remains draft alongside
the browser rework until the browser gate can run in a compatible environment.

Subsequent Windows validation on the combined branch `e87197f` passed all 41
targeted browser tests on 2026-10-18. At 16:29:14 UTC, headless Brave inspection
with 2Captcha completed page verification and recognized the serveur-prive form.
At 16:33:22 UTC, voting filled the nickname but stopped with `captcha_capture`,
`submission_attempted: false`, and no post-submit requests. The execution
completed without an unresolved guard; the project entered
`manual_action_required`. No recovery command is needed. A retry after the fix
requires `--force` to reactivate that local state while retaining cooldown and
unresolved-execution protections.

The MTCaptcha client includes a no-op `verified-callback` in `getConfiguration()`
even when the site declares none. The original fixture omitted this default,
and the capture bridge rejected it. The revised fixture includes the default;
the bridge checks the site's declared configuration instead, including a
matching site key. Explicit callbacks and configuration changes remain blocked.
The previous 41-test result predates this fix. Live form submission, confirmation,
saved cooldown and subsequent `not_due` remain the acceptance gates.

The supplied history also contains successful serveur-prive entries at
19:28:47 and 21:05:20 UTC on 2026-10-17. Their CAPTCHA completion method was not
reported, so they do not validate this provider-assisted implementation.

The earlier per-site investigation below remains historical evidence.

On 2026-10-13 the operator verified PR #10 on Windows/Python 3.14.7:
349 tests passed with 88.91% coverage, and all four read-only inspections
completed. The operator confirmed these are dedicated test projects and
that the site owners authorized automated integration testing. That
authorization concerns these test targets; it is not a general claim about
the sites' public automation rules.

Use the original URLs below, with nickname `NotCiross`. Keep the existing
projects; do not add duplicates or replace them with example server IDs.

| Site | Authorized operator test URL |
| --- | --- |
| top-serveurs.net | https://top-serveurs.net/minecraft/vote/the-fortress-of-thieves |
| serveur-prive.net | https://serveur-prive.net/minecraft/the-fortress-of-thieves-11312/vote |
| serveur-minecraft.com | https://serveur-minecraft.com/2934 |
| serveur-minecraft-vote.fr | https://serveur-minecraft-vote.fr/serveur/381/voter |

The first serveur-prive.net voting run used the exact URL above. It reached
verification, then returned `network_error` / `navigation` before the adapter
attempted submission. Its execution record was resolved, with no unresolved
guard. The old error handler used the same message for navigation, field
filling, page reads, and session cleanup, so this report does not establish
which operation failed. Confirmed live vote outcomes remain pending.

Priority voting now reports `browser_stage`, `browser_error` on driver
failures, `verification_seen`, `nickname_filled`, and `submission_attempted`.
Selector-presence facts describe the last successfully read page, not
necessarily the page at the instant of failure. Driver messages, form values,
tokens, and query strings are not included. A navigation-interrupted DOM read
is retried at most twice; navigation, filling, and submission are not replayed.
After any attempted submission, an unresolved browser failure still requires
execution recovery before another vote. A closed verification window reports
`browser_closed` instead of a network outage. Keep the window open while the
CLI fills the nickname and submits after verification.

The operator also verified the initial PR #11 diagnostics changes on
Windows/Python 3.14.7: 377 tests passed with 89.49% coverage. A subsequent
history record reported `manual_action_required` after the browser closed
during `form_wait`, before submission. Together with the screenshot of
Cloudflare's `Just a moment...` page, this prompted a snapshot regression:
computed visibility marks `<head>` and `<title>` as hidden, and the adapter
previously discarded them before checking for a verification title.

The adapter now reads document metadata before removing hidden outcome
elements. Synthetic tests cover the snapshot shape, bounded inspection and
voting waits with no submission, and hidden outcomes remaining ignored. An
additional Chromium test exercises the actual snapshot-to-assessment path.
The operator verified these additions on Windows/Python 3.14.7: all 402 tests
passed with 89.64% coverage. The subsequent read-only inspection returned
`manual_action_required` with `assessment: manual`, no nickname or submit
control, and no error code. This confirms live challenge recognition; it
does not establish that the repeated verification completes.

A subsequent `msedge` comparison stopped at `doctor`, so no site inspection
ran. The old doctor labelled every channel as Chromium, always tested
headless mode, and recommended installing Chromium for any launch failure.
That output cannot establish whether Edge was missing or failed for another
reason. Doctor now tests the configured mode and reports a safe category
with channel-specific advice.

The operator then verified PR #12 on Windows/Python 3.14.7: 421 tests passed
with 89.82% coverage. Its headed Edge probe reported `executable_missing`;
Playwright could not find Edge in its expected location. The operator normally
uses Brave, so the next comparison targets that installed browser.

Brave selection uses the same executable resolver for doctor, inspection,
and voting. It checks standard Windows installation locations or an explicit
`browser_executable_path`. Validation uses a separate automation session with
the existing project/route state. It does not reuse the operator's personal
Brave profile or change the original test URL.

After testing the Brave integration branch on Windows, run the following
bounded read-only comparison. Doctor may briefly show a blank window. If
startup succeeds, inspection opens the existing test project:

```powershell
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousTimeout = $env:AVR_MANUAL_TIMEOUT_SECONDS
try {
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_MANUAL_TIMEOUT_SECONDS = "30"
    uv run --locked auto-vote --json doctor
    if ($LASTEXITCODE -eq 0) {
        uv run --locked auto-vote --json inspect "8fe8d977-e87e-4e1d-af9e-d7ce828b7b10"
    }
} finally {
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_MANUAL_TIMEOUT_SECONDS = $previousTimeout
}
```

If Brave is not found, use the Executable Path from `brave://version` as
`AVR_BROWSER_EXECUTABLE_PATH`. Existing explicit-path configuration takes
precedence over automatic discovery. Complete normal verification if prompted
and keep the inspection window open until the CLI returns; do not click Vote.
Record both JSON results. Successful startup does not confirm live voting
compatibility, and a manual challenge outcome remains a verification blocker.

A persistent recognized challenge should return `manual_action_required` with
`assessment: manual`. If the form appears, inspection should complete. Both
outcomes are read-only and do not add a vote history entry.

The operator verified PR #13 on Windows/Python 3.14.7: 442 tests passed with
90.03% coverage. Brave startup succeeded, but automated inspection still
encountered verification. The supplied screenshot shows the voting form in
the operator's regular Brave session. This establishes normal-profile access;
it does not establish why the automation session is blocked or whether longer
waiting will resolve it.

For the next comparison, retain the automation window after a failed read-only
inspection. Use the original configured project and URL:

```powershell
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousHeadless = $env:AVR_BROWSER_HEADLESS
$previousTimeout = $env:AVR_MANUAL_TIMEOUT_SECONDS
try {
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_BROWSER_HEADLESS = "false"
    $env:AVR_MANUAL_TIMEOUT_SECONDS = "30"
    uv run --locked auto-vote --json inspect "8fe8d977-e87e-4e1d-af9e-d7ce828b7b10" --keep-browser-open
} finally {
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_BROWSER_HEADLESS = $previousHeadless
    $env:AVR_MANUAL_TIMEOUT_SECONDS = $previousTimeout
}
```

After the JSON result, the diagnostic message is written to stderr. The browser
remains open for observation until its original tab/window is closed or Ctrl+C
is pressed. Record whether it stays on verification, reaches the voting form,
or shows a browser error. Do not click Vote. No automation continues after the
result, and later page changes do not revise the result or saved session state.
This inspection creates no vote, history entry, or execution intent. Successful
inspection still closes normally; a window already closed cannot be retained.

The operator subsequently verified the observation implementation on
Windows/Python 3.14.7: 461 tests passed in 24.72s with 90.37% coverage. Formatting,
lint, typing, package build and installed-wheel smoke passed. The retained
Brave window continued cycling between Cloudflare's checkbox and verification
spinner after the inspection had returned `manual_action_required`.

A manually opened Brave private window reached the voting form immediately
without a Cloudflare interaction. This points toward an automation-session
difference, but does not identify its cause. The manual screenshot also shows
a link-added tracking query; configured project URLs remain the original ones.
The CLI currently restores its own project/route state, so the next comparison
uses `--fresh-session` to exclude that stored state without deleting it:

```powershell
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousHeadless = $env:AVR_BROWSER_HEADLESS
$previousTimeout = $env:AVR_MANUAL_TIMEOUT_SECONDS
try {
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_BROWSER_HEADLESS = "false"
    $env:AVR_MANUAL_TIMEOUT_SECONDS = "30"
    uv run --locked auto-vote --json inspect "8fe8d977-e87e-4e1d-af9e-d7ce828b7b10" --fresh-session --keep-browser-open
} finally {
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_BROWSER_HEADLESS = $previousHeadless
    $env:AVR_MANUAL_TIMEOUT_SECONDS = $previousTimeout
}
```

Fresh inspection neither reads nor writes the saved project/route session;
it keeps the selected route, original project URL and browser configuration.
Report the JSON result and whether the form appears. A continuing challenge
would show that removing restored state alone does not resolve this run's
verification. It would not identify a particular browser signal or site rule.

The fresh-session revision then passed 468 tests on Windows/Python 3.14.7 in
25.47s with 90.49% coverage. The operator reported immediate form loading with
no Cloudflare interaction, and the screenshot shows the original configured
URL. The site's own image CAPTCHA remains visible. This is evidence that this
fresh automation session reached the form; one comparison cannot establish
the exact cause of the earlier challenge loop.

The same run ended with a generic `network_error` and no inspection metadata.
That output cannot distinguish a window closed during verification from a
driver read failure. Inspection now retains its last DOM assessment and
selector-presence flags, reports `browser_stage` and a safe `browser_error`,
and distinguishes `browser_closed`, navigation, read and session-cleanup
failures. Invalid configuration is classified separately. The visible site's
CAPTCHA is labelled `site_captcha`; Cloudflare interstitial markers are labelled
`browser_challenge`. No raw page content, form values or tokens are returned.

For the next fresh-session inspection, use the same command above with
`AVR_MANUAL_TIMEOUT_SECONDS = "180"`. If the site CAPTCHA is requested,
complete it manually and keep the window open until the JSON result appears;
do not click Vote. A completed inspection is still not a submitted vote. A
closed browser should now preserve useful diagnostics instead of the earlier
generic error. Default voting still restores the existing session; a fresh
inspection neither resets nor replaces that saved state.

On 2026-10-14 the operator verified the final PR #14 revision on Windows/
Python 3.14.7: all 484 tests passed in 27.98s with 90.69% coverage. The fresh
Brave inspection completed after the site's CAPTCHA prompt: `completed`,
`assessment: ready`, `verification_seen: true`, both nickname and submit
controls found, submit enabled, and no error code. This validates read-only
form recognition for the original serveur-prive.net project. No vote was
submitted and the earlier saved session was left intact.

### One vote after explicit session renewal

**Current operator checkpoint (2026-10-14):** the session-renewal revision
passed 505 tests with one expected Windows skip and 90.86% coverage. Two live
attempts at 21:05:30 and 21:07:07 UTC returned
`Erreur : Erreur interne, rechargez la page`. The latest log confirms that the
CLI reached the form after renewal/manual CAPTCHA, filled the nickname and
attempted submission. The supplied screenshot confirms
that message on the original URL. The operator reports a Cloudflare loop
after manually reloading the finalized browser window. Neither report proves
why the submission failed or whether a vote was recorded.

Comparison with the upstream serveur-prive.net script also found an ordering
difference: upstream sets the nickname before waiting for the CAPTCHA token;
the Python workflow filled it afterward. Voting now fills an available,
editable nickname field before prompting for this site's CAPTCHA and does not
refill it after verification. Read-only inspection remains non-mutating. This
aligns the form order without claiming that the timing caused the internal
error; the HTTP response diagnostics are still needed to distinguish causes.

The earlier code marked these two journal entries completed, with no known
cooldown. That is insufficient evidence to retry a generic internal error.
New internal-error results after a click now retain an unresolved execution
guard. Existing records are preserved; they are not retroactively reclassified.
Before repeating the live commands below, review the site's vote/reward record
for `NotCiross` around those timestamps. Do not reset and retry repeatedly or
use `projects recover --not-submitted` based only on this error message.

The next reviewed attempt will include bounded `post_submit_requests` metadata:
HTTP status, coarse response format, request type/method, failure flag and
whether the response had `cf-mitigated: challenge`. Cloudflare documents that
header for challenge responses, including fetch/XHR requests:
https://developers.cloudflare.com/cloudflare-challenges/challenge-types/challenge-pages/detect-response/
The returned candidates are main-frame requests begun after the CLI click:
same-origin mutations and document POSTs to exact adapter-owned form
destinations. They are not guaranteed to identify the vote endpoint. No request
or response body, URL, cookie, token or arbitrary header is exported. A 403
alone does not prove Cloudflare, and a 500 alone does not identify the backend
cause. This change adds evidence and recovery protection; it does not claim
to fix the site's internal error or the later verification loop.

After testing the session-renewal change, use the existing project UUID below.
Stop other CLI browser operations first. `projects reset-session` archives
only this project's configured direct/fixed route and reports a local backup
path. It does not change execution guards, cooldowns, history or eligibility.
For a pool project, supply `--proxy NAME_OR_UUID` explicitly instead; renewal
does not pin the next pool selection or advance its cursor. This validation
sequence assumes the project's existing direct route.

```powershell
$project = "8fe8d977-e87e-4e1d-af9e-d7ce828b7b10"
$previousChannel = $env:AVR_BROWSER_CHANNEL
$previousHeadless = $env:AVR_BROWSER_HEADLESS
$previousTimeout = $env:AVR_MANUAL_TIMEOUT_SECONDS
try {
    $env:AVR_BROWSER_CHANNEL = "brave"
    $env:AVR_BROWSER_HEADLESS = "false"
    $env:AVR_MANUAL_TIMEOUT_SECONDS = "180"
    uv run --locked auto-vote --json projects reset-session $project
    if ($LASTEXITCODE -ne 0) { throw "Session renewal failed" }

    uv run --locked auto-vote --json vote $project --force --keep-browser-open
    uv run --locked auto-vote --json projects show $project
    uv run --locked auto-vote --json history $project
    uv run --locked auto-vote --json executions $project
} finally {
    $env:AVR_BROWSER_CHANNEL = $previousChannel
    $env:AVR_BROWSER_HEADLESS = $previousHeadless
    $env:AVR_MANUAL_TIMEOUT_SECONDS = $previousTimeout
}
```

`--force` permits this single attempt after earlier local/manual failures; it
does not bypass site cooldowns, a disabled project or unresolved execution.
Complete the site's CAPTCHA manually if prompted. Keep the browser open while
the CLI fills the nickname and submits; do not click Vote yourself. The CLI
attempts submission at most once. A failed window retained for observation
does not resume automation after the result. Close it to let the remaining
commands print their results.

Report the four JSON results and whether the site confirmed the vote. If the
outcome is `success`, check for exactly one new successful history entry, a
completed execution, and a future `next_eligible_at`. Only after that confirmed
success, repeat `uv run --locked auto-vote --json vote $project`: it must return
`not_due` without opening a browser or adding another attempt. If an outcome
is uncertain, inspect the site and execution record before recovery; do not
repeat reset/vote to retry it. Session renewal cannot clear that guard.

Before starting, run `uv sync --locked` and `uv run auto-vote init` to update
an existing CLI database. Use `uv run auto-vote doctor` to check the runtime.
Keep the default visible browser for verification and login. Proxy
protocol/provider details are needed for the later routing checks;
proxy passwords stay local in the keyring.

For each site, using your actual server URL and nickname:

1. Add the project and explicitly choose direct, fixed, or pool routing.
2. Run `auto-vote inspect PROJECT_UUID`. Record whether the expected form,
   cooldown, or manual challenge is recognized. This command does not vote.
   Allow delayed content to load and complete any prompted verification or
   consent in the visible browser, without clicking Vote. If recognition still
   fails, collect `auto-vote --json inspect PROJECT_UUID` for safe diagnostics.
3. Run one `auto-vote vote PROJECT_UUID` when you intend to vote. In the
   visible browser, complete any required login, consent, or verification.
4. Check that the site confirms the vote and that history contains exactly
   one success with the selected proxy ID. Check the site's vote/reward record.
5. Immediately repeat the command: it must report not due without submitting.
6. Restart the CLI and confirm the cooldown and browser session survive.
7. Repeat after the cooldown with a fixed proxy and with a two-member pool.
8. Test an unavailable proxy: expect bounded retries/quarantine and no direct
   fallback. Test an empty pool: expect a configuration result.
9. Distinguish a target outage from an explicit proxy failure. A timeout or
   target 5xx must not increase proxy failure counters. A proxy authentication
   failure must not be reported healthy.
10. If an execution is interrupted, stop the runner and inspect `executions
    PROJECT_UUID` and the site. `vote --force` must remain blocked. Resolve it
    with `projects recover --not-submitted` only when no submission occurred,
    or `projects recover --not-before TIMESTAMP` using a safe future deadline.
    No success should be added merely by recovering. Test deliberate crashes
    only with fixtures; do not cause ambiguous live votes just for testing.

Record date, app commit, Python/Windows versions, site, route mode, and observed
outcomes. Do not include proxy passwords, cookies, tokens, or unredacted browser
state in reports. A selector mismatch or unknown response needs a minimal
redacted DOM sample before changing an adapter.

For a useful report, include these fields:

```text
App commit / version:
Windows / Python versions:
Site and project URL:
Route: direct / fixed / pool (proxy protocol, no credentials)
Inspection result:
Vote result and actual site confirmation:
Second immediate attempt:
Restart / cooldown result:
Proxy failure / quarantine result:
Observed error or redacted fixture:
```

Release v0.1.0 only after the priority workflows are validated on Windows and
all blocking failures have been resolved. The remainder of the upstream catalog
is tracked separately; no claim of full upstream parity is made for this alpha.
