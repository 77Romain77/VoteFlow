# Adapter development

Adapters own URL recognition, form controls, outcomes, and cooldown parsing.
The engine owns persistence, routing, retries, and scheduling. Inject browser
and HTTP transports through `VoteContext`; do not create clients in adapters.

The four priority adapters are in `src/avr/adapters/sites/priority.py`. Their
pure `assess` functions are separate from the asynchronous interaction loop.
Different DOM contracts have separate recipes and explicit parsing branches.
A family abstraction is appropriate only after multiple fixtures prove shared
behavior. Site registration is explicit in `adapters/collections.py`.

## Evidence rules

- Recognize an exact host and valid server path; refuse unrelated redirects.
- Check cooldown and verification before attempting a submission.
- Require the configured nickname when the site needs one.
- Attempt at most one automated submission in a browser session.
- Count success only after that action and explicit site-specific evidence.
- Treat transport failure after submission as ambiguous and do not retry it
  automatically. Page load, HTTP 200, or an absent error are never success.
- Keep the site's eligibility timestamp separate from local retry timing.
- Use timezone-aware UTC values. Parse a provided countdown before relying
  on the site's configured default.

## Adding an integration

1. Inspect current upstream and site behavior, recording exact source refs.
2. Write minimal fixtures under `tests/fixtures/sites/IDENTIFIER/` for a form,
   success, cooldown, verification, rejection, and unknown response.
3. Implement strict URL parsing and a pure outcome parser.
4. Add transport-backed inspection and bounded submission behavior.
5. Test that pre-existing success/cooldown never counts as a fresh vote.
6. Test the browser workflow with intercepted requests or localhost fixtures;
   never use automated tests to cast live votes.
7. Register the adapter and update `docs/reference/site-catalog.toml` and its
   maturity totals. Keep aliases attached to their owning integration.
8. Record separate operator validation before declaring live support.

`executable` means a submission path exists. It does not mean live-validated.
The older draft adapters are retained as experimental work and must meet this
validation process before any release claim is made about them.
