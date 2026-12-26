import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.cosmo import CosmoRuntime, async_unload_entry
from custom_components.cosmo.api import CosmoApiError, CosmoAuthError
from custom_components.cosmo.button import CosmoLocateButton
from custom_components.cosmo.config_flow import CosmoConfigFlow


async def test_locate_deduplicates_and_unload_cancels(hass, entry, coordinator, client):
    button = CosmoLocateButton(coordinator, "Watch", None)
    button.hass = hass
    other = CosmoLocateButton(coordinator, "Watch", None)
    other.hass = hass
    await asyncio.gather(
        button.async_press(), other.async_press(), button.async_press()
    )
    assert client.set_active_tracking.await_count == 1
    task = coordinator._locate_task
    assert task and not task.done()
    entry.runtime_data = CosmoRuntime(client, coordinator)
    with patch.object(hass.config_entries, "async_unload_platforms", return_value=True):
        assert await async_unload_entry(hass, entry)
    assert task.done()
    assert task.cancelled()


@pytest.mark.parametrize("error", [CosmoApiError("offline"), CosmoAuthError("expired")])
async def test_locate_failure_is_actionable(coordinator, client, error):
    client.set_active_tracking.side_effect = error
    with pytest.raises(HomeAssistantError):
        await CosmoLocateButton(coordinator, "Watch", None).async_press()


async def test_reauth_preserves_entry_and_watch(hass, entry):
    flow = CosmoConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    result = await flow.async_step_reauth(entry.data)
    assert result["step_id"] == "reauth_confirm"
    with (
        patch.object(flow, "_authenticate", AsyncMock(return_value=([{"id": 42}], {}))),
        patch.object(
            flow, "async_update_reload_and_abort", return_value={"type": "abort"}
        ) as update,
    ):
        await flow.async_step_reauth_confirm(
            {"email": "updated@example.test", "password": "updated"}
        )
    assert update.call_args.args[0] is entry
    changes = update.call_args.kwargs["data_updates"]
    assert changes == {"email": "updated@example.test", "password": "updated"}
    assert entry.data["device_id"] == "42"
    assert entry.unique_id == "42"


async def test_reauth_wrong_account_does_not_change_watch(hass, entry):
    flow = CosmoConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    await flow.async_step_reauth(entry.data)
    with patch.object(
        flow, "_authenticate", AsyncMock(return_value=([{"id": 99}], {}))
    ):
        result = await flow.async_step_reauth_confirm(
            {"email": "other@example.test", "password": "other"}
        )
    assert result["errors"] == {"base": "watch_not_found"}
    assert entry.data["device_id"] == "42"


async def test_locate_poll_window_has_finite_delays(coordinator):
    with (
        patch(
            "custom_components.cosmo.coordinator.asyncio.sleep", new_callable=AsyncMock
        ) as sleep,
        patch.object(
            coordinator, "async_request_refresh", new_callable=AsyncMock
        ) as refresh,
    ):
        await coordinator._poll_for_fix()
    assert refresh.await_count == 7
    delays = [call.args[0] for call in sleep.await_args_list]
    assert delays == [8, 8, 12, 15, 20, 25, 30, 182]
    assert sum(delays) == 300


async def test_unload_racing_with_locate_cancels_work(coordinator, client):
    entered, release = asyncio.Event(), asyncio.Event()

    async def command(*args, **kwargs):
        entered.set()
        await release.wait()

    client.set_active_tracking.side_effect = command
    press = asyncio.create_task(coordinator.async_request_location())
    await entered.wait()
    unload = asyncio.create_task(coordinator.async_cancel_locate())
    release.set()
    await asyncio.gather(press, unload)
    assert coordinator._locate_task is None
    with pytest.raises(HomeAssistantError, match="unloading"):
        await coordinator.async_request_location()


@pytest.mark.parametrize("error", ["invalid_auth", "cannot_connect"])
async def test_reauth_errors_keep_credentials_unchanged(hass, entry, error):
    flow = CosmoConfigFlow()
    flow.hass = hass
    flow.context = {"entry_id": entry.entry_id, "source": "reauth"}
    await flow.async_step_reauth(entry.data)
    original = dict(entry.data)
    with patch.object(
        flow, "_authenticate", AsyncMock(return_value=([], {"base": error}))
    ):
        result = await flow.async_step_reauth_confirm(
            {"email": "other@example.test", "password": "bad"}
        )
    assert result["errors"] == {"base": error}
    assert result["step_id"] == "reauth_confirm"
    assert dict(entry.data) == original
