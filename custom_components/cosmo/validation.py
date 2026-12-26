"""Validate cloud data before exposing it as current Home Assistant state."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import DEFAULT_LOCATION_TIMEOUT

MAX_FUTURE_SKEW = timedelta(minutes=5)
DEFAULT_ACCURACY = 100  # metres; fallback estimate, not measured precision


def parse_timestamp(value: Any) -> datetime | None:
    """Parse ISO timestamps as UTC; timezone-less vendor timestamps mean UTC."""
    if not isinstance(value, str):
        return None
    try:
        parsed = dt_util.parse_datetime(value)
        if parsed is None:
            return None
        return (
            parsed.replace(tzinfo=UTC)
            if parsed.tzinfo is None
            else parsed.astimezone(UTC)
        )
    except (ValueError, TypeError, OverflowError):
        return None


def parse_bool(value: Any) -> bool | None:
    """Only explicit booleans, 0/1, and their string forms are meaningful."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        return {"true": True, "false": False, "0": False, "1": True}.get(
            value.strip().lower()
        )
    return None


def finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def location(
    device: dict[str, Any], location_timeout: timedelta = DEFAULT_LOCATION_TIMEOUT
) -> tuple[float, float] | None:
    """A fix is usable only while timestamp and both coordinates are valid."""
    timestamp = parse_timestamp(device.get("gpsDate"))
    if timestamp is None:
        return None
    age = dt_util.utcnow() - timestamp
    if age > location_timeout or age < -MAX_FUTURE_SKEW:
        return None
    lat = finite_number(device.get("latitude"))
    lon = finite_number(device.get("longitude"))
    if lat is None or lon is None or not -90 <= lat <= 90 or not -180 <= lon <= 180:
        return None
    return lat, lon


def accuracy(value: Any) -> int:
    number = finite_number(value)
    return math.ceil(number) if number is not None and number > 0 else DEFAULT_ACCURACY


def normalize_device(
    device: dict[str, Any], location_timeout: timedelta = DEFAULT_LOCATION_TIMEOUT
) -> dict[str, Any]:
    """Keep only needed state, never phone/IMEI/address data from the vendor."""
    result = {
        key: device.get(key)
        for key in (
            "batteryLevel",
            "externalBatteryLevel",
            "firmwareVersion",
        )
    }
    timestamp = parse_timestamp(device.get("gpsDate"))
    result["gpsDate"] = timestamp.isoformat() if timestamp else None
    fix = location(device, location_timeout)
    result["latitude"], result["longitude"] = fix if fix else (None, None)
    result["radius"] = accuracy(device.get("radius"))
    for key in ("emergencyMode", "shutdown"):
        result[key] = parse_bool(device.get(key))
    if "charging" in device:
        result["charging"] = parse_bool(device["charging"])
    return result
