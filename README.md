# Cosmo Kids Watch — hardened Home Assistant fork

Unofficial integration for the [COSMO JrTrack](https://cosmotogether.com/) kids
smartwatch. COSMO uses the FiLIP backend (`api.myfilip.com`); this is a
**cloud-dependent, private-API integration**, not a local tracker.

> Not affiliated with or endorsed by COSMO Together / FiLIP. The service can be
> delayed, unavailable, or change without notice. Do not use this integration as
> a safety system, emergency monitor, or proof that a child is safe or at home.
> A successful location request means the cloud accepted a command, not that the
> watch supplied a new fix. Use the official app and independent contact methods
> when location or safety matters.

## Fork status and installation

Privacy/reliability hardening is on branch **`homer/privacy-reliability-hardening`**
of **[JoA-MoS/cosmo-homeassistant](https://github.com/JoA-MoS/cosmo-homeassistant)**,
version **0.5.1**, pending merge. This is a fork of
[kunalkhosla/cosmo-homeassistant](https://github.com/kunalkhosla/cosmo-homeassistant).
Local regression tests are not live watch/cloud validation.

### HACS custom repository

1. HACS → ⋮ → **Custom repositories** → add
   `https://github.com/JoA-MoS/cosmo-homeassistant`, category **Integration**.
2. Install **Cosmo Kids Watch** only after verifying that the selected revision
   includes the hardening branch / version 0.5.1. HACS may offer the default
   branch or published releases, **not this unmerged branch**. Adding the custom
   repository alone does not guarantee these fixes are installed.
3. Until a suitable branch/release is available in HACS, manually download the
   [hardening branch](https://github.com/JoA-MoS/cosmo-homeassistant/tree/homer/privacy-reliability-hardening)
   and copy its `custom_components/cosmo` directory to your HA configuration's
   `custom_components/cosmo`. Remove the old `geocode.py` if upgrading in place;
   it is no longer part of the integration. Do not overwrite other integrations.
4. Restart Home Assistant. **Settings → Devices & Services → Add Integration →
   Cosmo Kids Watch**. Enter your parent-account email/password and pick a watch.

No household installation, credentials, production access, or live vendor
requests were used to develop or test this branch.

## Watch model and compatibility

The target watch model for this fork is the **COSMO JrTrack Pro**.
**Live JrTrack Pro compatibility has not yet been verified**: the regression
suite uses mocked cloud responses, not a physical watch or a live account.
The integration uses the COSMO/FiLIP cloud API and preserves the hardware model
reported by that API; it does not require installing software on the watch.
Do not assume other JrTrack models or Wear OS compatibility from this target.

## Entities

One device per selected watch:

| Entity | Type | Notes |
|---|---|---|
| Watch location | `device_tracker` | Validated, fresh GPS only; timestamp and emergency flag attributes. No phone-number attribute. |
| Request location | `button` | On-demand active tracking (turbo); requests fixes about every 10 seconds for 5 minutes. Consumes watch battery. |
| Battery | `sensor` | Watch battery percentage. |
| Charger battery | `sensor` | Charger/base percentage (diagnostic). |
| Last location fix | `sensor` | Parsed UTC GPS timestamp, diagnostic; an old timestamp is not a current location. |
| Firmware | `sensor` | Firmware version (diagnostic, disabled by default). |
| SOS / emergency | `binary_sensor` | Unknown when absent or invalid, not implicitly safe/off. |
| Powered off | `binary_sensor` | Unknown when absent or invalid. |

**Removed:** reverse-geocoded address/location sensor and full-address attribute.
There is no external reverse geocoding and no public Nominatim communication.
No replacement geocoder is enabled. HA's local zones can still name home/away
areas without sending coordinates to a third-party geocoder. The integration
no longer sets an IMEI as the device serial number; upgrade setup clears the old
serial-number field and removes the retired address sensor's registry entry.
Other entity IDs and device identity are preserved.

## Freshness and uncertainty

- Polls `/v2/map`, the vendor's last-known server cache, **every 10 minutes**.
  These scheduled reads do not request turbo or intentionally wake the watch.
- A fix older than **60 minutes by default** (configurable per watch),
  missing/unparseable GPS time, or a timestamp
  more than **5 minutes in the future** makes the tracker **unavailable**, with
  no coordinates. Timestamps are normalized to UTC; timezone-less vendor ISO
  timestamps are interpreted as UTC, never the HA host's local timezone.
- Both coordinates must be finite numbers with latitude in `[-90, 90]` and
  longitude in `[-180, 180]`. A partial or invalid fix is not exposed.
- A local timer removes coordinates and publishes the tracker as unavailable at
  the fix's **configured expiry**, without waiting for the next cloud poll or
  making an extra vendor request. New polls replace the timer using the actual
  fix timestamp, so an unchanged fix cannot extend its lifetime. Unload cancels
  the timer as well as pending locate polls; network outages mark updates failed.
- A valid positive accuracy radius is rounded **up** to whole metres. Missing,
  zero, negative, nonfinite or invalid radius uses **100 m**, a fallback estimate
  rather than a measured guarantee. Actual error may be much larger. We never
  claim zero-metre precision because accuracy was missing.
- SOS/shutdown accept booleans, numeric 0/1 and strings `true`, `false`, `0`, `1`
  (case-insensitive). Other values remain unknown. These are cloud reports,
  not a reliable emergency notification channel.

### Per-watch location timeout

Open **Settings → Devices & Services → Cosmo → the watch's Configure / Options**
and set **Location timeout (minutes)** (`location_timeout_minutes`): a whole number
from **5 to 240**, default **60**. Saving reloads only that watch's entry and
replaces its local expiry timer; credentials, selected watch and entity IDs stay
unchanged. Existing entries without this option also use 60 minutes after upgrade.
Each watch has its own timeout; there is no shared mutable freshness setting.

The default allows for watches configured to report every **30 minutes**. This
is separate from HA's **10-minute cloud-cache poll** and does not change the
watch's update frequency or wake it. There is **no nighttime exception**: for a
watch schedule such as **7 AM–7 PM**, the last fix still expires after the
configured timeout overnight. Increase the timeout only if you accept displaying
older locations; it is not evidence that the watch or child is still there.

Only **Request location** wakes the watch via active tracking. Overlapping
presses share one per-entry five-minute window: no repeated turbo commands or
parallel poll loops. Early cache re-polls cover about two minutes, then normal
polling continues. Unload cancels pending polls; the already accepted watch-side
turbo command may continue until its five-minute duration expires. API failures
raise a Home Assistant action error rather than silently reporting success.
There is no separate `cosmo.request_location` service; use the button action.

## Authentication and identity

Access/refresh tokens are kept in memory. Each HTTP request has a **30-second
total timeout**. An HTTP 401/403 or vendor status 2 allows one serialized token
recovery (one refresh, with one password login fallback), followed by exactly
one replay of the failed request. Authentication endpoints never recursively
retry themselves. Persistent authentication failure triggers Home Assistant's
reauthentication flow. Transport/API errors do not include response bodies or
remote exception text, which may contain personal data or tokens.

Reauthentication verifies that the **currently selected watch** belongs to the
supplied account, updates only credentials, and reloads the same entry. It does
not pick another watch or change device/entity IDs. For a replacement watch,
use **Settings → Devices & Services → Cosmo → entry ⋮ → Reconfigure**, authenticate,
and pick the replacement. Add the integration again for additional watches.

## Privacy, credentials, and retention

This integration still sends credentials to the **FiLIP/COSMO cloud** and reads
sensitive watch location from it. Removing geocoding eliminates an additional
location recipient; it does not make the vendor service local or private.

- Email/password are stored in Home Assistant's config-entry storage
  (`.storage/core.config_entries`) so login can recover after restart. Treat
  access to the HA configuration directory as access to these credentials.
  They are not encrypted by this integration. Do not share storage files or
  diagnostics containing account data; protect the host and use unique account
  credentials.
- HA backups may include credentials, device metadata, recorder history, and
  location. Use backup encryption and restricted access appropriate to your
  backup destination; verify your backup configuration rather than assuming
  encryption. Protect cloud backups and their keys too.
- HA Recorder can retain coordinates/timestamps and past phone/address data
  from previous versions. Maps, dashboards, automations, external databases,
  exports, voice assistants, and HA remote access may expose this information.
  Restrict who can access HA and avoid sharing child-location entities.
- This fork does **not** automatically delete recorder history, old backups,
  registry storage snapshots or external copies. Set Recorder retention/excludes
  to your household's needs, purge existing sensitive history using HA's Recorder
  tools if desired, and remove outdated backups/copies separately. Excluding the
  tracker from Recorder prevents new history; it does not erase older records.
- Review any automations that used the removed address sensor or assumed
  missing SOS meant off, stale GPS meant home/away, or missing accuracy meant 0.

## Offline regression tests

Test dependencies are isolated in a project virtual environment; nothing is
installed into a household Home Assistant instance:

```sh
uv venv --python 3.13 .venv
uv pip install --python .venv/bin/python -r requirements-test.txt
.venv/bin/python -m pytest -q
```

Tests use `pytest-homeassistant-custom-component` with real HA config-entry,
entity-registry, reauthentication and scheduled-update fixtures; all vendor
calls are mocked. Network sockets are disabled (Unix sockets are allowed for
asyncio). These tests do not validate actual watch behavior or private-API
compatibility against the vendor.

## License

MIT. Original attribution and license are preserved in [LICENSE](LICENSE).
