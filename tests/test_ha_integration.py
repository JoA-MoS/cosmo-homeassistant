"""HA config-entry/entity-registry and scheduled-update regression tests."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.cosmo import _migrate_unique_ids
from custom_components.cosmo.api import CosmoApiError, CosmoAuthError

from .test_privacy_location import fix


async def setup(hass, entry, client, **changes):
    client.get_device.return_value = fix(
        emergencyMode=None, shutdown="nonsense", **changes
    )
    with patch("custom_components.cosmo.CosmoClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry.runtime_data.coordinator


async def test_real_setup_and_stationary_scheduled_expiry(hass, entry, client, freezer):
    hass.config_entries.async_update_entry(
        entry, options={"location_timeout_minutes": 30}
    )
    await setup(hass, entry, client)
    tracker = hass.states.get("device_tracker.watch")
    assert tracker is not None
    assert tracker.state != STATE_UNAVAILABLE
    assert tracker.attributes["latitude"] == 40.0
    assert hass.states.get("binary_sensor.watch_sos_emergency").state == STATE_UNKNOWN
    assert hass.states.get("binary_sensor.watch_powered_off").state == STATE_UNKNOWN
    # First scheduled read receives the same unchanged server fix, now stale.
    freezer.tick(timedelta(minutes=31))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert client.get_device.await_count >= 2
    tracker = hass.states.get("device_tracker.watch")
    assert tracker.state == STATE_UNAVAILABLE
    assert "latitude" not in tracker.attributes
    assert "longitude" not in tracker.attributes
    client.set_active_tracking.assert_not_awaited()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("legacy", [False, True])
def test_registry_migration_keeps_identity_but_removes_imei_address(
    hass, entry, legacy
):
    registry = er.async_get(hass)
    prefix = "42" if legacy else entry.entry_id
    tracker = registry.async_get_or_create(
        "device_tracker",
        "cosmo",
        f"{prefix}_tracker",
        config_entry=entry,
        suggested_object_id="existing_watch",
    )
    address = registry.async_get_or_create(
        "sensor", "cosmo", f"{prefix}_location", config_entry=entry
    )
    devices = dr.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("cosmo", prefix)},
        serial_number="private-imei",
    )
    _migrate_unique_ids(hass, entry)
    _migrate_unique_ids(hass, entry)  # idempotent
    assert (
        registry.async_get(tracker.entity_id).unique_id == f"{entry.entry_id}_tracker"
    )
    assert registry.async_get(address.entity_id) is None
    assert devices.async_get(device.id).serial_number is None
    assert devices.async_get(device.id).identifiers == {("cosmo", entry.entry_id)}


async def test_actual_reauth_flow_preserves_all_registry_ids(hass, entry, client):
    await setup(hass, entry, client)
    registry = er.async_get(hass)
    before = {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    result = await hass.config_entries.flow.async_init(
        "cosmo",
        context={
            "source": SOURCE_REAUTH,
            "entry_id": entry.entry_id,
        },
        data=entry.data,
    )
    assert result["step_id"] == "reauth_confirm"
    client.get_devices.return_value = [{"id": 42}]
    with (
        patch("custom_components.cosmo.config_flow.CosmoClient", return_value=client),
        patch("custom_components.cosmo.CosmoClient", return_value=client),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": "new@example.test",
                "password": "new-test-password",
            },
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["email"] == "new@example.test"
    assert entry.data["password"] == "new-test-password"
    assert entry.data["device_id"] == "42"
    assert entry.unique_id == "42"
    after = {
        e.entity_id: e.unique_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    assert before == after
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_cloud_failure_marks_tracker_unavailable(hass, entry, client):
    coordinator = await setup(hass, entry, client)
    client.get_device.side_effect = CosmoApiError("offline")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("device_tracker.watch").state == STATE_UNAVAILABLE
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_auth_failure_starts_ha_reauth(hass, entry, client):
    coordinator = await setup(hass, entry, client)
    client.get_device.side_effect = CosmoAuthError("expired")
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler("cosmo")
    assert len(flows) == 1
    assert flows[0]["context"]["source"] == SOURCE_REAUTH
    assert flows[0]["step_id"] == "reauth_confirm"
    assert await hass.config_entries.async_unload(entry.entry_id)
