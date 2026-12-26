"""Per-watch freshness options exercised through real HA flows and states."""

import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import voluptuous as vol
import voluptuous_serialize
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cosmo.device_tracker import CosmoTracker

from .test_expiry import advance, assert_unavailable_without_coordinates
from .test_ha_integration import setup
from .test_privacy_location import fix


@pytest.mark.parametrize(
    "minutes,options", [(60, {}), (45, {"location_timeout_minutes": 45})]
)
async def test_configured_deadline_publishes_without_cloud_poll(
    hass, entry, client, freezer, minutes, options
):
    hass.config_entries.async_update_entry(entry, options=options)
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=minutes - 1)).isoformat(),
    )
    assert coordinator.location_timeout == timedelta(minutes=minutes)
    assert coordinator.update_interval == timedelta(minutes=10)
    assert hass.states.get("device_tracker.watch").attributes["latitude"] == 40.0
    await advance(hass, freezer, timedelta(seconds=61))
    assert_unavailable_without_coordinates(hass)
    assert coordinator.data["latitude"] is None
    assert coordinator.data["longitude"] is None
    assert client.get_device.await_count == 1
    client.set_active_tracking.assert_not_awaited()
    await advance(hass, freezer, timedelta(minutes=9))
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("current", [None, 45])
async def test_options_form_default_and_save(hass, entry, current):
    if current is not None:
        hass.config_entries.async_update_entry(
            entry, options={"location_timeout_minutes": current}
        )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    assert result["data_schema"]({}) == {"location_timeout_minutes": current or 60}
    # The actual HA form serializer must support the numeric field and bounds.
    fields = voluptuous_serialize.convert(result["data_schema"])
    assert fields == [
        {
            "name": "location_timeout_minutes",
            "required": True,
            "default": current or 60,
            "type": "integer",
            "valueMin": 5,
            "valueMax": 240,
        }
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"location_timeout_minutes": 45}
    )
    assert result["type"] == "create_entry"
    assert entry.options == {"location_timeout_minutes": 45}


@pytest.mark.parametrize("value", [4, 241, 45.5, "45", True, None])
async def test_invalid_options_rejected(hass, entry, value):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with pytest.raises(vol.Invalid):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"location_timeout_minutes": value}
        )
    assert entry.options == {}


@pytest.mark.parametrize("value", [5, 240])
async def test_options_accept_inclusive_limits(hass, entry, value):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"location_timeout_minutes": value}
    )
    assert result["type"] == "create_entry"
    assert entry.options == {"location_timeout_minutes": value}


async def test_options_reload_replaces_timer_and_keeps_identity(
    hass, entry, client, freezer
):
    old = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=44)).isoformat(),
    )
    registry = er.async_get(hass)
    before = {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    original_data = dict(entry.data)
    original_unique_id = entry.unique_id
    result = await hass.config_entries.options.async_init(entry.entry_id)
    with patch("custom_components.cosmo.CosmoClient", return_value=client):
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"location_timeout_minutes": 45}
        )
        await hass.async_block_till_done()
    new = entry.runtime_data.coordinator
    assert new is not old
    assert old._cancel_expiry is None
    assert old._unloading
    assert new.location_timeout == timedelta(minutes=45)
    assert dict(entry.data) == original_data
    assert entry.unique_id == original_unique_id
    assert before == {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    await advance(hass, freezer, timedelta(seconds=61))
    assert_unavailable_without_coordinates(hass)
    client.set_active_tracking.assert_not_awaited()
    assert await hass.config_entries.async_unload(entry.entry_id)
    with patch.object(hass.config_entries, "async_reload", return_value=True) as reload:
        hass.config_entries.async_update_entry(
            entry, options={"location_timeout_minutes": 60}
        )
        await hass.async_block_till_done()
    reload.assert_not_awaited()


async def test_two_watches_keep_independent_deadlines(hass, entry, client, freezer):
    hass.config_entries.async_update_entry(
        entry, options={"location_timeout_minutes": 45}
    )
    first = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=44)).isoformat(),
    )
    second_entry = MockConfigEntry(
        domain="cosmo",
        version=2,
        unique_id="43",
        title="Other watch",
        data={**entry.data, "device_id": "43", "name": "Other watch"},
    )
    second_entry.add_to_hass(hass)
    second_client = AsyncMock()
    second = await setup(
        hass,
        second_entry,
        second_client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=44)).isoformat(),
    )
    await advance(hass, freezer, timedelta(seconds=61))
    assert_unavailable_without_coordinates(hass)
    assert hass.states.get("device_tracker.other_watch").attributes["latitude"] == 40.0
    assert first.location_timeout == timedelta(minutes=45)
    assert second.location_timeout == timedelta(minutes=60)
    assert client.get_device.await_count == second_client.get_device.await_count == 1
    first_tracker = CosmoTracker(first, "Watch", None)
    second_tracker = CosmoTracker(second, "Other watch", None)
    # Property validation must use the same per-entry deadline as normalization/timers.
    first.data = second.data = fix(
        gpsDate=(dt_util.utcnow() - timedelta(minutes=46)).isoformat()
    )
    assert not first_tracker.available
    assert first_tracker.latitude is None
    assert second_tracker.available
    assert second_tracker.latitude == 40.0
    await advance(hass, freezer, timedelta(minutes=15))
    assert hass.states.get("device_tracker.other_watch").state == STATE_UNAVAILABLE
    for watch_client in (client, second_client):
        watch_client.set_active_tracking.assert_not_awaited()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_unload(second_entry.entry_id)


@pytest.mark.parametrize("hour", [6, 12, 20])
async def test_default_has_no_nighttime_exception(hass, entry, client, freezer, hour):
    freezer.move_to(f"2026-01-02T{hour:02d}:00:00Z")
    await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=61)).isoformat(),
    )
    assert_unavailable_without_coordinates(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    "minutes,age,valid",
    [
        (60, 60, True),
        (60, 60.01, False),
        (60, -5, True),
        (60, -5.01, False),
        (45, 45, True),
        (45, 45.01, False),
        (45, -5, True),
        (45, -5.01, False),
    ],
)
async def test_configured_validation_boundaries(
    hass, entry, client, freezer, minutes, age, valid
):
    if minutes != 60:
        hass.config_entries.async_update_entry(
            entry, options={"location_timeout_minutes": minutes}
        )
    coordinator = await setup(hass, entry, client)
    coordinator.data = fix(
        gpsDate=(dt_util.utcnow() - timedelta(minutes=age)).isoformat()
    )
    tracker = CosmoTracker(coordinator, "Watch", None)
    assert tracker.available is valid
    assert (tracker.latitude is not None) is valid
    assert (tracker.longitude is not None) is valid
    client.get_device.return_value = coordinator.data
    normalized = await coordinator._async_update_data()
    assert (normalized["latitude"] is not None) is valid
    assert (normalized["longitude"] is not None) is valid
    assert await hass.config_entries.async_unload(entry.entry_id)


def test_options_translations_match():
    integration = Path(__file__).parents[1] / "custom_components/cosmo"
    strings = json.loads((integration / "strings.json").read_text())
    english = json.loads((integration / "translations/en.json").read_text())
    assert strings["options"] == english["options"]
    form = strings["options"]["step"]["init"]
    assert form["data"]["location_timeout_minutes"] == "Location timeout (minutes)"
    assert "default 60" in form["description"]
