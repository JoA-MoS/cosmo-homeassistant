# Offline verification — privacy/reliability hardening

Baseline: `f70c51cf2f72b5945c22653adf2ef3ef6e01fa18`.
Branch: `homer/privacy-reliability-hardening`. Manifest: `0.5.0`.

## Environment

- Project-local `.venv`, created with `uv venv --python 3.13 .venv`.
- Python 3.13.13, Home Assistant 2026.2.3,
  `pytest-homeassistant-custom-component` 0.13.316, pytest 9.0.0.
- Install reproducible test tooling with
  `uv pip install --python .venv/bin/python -r requirements-test.txt`.
- All vendor requests mocked. Pytest blocks network sockets, allowing Unix
  sockets required by asyncio. No production credentials or household access.

## Red → green evidence

Before implementation, the first regression suite ran against the unchanged
baseline: **46 failed, 6 passed**. Failures demonstrated stale/malformed GPS
being exposed, fabricated zero accuracy, unknown safety flags becoming boolean
states, exposed phone metadata, absent reauthentication, duplicate locate work
and missing unload cancellation, absent auth recovery, and unsanitized errors. The initial
socket guard configuration also needed `--allow-unix-socket` for asyncio; this
was corrected before collecting the behavioral red results.

An additional compatibility test for an empty HTTP 200 command response was
run separately before its fix: **1 failed**, then included in the final suite.

Final command:

```sh
.venv/bin/python -m pytest -q \
  --cov=custom_components.cosmo --cov-report=term-missing --tb=short
```

Result: **104 passed in 3.25s**, **97% statement coverage** across the integration
(549 statements, 17 uncovered). API, tracker, sensor, binary sensor, button and
base entity modules have 100% statement coverage. This is not branch coverage
or proof of live API correctness.

The suite includes real HA config-entry setup/unload, entity/device registry
migration, reauthentication with preserved entity IDs, failed-cloud availability,
and local timer expiry of an unchanged stationary fix. It also covers timestamp
boundaries/UTC offsets, malformed data, precision fallback, explicit booleans,
concurrent bounded auth recovery, error sanitization, locate deduplication and
racing unload cancellation.

Additional checks:

```sh
.venv/bin/ruff check --isolated --select E4,E7,E9,F,I,UP custom_components tests
.venv/bin/ruff format --isolated --exclude const.py --check custom_components tests
git diff --check
```

Ruff checks pass. `const.py` is intentionally excluded from formatting to avoid
unrelated changes. All integration and test Python sources are AST parsed, and
integration/HACS JSON files are parsed separately.

## Strict local expiry regression

The reviewer-reported gap was reproduced before the timer fix: **8 new tests
failed**, including a real HA tracker still showing `not_home` with coordinates
at age 30 minutes 1 second, before its next cloud poll.

The final suite contains nine local-expiry tests. The boundary test starts with
a 29-minute-old fix, advances 61 seconds, and reads `hass.states`: the tracker is
`unavailable`, latitude/longitude attributes are absent, and coordinator data
has both coordinates set to `None`. The vendor client still has exactly **one**
read (initial setup), proving expiry made no extra vendor fetch. The independent
ten-minute poll then still fires on its original schedule.

Additional tests verify unchanged fixes cannot extend the deadline, newer fixes
replace it safely, invalid/missing/future data cancels the timer, unload removes
the timer without later notifications, and local expiry does not turn a failed
cloud update into a successful one. The timer uses HA's UTC time-point scheduler
and publishes through coordinator listeners without resetting polling.

## Boundaries and remaining validation

- No install into Home Assistant, live vendor/watch call, commit, push, or
  deployment was performed. The fork branch/release must be published and its
  selected revision checked before a household installs it.
- Only HA 2026.2.3/Python 3.13.13 was exercised; newer/older Core versions and
  actual private API compatibility were not tested.
- A local deadline timer publishes unavailable state and scrubs coordinates at
  30 minutes, independently of the ten-minute cloud poll. HA event-loop execution
  is still required. The fallback 100 m accuracy is an estimate, not a measured guarantee.
- Removing old address entities/IMEI registry metadata does not delete recorder
  history, backups, exports, or third-party copies.
- Unload cancels HA polling but cannot retract a previously accepted watch-side
  turbo command; that command may last until its configured duration expires.
- These cloud-derived signals are not an emergency or child-safety guarantee.
