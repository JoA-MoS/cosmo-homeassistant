# Offline verification — Family Connection 0.6.0

Branch: `homer/family-connection-support`.
Baseline: `fork/main` / `bb5c0df` (130 existing regressions).
Manifest: `0.6.0`. No commits, push, deployment or production installation were
performed for this implementation.

## Environment and repeatable commands

- Project-local `.venv`: Python 3.13.13, Home Assistant 2026.2.3, aiohttp 3.13.3.
- `pytest-homeassistant-custom-component==0.13.316`, pytest 9.0.0,
  `aioresponses==0.7.9`, Ruff 0.17.8.
- Install test-only tooling with:
  `uv pip install --python .venv/bin/python -r requirements-test.txt`.
- All vendor fixtures are **synthetic**, not captured account data. Network sockets
  are blocked by pytest; Unix sockets are allowed for asyncio. No credentials,
  browser session or live vendor service was accessed by this implementation task.

```sh
.venv/bin/python -m pytest -q \
  --cov=custom_components.cosmo --cov-report=term-missing --tb=short
.venv/bin/ruff check --isolated --select E4,E7,E9,F,I,UP custom_components tests
.venv/bin/ruff format --exclude const.py --check custom_components/cosmo tests
git diff --check
```

Post-review result: **184 passed in 6.02s**, **95% statement coverage**
(992 statements, 45 uncovered). Isolated Ruff E4/E7/E9/F/I/UP checks and
`git diff --check` passed. Statement coverage is not branch coverage or evidence
of live vendor compatibility. The original implementation had 175 passing tests;
the review fixes add nine real-HA lifecycle/backoff cases.

Focused backend suite:

```sh
.venv/bin/pytest -q tests/test_family_api.py tests/test_family_ha.py
```

Post-review result: **54 passed in 1.29s**. The original 130 tests are retained; the initial
legacy setup tests now explicitly select the legacy backend before submitting
email/password. Their legacy assertions and identity/freshness regressions remain.

## Actual red → green evidence

1. Before `family_api.py` existed, `.venv/bin/pytest -q tests/test_family_api.py`
   failed collection with `ModuleNotFoundError` for the missing new backend.
   An earlier attempt identified the missing test-only `aioresponses` dependency;
   it was installed locally and pinned before collecting the backend red result.
2. The first implementation passed its initial direct synthetic transport/cookie
   tests: **10 passed in 0.42s**. Together with existing tests: **140 passed in
   2.60s**.
3. A separately added bounded-concurrent-expiry regression was run before fixing
   the discovered refresh-failure behavior:

   ```sh
   .venv/bin/pytest -q tests/test_family_api.py::test_concurrent_failed_refresh_is_bounded
   ```

   **1 failed in 0.31s**: five concurrent expired reads made **five** refresh
   requests instead of one. After latching invalid authentication for this client,
   the same command returned **1 passed in 0.19s**. A successful concurrent-refresh
   barrier test also verifies exactly one shared renewal and bounded replays.
4. Real HA flow tests exposed that `await close()` on an HA-created session is
   overridden and does not dispose it. Cleanup now detaches the private session,
   without closing HA's shared connector. Explicit cancellation and HA-stop tests
   verify `session.closed`. Two-entry startup tests also account for HA's automatic
   initialization of other registered entries during first domain setup.

5. Review regressions, before fixes: real HA setup/retry emitted an extra refresh
   before `Retry-After: 3600` expired. The refresh, devices and initial-metadata
   variants failed with request counts **2 != 1**, **3 != 2**, **4 != 3**
   (**3 failed in 0.36s**). Delayed reads after unload and after external reauth
   both overwrote replacement cookies with obsolete cookies (two failures in the
   initial five-case red run). After the minimal fixes the initial focused command
   returned **5 passed in 0.41s**.
6. Expanded lifecycle tests cover a response that finishes despite cancellation,
   including a late HTTP 503, repeated writes by the current owner, and auth flows sharing the
   same entry's deadline. Before sharing deadlines with those flows, their tests
   returned **2 failed in 0.40s** (`cannot_connect` instead of `rate_limited`, due
   to an unwanted request). All nine added cases now pass in the full suite.
   Entry removal is verified to clear the non-secret runtime retry state.

## Coverage of the behavior

- Private cookie jars, distinct from each other and HA's shared session; cookie
  round trips retain host-only/domain scope, path, expiry, Secure and HttpOnly.
  Expired cookies are skipped. Malformed storage and arbitrary domains are
  rejected as auth failures; domain suffix tricks do not broaden scope.
