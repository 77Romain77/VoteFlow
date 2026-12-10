# CLI release work

## Agreed scope — 2026-10-13

- Python 3.14+, uv, typed interfaces, PEP 8 formatting and automated checks.
- Windows is the primary runtime; Linux remains a secondary CI target.
- CLI first. UI work starts after the v0.1.0 CLI release is ready.
- Priority sites: top-serveurs.net, serveur-prive.net,
  serveur-minecraft.com, serveur-minecraft-vote.fr.
- Both explicit fixed proxy assignment and persistent proxy pools.
- No compatibility obligation to the discontinued draft.
- Long-term goal: implement and validate the entire upstream catalog.

## Implemented in the first alpha

The existing domain/transport/persistence boundaries and useful regression
coverage were retained and adapted. The alpha adds the four priority Python
workflows, round-robin pool selection and imports, persisted proxy health and
quarantine, isolated project/route browser state, Windows signal handling,
single-voter locking, JSON output, Python 3.14/uv packaging, and Windows/Linux
CI. The previous fixed-proxy-only instruction has been replaced to reflect
the user's explicit pool requirement.

The catalog has 126 logical reference integrations. There are 19 registered
reference adapters plus one test-only adapter; 14 reference adapters have
executable paths, three are fixture-validated foundations, two are manual-only.
The other 107 reference integrations are not registered. Executable code is
not evidence of successful live operation.

## v0.1.0 release gates

- All quality, migration, packaging, and browser fixture checks pass on Windows.
- The four priority sites pass the operator validation procedure using actual
  server URLs, nicknames, and the intended proxy provider.
- CAPTCHA/consent/login interaction, proxy authentication, known cooldowns,
  failure recovery, and restart behavior are validated on the user's Windows
  runtime.
- No outstanding defect that risks duplicate submissions, false success, lost
  state, exposed proxy credentials, or silent direct fallback.

## Reliability alpha (0.1.0a2)

- Persist an execution journal before adapter entry and resolve it atomically
  with the outcome; interrupted and uncertain executions require review.
- Add `executions` and `projects recover`, preserving cooldowns and recording
  recovery decisions without inventing successful votes.
- Use an additive migration from `0001_cli`; keep existing CLI alpha data.
- Quarantine only explicitly identified proxy failures; leave generic site,
  timeout, and ambiguous tunnel errors out of proxy failure counters.
- Exercise actual child-process termination, cancellation, failed persistence,
  stale snapshots, migration preservation, and recovery lock contention.

Live operator validation remains the next release gate. These changes do not
change adapter maturity or assert live compatibility for any catalog entry.

## Following work

Migrate the remaining catalog in small reviewed batches, prioritizing real
operator demand and current site evidence. Provider-specific VPN imports,
custom PAC routing, broader CAPTCHA-provider coverage, richer session
management, and extension-data imports remain future work. Determine
which are needed during CLI validation. Keep coverage honest: unsupported
entries remain visible in `sites catalog`, not advertised as working adapters.

## Experimental Top Serveurs HTTP path

An explicit `--http` command option adds a fixture-validated alternative for
`top-serveurs.net`, retaining the existing `top-games-net` identity. Playwright
and scheduler behavior remain the default. This prototype has a provider-neutral
standalone Turnstile boundary and a keyring-backed 2Captcha implementation,
with one paid task maximum per explicit HTTP attempt. Inspection is free and
read-only. Static-form recognition and HTTP acceptance still require operator
validation; this adds no new logical integration or live-validation claim.
See [experimental HTTP](../experimental-http.md) for limitations and commands.


## Experimental browser CAPTCHA assistance

