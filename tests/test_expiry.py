"""Local expiry must publish unavailable state before the next cloud poll."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.cosmo.api import CosmoApiError

from .test_ha_integration import setup
from .test_privacy_location import fix


@pytest.fixture(autouse=True)
def thirty_minute_timeout(hass, entry):
    """Keep the original hardening boundary under an explicit option."""
    hass.config_entries.async_update_entry(
        entry, options={"location_timeout_minutes": 30}
    )


async def advance(hass, freezer, delta):
    freezer.tick(delta)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def assert_unavailable_without_coordinates(hass):
    tracker = hass.states.get("device_tracker.watch")
    assert tracker.state == STATE_UNAVAILABLE
    assert "latitude" not in tracker.attributes
    assert "longitude" not in tracker.attributes


async def test_29_minute_fix_expires_before_next_poll(hass, entry, client, freezer):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    assert hass.states.get("device_tracker.watch").attributes["latitude"] == 40.0
    await advance(hass, freezer, timedelta(seconds=61))
    assert_unavailable_without_coordinates(hass)
    assert coordinator.data["latitude"] is None
    assert coordinator.data["longitude"] is None
    assert client.get_device.await_count == 1
    client.set_active_tracking.assert_not_awaited()
    # Local publication did not reset the independent ten-minute cloud poll.
    await advance(hass, freezer, timedelta(minutes=9))
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_same_fix_poll_does_not_extend_deadline(hass, entry, client, freezer):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    await advance(hass, freezer, timedelta(seconds=30))
    await coordinator.async_refresh()
    await advance(hass, freezer, timedelta(seconds=31))
    assert_unavailable_without_coordinates(hass)
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_new_fix_reschedules_expiry_and_old_deadline_cannot_scrub_it(
    hass, entry, client, freezer
):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    await advance(hass, freezer, timedelta(seconds=30))
    client.get_device.return_value = fix(latitude=41.0)
    await coordinator.async_refresh()
    await advance(hass, freezer, timedelta(seconds=31))
    assert hass.states.get("device_tracker.watch").attributes["latitude"] == 41.0
    # Isolate the local deadline from the independent normal polling schedule.
    coordinator._async_unsub_refresh()
    await advance(hass, freezer, timedelta(minutes=30))
    assert_unavailable_without_coordinates(hass)
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_expiry_does_not_mark_failed_cloud_update_successful(
    hass, entry, client, freezer
):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    client.get_device.side_effect = CosmoApiError("offline")
    await coordinator.async_refresh()
    assert coordinator.last_update_success is False
    await advance(hass, freezer, timedelta(seconds=61))
    assert coordinator.data["latitude"] is None
    assert coordinator.last_update_success is False
    assert_unavailable_without_coordinates(hass)
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_unload_cancels_local_expiry(hass, entry, client, freezer):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    assert coordinator._cancel_expiry is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert coordinator._cancel_expiry is None
    with patch.object(coordinator, "async_update_listeners") as notify:
        await advance(hass, freezer, timedelta(seconds=61))
    notify.assert_not_called()
    assert client.get_device.await_count == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"gpsDate": None},
        {"gpsDate": "invalid"},
        {"gpsDate": "2099-01-01T00:00:00Z"},
        {"latitude": float("nan")},
    ],
)
async def test_invalid_fix_cancels_existing_timer_and_never_reappears(
    hass, entry, client, freezer, changes
):
    coordinator = await setup(
        hass,
        entry,
        client,
        gpsDate=(dt_util.utcnow() - timedelta(minutes=29)).isoformat(),
    )
    client.get_device.return_value = fix(**changes)
    await coordinator.async_refresh()
    assert_unavailable_without_coordinates(hass)
    assert coordinator._cancel_expiry is None
    await advance(hass, freezer, timedelta(seconds=61))
    assert_unavailable_without_coordinates(hass)
    assert client.get_device.await_count == 2
    assert await hass.config_entries.async_unload(entry.entry_id)