- Synthetic `aioresponses` HTTP requests exercise OTP endpoints, 401 refresh and
  one replay, repeated failure, permission-denied 403 (no renewal), CAPTCHA stop,
  wrong/expired OTPs, 429 delays, redirect rejection, explicit 30-second timeout,
  path-injection guards and sanitized transport errors without exception context.
- Real HA setup screens default to an explicit Family Connection selector;
  masked six-digit OTP handling never saves a code/password in entry data.
  Redisplaying a screen sends nothing; resend is explicit and delayed. Wrong OTPs
  have no automatic retries. Cancelled flows and stopped HA dispose sessions.
- Real HA setup restores cookies, refreshes, verifies watch ownership, and persists
  rotated sessions without reload loops. Restart-like unload/setup and options
  reload preserve entities and replace/cancel timers. Invalid stored sessions
  trigger HA reauthentication. Family reauth checks the stored watch ID; wrong
  accounts cannot silently select another watch. Reconfigure remains on Family
  Connection and never requests a legacy password.
- Family cached metadata exposes only battery, charging, GPS and fix time. The GPS
  timestamp is exclusively `location_updated_at`; generic metadata update times
  never rescue invalid GPS. Address/location strings are discarded. Unknown model
  stays unknown, missing precision is the documented 100 m estimate.
- Exactly four Family entities are registered: GPS tracker, battery, last fix,
  charging. No SOS, powered-off, base-battery, firmware or active-locate entity is
  created. Both backends share the existing validated normalization, default
  60-minute / 5–240-minute options and independent ten-minute cache polling.
- Real HA published-state tests expire coordinates locally without an extra cloud
  request. Invalid/nonfinite/out-of-range/stale/future GPS becomes unavailable.
  Two Family entries have independent timers and jars. Options reload preserves
  registry identity and cleans the old session/timer.
- Setup retry limits apply even when the 429 occurs on first devices/metadata
  reads; setup retries perform no HTTP requests while the shared deadline is active,
  and work resumes after expiry. Backoff survives unload/reload and explicit auth
  changes for the same entry, but is process-local, not persisted over HA restart.
- Shutdown revokes cookie callbacks before awaiting cancellation, waits for active
  requests (excluding its own task), and rejects late responses. External entry-data
  revisions revoke stale writers before unload; own cookie rotations advance their
  expected revision. No obsolete response replaces cookies or coordinator data.
- Existing legacy transport, auth, identity migration, privacy, stale-data,
  options, concurrent locate and unload regressions continue passing.

`aioresponses` substitutes synthetic HTTP responses; cookie ingestion from a real
server and a real vendor authentication exchange are not established by those
mocks. Cookie serialization/scope tests operate on genuine aiohttp CookieJar
objects. Serialization uses aiohttp's host-only/expiration metadata internals;
changes in future HA/aiohttp versions need regression testing.

## Evidence boundary / remaining live validation

Public schema evidence is from the provided read-only Family Connection React
bundle: `/otp/send` with email, `/otp/verify` with OTP/email, `/otp/refresh`, and
`/web-portal/devices` whose consumer accesses `imei` and `username`. No optional
model field was assumed. The portal's CAPTCHA fallback is deliberately not copied.

The project reviewer previously verified HTTP 200 in an authorized logged-in
browser for parent metadata/location and session refresh. Supplied metadata keys:
`battery_charging`, `battery_level`, `battery_updated_at`, `client_id`, `created_at`,
`latitude`, `location`, `location_fetched`, `location_updated_at`, `longitude`,
`safe_zone`, `school_mode`, `updated_at`. Supplied refresh keys: `expiresIn`,
`email`, `isFireflyUser`. These are reviewer-reported browser observations, **not
live tests performed by this implementation** and not simulated provider results.

Still unverified live: server-side email-code authentication under vendor security
checks, actual issued-cookie domain/lifetime behavior, persistence after a real
restart, long-running refresh, real watch reporting cadence/accuracy, and JrTrack
Pro compatibility through this HA integration. No compatibility claim should be
made until authorized live integration validation. This backend cannot actively
locate a watch; no unsupported controls have been invented.

Only HA 2026.2.3/Python 3.13 was exercised. Review and publication must precede
production installation. Authentication secrets belong directly in HA screens,
never chat or checked-in fixtures. Config-entry sessions and backups are sensitive;
see README privacy guidance. Removing address entities does not erase history or
backups, and no cloud-derived signal is an emergency/safety guarantee.
