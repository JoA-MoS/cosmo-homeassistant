# Cosmo Kids Watch — Home Assistant fork

Unofficial, cloud-dependent integration for [COSMO](https://cosmotogether.com/)
watches. Version **0.6.0** adds a **Family Connection email-code backend** beside
the existing **legacy Mission Control / FiLIP password backend**.

> Not affiliated with COSMO Together or FiLIP. Private APIs can change, be delayed,
> or become unavailable. This is not an emergency monitor, safety system, or proof
> that a child is safe or at home. Use the official app and independent contact
> methods when location or safety matters.

## Development status and compatibility

This work is on **`homer/family-connection-support`** in
[JoA-MoS/cosmo-homeassistant](https://github.com/JoA-MoS/cosmo-homeassistant), based on
`fork/main` revision `bb5c0df`. The original project is
[kunalkhosla/cosmo-homeassistant](https://github.com/kunalkhosla/cosmo-homeassistant).
This branch has not been deployed to a household Home Assistant instance.

**JrTrack Pro is the intended Family Connection target, not a verified compatibility
claim.** Offline regression tests do not establish live integration compatibility.
No model is invented from a device identifier; Family Connection discovery only
uses the publicly evidenced `imei` and `username` fields. Its model remains unknown.
Legacy entries keep their existing backend, identities and vendor-reported model.

Evidence boundaries:

- The public Family Connection React bundle shows email OTP send/verify/refresh
  endpoints and device-list use of `imei` and `username`.
- Prior authorized, logged-in browser inspection by the project reviewer returned
  HTTP 200 for parent metadata/location and session refresh. Metadata fields were
  `battery_charging`, `battery_level`, `battery_updated_at`, `client_id`,
  `created_at`, `latitude`, `location`, `location_fetched`, `location_updated_at`,
  `longitude`, `safe_zone`, `school_mode`, `updated_at`. Refresh had `expiresIn`,
  `email`, `isFireflyUser`.
- This implementation task accessed no credentials, browser sessions or live vendor
  endpoints. Server-side OTP authentication, cross-host cookie behavior on a real
  account, real-watch reporting, restart recovery and long-running refresh remain
  **unverified live**. See [TESTING.md](TESTING.md) for offline results.

## Setup (after review and publication)

Use HACS's **Custom repositories**, category **Integration**, with
`https://github.com/JoA-MoS/cosmo-homeassistant`. Confirm the installed revision
actually includes reviewed 0.6.0 code; an unpublished branch is not automatically
available through HACS. Manual installation copies only `custom_components/cosmo`
into the matching HA configuration directory. Do not overwrite other integrations.
If upgrading an old installation, remove its obsolete `geocode.py`.

After restarting HA, open **Settings → Devices & Services → Add Integration →
Cosmo Kids Watch**:

1. Choose **Family Connection (email code)** (default) or **Legacy Mission Control
   (password)** explicitly. Existing entries without a backend field remain legacy;
   they are not silently migrated to the new service.
2. For Family Connection, enter the parent email **directly in the Home Assistant
   setup screen** to send one code. Enter the six ASCII digits in the masked code
   field, without spaces. Never send a code/password/session cookie in chat.
3. Resending is explicit: select **Send another code** instead of verifying. A
   minimum 60-second resend delay and provider `Retry-After` delays are enforced.
   Redisplaying a form never sends another code. Wrong or expired codes do not
   trigger automatic retries.
4. If CAPTCHA is required, setup stops. Complete interactive verification in the
   official Family Connection portal and start setup again. There is no CAPTCHA
   solver, fallback, emulation or bypass in this integration.
5. Choose the watch when multiple watches are available. Add the integration again
   for another watch. Watches are deduplicated within each backend.

Legacy setup continues to use parent email/password. Reauthentication checks that
its backend's device list contains the **currently selected watch**, changes only
credentials/session, and preserves identity. **Entry ⋮ → Reconfigure** can select a
replacement on the same backend; Family Connection never asks for a legacy
password. Entity/device identities remain anchored to the config entry, including
after replacing a watch. New Family Connection entry unique IDs have a backend
namespace; existing legacy unique IDs are not migrated.

## Entities and cached data

One HA device per selected watch:

| Entity | Family Connection | Legacy FiLIP |
|---|---|---|
| GPS tracker | Cached latitude/longitude with validated fix time | Cached validated GPS |
| Battery sensor | `battery_level` (0–100), invalid/missing is unknown | Existing battery report |
| Charging binary sensor | Explicit boolean interpretation of `battery_charging` | Not added |
| Last location fix sensor | **Only** `location_updated_at` | Existing `gpsDate` |
| Request location button | **Not supported or created** | On-demand active tracking/turbo |
| SOS/emergency, powered off | **Not supported or created** | Existing reports; unknown when invalid |
| Charger/base battery, firmware | **Not supported or created** | Existing diagnostic sensors |

Family Connection only accesses activation API `/otp/send`, `/otp/verify`,
`/otp/refresh`, `/web-portal/devices` and parent API
`/client-metadata/client/<validated-id>`. IDs are validated and path quoted. It
never accesses profile, accounts, messages or billing. Unused metadata including
`location`/address, school mode and safe zones is discarded, not stored in HA
states. Battery update times or generic `updated_at` **never substitute for GPS
time**. Metadata reads do not request an active location fix.

There is no reverse geocoding, public Nominatim request, address sensor or address
attribute. HA local zones may still label locations without external geocoding.
Legacy upgrades remove the old address entity and IMEI serial-number registry
field while preserving other device/entity IDs. This does not erase older history.

## Freshness and uncertainty

Both backends poll the last-known cloud cache **every 10 minutes**; scheduled reads
do not intentionally wake the watch or change its reporting interval.

- Maximum GPS fix age defaults to **60 minutes**. Configure each watch through its
  **Configure / Options → Location timeout (minutes)**: whole numbers **5–240**.
  Saving reloads only that entry, preserves identity, and replaces its local timer.
- Invalid/missing GPS time, coordinates outside latitude `[-90,90]` or longitude
  `[-180,180]`, nonfinite/partial coordinates, or a timestamp more than **5 minutes
  in the future** makes the tracker unavailable with no coordinates. ISO timestamps
  are normalized to UTC; timezone-less ISO timestamps are interpreted as UTC.
- A local timer scrubs coordinates at the chosen timeout without waiting for a
  cloud poll or making another vendor request. An unchanged fix cannot extend its
  lifetime. Expiry does not falsely turn a failed cloud update successful.
- Missing/invalid accuracy is conservatively shown as **100 m**, an estimate, not
  measured precision or a guarantee; actual error may be larger. Family Connection
  has no verified precision field. Legacy positive radius is rounded upward.
- The default accommodates a 30-minute watch reporting interval. It is separate
  from HA polling. There is **no nighttime exception**; a 7 AM–7 PM watch schedule
  does not justify retaining stale coordinates overnight.

Only the **legacy** Request location button wakes the watch through active
tracking (about every 10 seconds for five minutes). Overlapping presses share one
per-entry window. Unload cancels HA timers and polling, not an already accepted
watch-side command. Action errors are surfaced to HA; acceptance is not proof of a
new fix. There is no separate `cosmo.request_location` service.

## Session security, privacy and retention

Family Connection uses a dedicated HA-created HTTP session with a **private cookie
jar**, never the shared integration cookie jar. HTTPS requests are limited to
`activation.api.cosmotogether.com` and `parent.api.cosmotogether.com`, have a
**30-second total timeout**, and disable redirects. Stored cookies are validated
against those exact host domains or the common `cosmotogether.com` domain (domain
cookies only). Host-only/domain scope, path, expiry, Secure and HttpOnly are
preserved. Expired cookies are skipped. Nothing is sent to arbitrary cookie domains.

Family Connection stores the email, selected device identifier/name and **session
cookies as secrets in `.storage/core.config_entries`**. The integration does not
encrypt this data. No password or OTP is saved for this backend; the OTP exists
only during the submitted verification request. Restore is followed by a bounded
refresh and ownership check; an invalid session triggers HA reauthentication.
A cached read returning 401 permits one serialized refresh and one replay, not
recursive retries. Concurrent invalid-session failures do not create repeated
refreshes. A generic 403 is treated as permission denied, not automatically as
expiry. Rotated cookies are persisted without causing a reload loop. Entry unload,
failed setup, cancelled flows and HA stop dispose their sessions/timers; an open,
abandoned form retains its private session until HA removes it or HA stops.
In-flight reads are cancelled and obsolete cookie writers are revoked on shutdown;
external session replacement cannot be overwritten by an old client's late response.
Provider `Retry-After` deadlines survive automatic setup retries, unload/reload and
reauthentication/reconfiguration for the same entry, without blocking HA with a
long sleep. This non-secret backoff is **process-local**, cleared on entry removal,
and does **not** survive an HA restart. New-entry forms keep their own backoff.

Legacy email/password remain in config-entry storage for restart recovery;
access/refresh tokens stay in memory. Its existing one serialized token recovery
(refresh with password-login fallback), one replay and reauth behavior is retained.
Errors do not log raw transport exceptions, response bodies, headers, cookies,
codes or credential-bearing URLs. There is no public diagnostics export of sessions.

Protect the HA host/configuration directory as an account credential store:

- **Backups may contain active Family Connection cookies or legacy passwords**,
  device metadata and recorded location. Use backup encryption and restricted
  access; verify backup settings and protect cloud copies/keys. Do not share raw
  storage, debug dumps or account diagnostics.
- Recorder, maps, dashboards, automations, external databases/exports, voice
  assistants and remote access may expose child-location history. Restrict access
  and configure Recorder retention/excludes for your household.
- Removing entities or excluding the tracker does not erase old history, backups,
  registry snapshots or third-party copies. Purge sensitive history through HA's
  tools if desired, and remove old backups/copies separately.
- Review automations that relied on removed address entities or assumed absent
  SOS meant safe/off, stale GPS meant home/away, or unknown accuracy meant zero.

## Offline tests

Nothing is installed into household HA. Use a project virtual environment:

```sh
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements-test.txt
.venv/bin/python -m pytest -q
```

Tests run real HA 2026.2.3 fixtures with synthetic vendor responses, including
`aioresponses` transport tests. Network sockets are blocked (Unix sockets are
allowed for asyncio). These checks are not live API or watch validation.

## License

MIT. Original attribution and [LICENSE](LICENSE) are preserved.