`inspect --solve-captcha` and `vote --solve-captcha` keep the existing Playwright
session and make 2Captcha available only to the explicitly selected command.
The implemented scope is top-serveurs.net, serveur-prive.net, and
serveur-minecraft.com (standard reCAPTCHA v2).
One page-challenge task is permitted per
execution; voting additionally permits one form-widget task by default.
Explicit `--retry-csrf` permits one additional form task only after the reviewed
serveur-minecraft rejection and a new native form in the same browser context.
Scheduler opt-in uses these bounds plus its unchanged command-wide task limit.
No new logical adapter or live provider-validation claim is introduced.
The first operator gate is reaching a recognizable vote form with
browser inspection, followed by a single eligible vote. See
[browser CAPTCHA mode](../browser-captcha.md) for setup and limitations.

On 2026-10-18 the operator completed one direct Top-Serveurs vote with Brave
headless and 2Captcha form assistance, then verified saved cooldown enforcement
in a fresh CLI process. Page challenges, proxy routes, the other priority sites,
and unattended provider-assisted scheduling remain unvalidated. The subsequent
serveur-minecraft.com inspection encountered a Cloudflare access refusal;
authorized test access needs resolution before that site's live gate continues.
See [operator validation](../operator-validation.md) for the recorded evidence.

The operator clarified on 2026-10-18 that the successful Top-Serveurs technology
is the target for all sites: headless Playwright with automated 2Captcha, rather
than a return to interactive CAPTCHA completion. Rework serveur-prive.net first,
then continue to serveur-minecraft.com and serveur-minecraft-vote.fr. Normal
Brave access works for serveur-minecraft.com on the operator's machine; the
automated-session access refusal still needs separate diagnosis.

Serveur-prive now has an MTCaptcha provider contract and an exact AJAX submission
gate, preserving its own FormData/CSRF/session handling. Shared budgets, fixed
routes, inspection restrictions and unresolved-submission recovery still apply.
This does not add a logical adapter. Bounded
scheduler opt-in is now implemented with `run --solve-captcha
--max-captcha-tasks N` and repeatable `--project` selection. It freezes the paid
scope at startup and stops between projects when the shared budget is exhausted.
Its live gate follows each selected site's eligible provider-assisted vote.

The 2026-10-18 serveur-prive inspection reached the form after provider-assisted
page verification. The subsequent vote stopped before submission with
`captcha_capture`: runtime configuration includes a default no-op callback,
which the initial bridge incorrectly rejected. The bridge now checks the site's
declared configuration and the fixtures include that vendor default. The
operator then passed all 17 MTCaptcha browser tests and confirmed a direct
headless vote at 16:48:02 UTC. History/execution state persisted, followed by a
fresh-process `not_due` result with unchanged history and a 90-minute cooldown.
PR #23 is squash-merged. PR #24's selected provider-assisted scheduler run is
the next live gate; proxy routes and the other priority sites remain pending
at that checkpoint.

PR #24 subsequently passed one eligible direct Top-Serveurs scheduler run on
2026-10-18 (one task, site-confirmed vote, saved two-hour cooldown), followed by
an empty run using zero tasks and unchanged history. It is now squash-merged.
Serveur-minecraft.com is next: its public native POST/checkbox v2 contract has
provider support and synthetic regressions, including shared scheduler budgets.
The controlled client-side comparison reached the form with a visible-mode
User-Agent while both default-headless controls were blocked. The shared
transport now derives its headless default from the running browser before
navigation, preserving saved provider identities. Validate the production
headless inspection path next; no live provider-assisted vote is claimed.

The production headless inspection and the 67-test Windows browser regression
gate subsequently passed. The first assisted POST returned a CSRF rejection;
the execution completed as a site error without vote confirmation or cooldown.
The free baseline and simulated-preparation probes subsequently preserved the
outgoing CSRF field, session cookie, Origin and Referer. Explicit session archival
did not fix the assisted vote. A manual browser attempt reproduced the CSRF
error, followed by a confirmed vote after solving the returned form again.
Keep the provider-voting gate open while validating the opt-in, once-only CSRF
recovery. Respect the successful manual vote's external three-hour cooldown;
its success is not present in CLI history.
