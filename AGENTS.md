# Auto Vote contributor guide

Keep domain, adapter, engine, transport, persistence, and CLI boundaries separate.
Adapters receive transports through `VoteContext`; they never construct HTTPX or Playwright.
The scheduler must remain site-agnostic, persistent, UTC-aware, and deterministic.

Public APIs require PEP 257 docstrings and complete typing. Prefer immutable value objects,
enums, small modules, and dependency injection. ORM records must not reach presentation code.
Add deterministic tests for every behavior and never contact live voting sites from tests.

Before committing run `ruff format --check .`, `ruff check .`, `mypy src`, and `pytest`.
Run the full CI checks locally before submitting code, including real-browser
fixture tests, package build and `tools/wheel_smoke.py`. GitHub Actions minutes
are exhausted as of 2026-10-18. Report any environment-blocked checks explicitly;
do not count them as passing or routinely delegate the automated suite to the user.
Support both explicitly assigned proxies and user-configured proxy pools. Select a route
before an execution and keep it fixed for the entire browser/HTTP session. Persist pool
selection and health; never silently fall back to a direct connection. Keep each project
and route session isolated. Adapters must report unresolved verification as
`MANUAL_ACTION_REQUIRED`; interactive mode lets the user complete it in the browser.
The user approved replacing the old fixed-proxy-only scope on 2026-10-13.

Browser page loading is never success: an adapter may return `SUCCESS` only after an action was
performed and adapter-specific evidence verified it. Keep external `next_eligible_at` separate from
local `next_attempt_at`; blocked projects require an explicit reactivation. Persist attempts only
after adapter execution, not for disabled/not-due preconditions. Resolve ambiguous external IDs by
requiring UUIDs. This rewrite starts a new schema with no legacy-data compatibility. Use executable
Alembic migrations and upgrade/downgrade tests;
never restore `metadata.create_all()` as application schema management. Environment values override
TOML with nested models merged. Proxy secrets remain keyring-only, percent-encoded, and transactionally
compensated when persistence fails.

Reference migrations must update `docs/reference/site-catalog.toml` and the migration plan. Keep
registry collections explicit and grouped; never use filesystem discovery or a 100-import default
registry. Reuse immutable family configuration only after fixtures prove sites share behavior.
Separate URL, HTML/JSON, eligibility, cooldown, request, and evidence parsing from side effects.
Fixtures belong under `tests/fixtures/sites/<identifier>/`, must be minimized and synthetic, and load
through the shared helper. HTTP 200, page load, action completion, CAPTCHA absence, or no visible
error is never success. Validate required nicknames at project creation and adapter execution.

Catalog entries represent logical integrations, with primary domains and aliases explicitly owned;
do not count aliases as integrations. Every entry needs structured repository/file/identifier
provenance. Keep migration maturity accurate: registered, fixture-validated, manual-only, and
executable are distinct. Candidate families remain documentation-only until fixtures prove shared
URL, DOM/API, eligibility, submission, and outcome evidence.
