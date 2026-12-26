from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.util import dt as dt_util

from custom_components.cosmo.binary_sensor import BINARY_SENSORS
from custom_components.cosmo.device_tracker import CosmoTracker
from custom_components.cosmo.sensor import SENSORS


@pytest.fixture(autouse=True)
def thirty_minute_timeout(hass, entry):
    """Keep the original hardening boundary under an explicit option."""
    hass.config_entries.async_update_entry(
        entry, options={"location_timeout_minutes": 30}
    )


def fix(**changes):
    return {
        "latitude": 40.0,
        "longitude": -74.0,
        "radius": 15,
        "gpsDate": dt_util.utcnow().isoformat(),
        **changes,
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"gpsDate": None},
        {"gpsDate": "not-a-date"},
        {"gpsDate": 123},
        {"gpsDate": (dt_util.utcnow() - timedelta(minutes=31)).isoformat()},
        {"gpsDate": (dt_util.utcnow() + timedelta(minutes=6)).isoformat()},
        {"latitude": float("nan")},
        {"longitude": float("inf")},
        {"latitude": 91},
        {"longitude": -181},
        {"latitude": True},
        {"latitude": "oops"},
        {"longitude": None},
    ],
)
def test_invalid_location_is_unavailable(coordinator, changes):
    coordinator.data = fix(**changes)
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert tracker.latitude is None
    assert tracker.longitude is None
    assert tracker.available is False


def test_valid_fix_and_stationary_expiry(coordinator, freezer):
    coordinator.data = fix()
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert tracker.available
    assert tracker.latitude == 40.0
    assert tracker.longitude == -74.0
    freezer.tick(timedelta(minutes=31))
    assert not tracker.available
    assert tracker.latitude is None
    assert tracker.longitude is None


@pytest.mark.parametrize(
    "radius", [None, "bad", 0, -1, float("nan"), float("inf"), True]
)
def test_unknown_accuracy_is_conservative(coordinator, radius):
    coordinator.data = fix(radius=radius)
    assert CosmoTracker(coordinator, "Watch", None).location_accuracy == 100


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, None),
        ("unknown", None),
        ("yes", None),
        ([], None),
        ({}, None),
        (2, None),
        (True, True),
        (False, False),
        (0, False),
        (1, True),
        ("0", False),
        ("1", True),
        ("false", False),
        ("true", True),
    ],
)
def test_binary_unknown_is_not_false(value, expected):
    for description in BINARY_SENSORS:
        assert (
            description.value_fn({"emergencyMode": value, "shutdown": value})
            is expected
        )


def test_no_address_or_sensitive_metadata(coordinator):
    coordinator.data = fix(gsmNumber="private-phone", imei="private-imei")
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert "phone_number" not in tracker.extra_state_attributes
    assert not tracker.device_info.get("serial_number")
    assert "location" not in {d.key for d in SENSORS}
    root = Path(__file__).parents[1] / "custom_components/cosmo"
    assert not (root / "geocode.py").exists()
    assert "nominatim" not in "".join(p.read_text().lower() for p in root.glob("*.py"))


async def test_coordinator_expires_stationary_fix_and_drops_pii(
    coordinator, client, freezer
):
    client.get_device.return_value = fix(gsmNumber="private-phone", imei="private-imei")
    # Prevent the original implementation from contacting a geocoder in the red test run.
    with patch.object(coordinator, "_attach_address", AsyncMock(), create=True):
        first = await coordinator._async_update_data()
        assert first["latitude"] == 40.0
        freezer.tick(timedelta(minutes=31))
        second = await coordinator._async_update_data()
    assert second["latitude"] is None
    assert second["longitude"] is None
    assert "gsmNumber" not in second
    assert "imei" not in second
    assert coordinator.update_interval == timedelta(minutes=10)


@pytest.mark.parametrize(
    "age,valid", [(30, True), (30.01, False), (-5, True), (-5.01, False)]
)
def test_fix_age_boundaries(coordinator, freezer, age, valid):
    coordinator.data = fix(
        gpsDate=(dt_util.utcnow() - timedelta(minutes=age)).isoformat()
    )
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert tracker.available is valid


@pytest.mark.parametrize(
    "timestamp",
    ["2026-01-02T12:00:00Z", "2026-01-02T07:00:00-05:00", "2026-01-02T12:00:00"],
)
def test_utc_and_naive_timestamp_handling(coordinator, freezer, timestamp):
    freezer.move_to("2026-01-02T12:10:00Z")
    coordinator.data = fix(gpsDate=timestamp)
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert tracker.available
    description = next(d for d in SENSORS if d.key == "last_fix")
    assert (
        description.value_fn(coordinator.data).isoformat()
        == "2026-01-02T12:00:00+00:00"
    )


@pytest.mark.parametrize("radius,expected", [(1, 1), (1.2, 2), ("20.1", 21)])
def test_accuracy_rounds_up(coordinator, radius, expected):
    coordinator.data = fix(radius=radius)
    assert CosmoTracker(coordinator, "Watch", None).location_accuracy == expected
