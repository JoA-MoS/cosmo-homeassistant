"""Constants for the Cosmo (JrTrack kids watch) integration.

The watch's real backend is the FiLIP platform (api.myfilip.com); COSMO is a
white-label of it (whiteLabelId 18). All data + the live-locate ("active
tracking" / turbo mode) go through this API.
"""

from __future__ import annotations

from datetime import timedelta

DOMAIN = "cosmo"

API_BASE = "https://api.myfilip.com/v2"
WHITE_LABEL_ID = 18
APP_BUILD = "3.4.0.710"

# Endpoints
EP_TOKEN = f"{API_BASE}/token"
EP_TOKEN_REFRESH = f"{API_BASE}/token/refresh"
EP_MAP = f"{API_BASE}/map"


def ep_settings(device_id: int | str) -> str:
    return f"{API_BASE}/settings/{device_id}"


# Poll the server cache (last-known). Does NOT wake the watch.
DEFAULT_SCAN_INTERVAL = timedelta(minutes=10)
# Refresh the access token this long before it expires.
TOKEN_REFRESH_MARGIN = timedelta(minutes=2)

# Active-tracking ("turbo"): wake the watch and have it report frequently.
# Only triggered on-demand (button/service) — never on a schedule.
ACTIVE_TRACKING_DURATION = 300   # seconds the watch stays in turbo
ACTIVE_TRACKING_FREQUENCY = 10   # seconds between fixes while in turbo

CONF_BACKEND = "backend"
BACKEND_FAMILY = "family_connection"
BACKEND_LEGACY = "legacy"
CONF_SESSION = "session"
CONF_EMAIL = "email"
CONF_PASSWORD = "password"
CONF_DEVICE_ID = "device_id"
CONF_LOCATION_TIMEOUT_MINUTES = "location_timeout_minutes"
DEFAULT_LOCATION_TIMEOUT_MINUTES = 60
DEFAULT_LOCATION_TIMEOUT = timedelta(minutes=DEFAULT_LOCATION_TIMEOUT_MINUTES)

SERVICE_REQUEST_LOCATION = "request_location"

MANUFACTURER = "COSMO Together"
