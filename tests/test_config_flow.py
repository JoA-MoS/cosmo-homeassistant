"""Existing setup/reconfigure paths must survive the hardening changes."""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER

from custom_components.cosmo.api import CosmoApiError, CosmoAuthError
from custom_components.cosmo.config_flow import CosmoConfigFlow


@pytest.mark.parametrize(
    "error,key",
    [
        (CosmoApiError("offline"), "cannot_connect"),
        (CosmoAuthError("invalid"), "invalid_auth"),
    ],
)
async def test_authentication_errors_show_safe_form(hass, error, key):
    client = AsyncMock()
    client.login.side_effect = error
    with patch("custom_components.cosmo.config_flow.CosmoClient", return_value=client):
        result = await hass.config_entries.flow.async_init(
            "cosmo",
            context={"source": SOURCE_USER},
            data={"backend": "legacy"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": "parent@example.test", "password": "test"}
        )
    assert result["step_id"] == "legacy"
    assert result["errors"] == {"base": key}


async def test_new_entry_selects_watch(hass):
    client = AsyncMock()
    client.get_devices.return_value = [
        {"id": 99, "firstName": "New watch", "hardwareName": "JrTrack"}
    ]
    with (
        patch("custom_components.cosmo.config_flow.CosmoClient", return_value=client),
        patch("custom_components.cosmo.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            "cosmo",
            context={"source": SOURCE_USER},
            data={"backend": "legacy"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": " Parent@Example.Test ", "password": "test"}
        )
        await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert result["data"]["device_id"] == "99"
    assert result["data"]["email"] == "parent@example.test"


@pytest.mark.parametrize("explicit_backend", [False, True], ids=["implicit", "explicit"])
async def test_reconfigure_replaces_watch_but_not_entry(hass, entry, explicit_backend):
    original_entry_id = entry.entry_id
    options = {"location_timeout_minutes": 30}
    data = dict(entry.data)
    if explicit_backend:
        data["backend"] = "legacy"
    hass.config_entries.async_update_entry(entry, data=data, options=options)
    client = AsyncMock()
    client.get_devices.return_value = [
        {"id": 99, "firstName": "Replacement", "hardwareName": "JrTrack"}
    ]
    result = await hass.config_entries.flow.async_init(
        "cosmo",
        context={
            "source": SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    assert result["step_id"] == "reconfigure_auth"
    with (
        patch("custom_components.cosmo.config_flow.CosmoClient", return_value=client),
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"],
            {
                "email": " Replacement@Example.Test ",
                "password": "replacement-test-only",
            },
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert hass.config_entries.async_get_entry(original_entry_id) is entry
    assert entry.entry_id == original_entry_id
    assert entry.unique_id == "99"
    assert entry.title == "Replacement"
    assert entry.options == options
    assert entry.data == {
        "backend": "legacy",
        "email": "replacement@example.test",
        "password": "replacement-test-only",
        "device_id": "99",
        "name": "Replacement",
        "model": "JrTrack",
    }
    client.login.assert_awaited_once_with()


@pytest.mark.parametrize(
    "devices,reason", [([], "no_devices"), ([{"id": 42}], "all_devices_configured")]
)
async def test_setup_does_not_duplicate_watches(hass, entry, devices, reason):
    flow = CosmoConfigFlow()
    flow.hass = hass
    with patch.object(flow, "_authenticate", return_value=(devices, {})):
        result = await flow.async_step_legacy(
            {"email": "parent@example.test", "password": "test"}
        )
    assert result["reason"] == reason
