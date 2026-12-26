"""Synthetic Family Connection flows and states in real, socket-blocked HA."""

import asyncio
from contextlib import suppress
from datetime import timedelta
from unittest.mock import patch

import pytest
from aioresponses import CallbackResult, aioresponses
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_RECONFIGURE, SOURCE_USER
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.cosmo.family_api import ACTIVATION, PARENT

ID = "123456789012345"
EMAIL = "synthetic@example.test"


@pytest.fixture
def family_entry(hass):
    entry = MockConfigEntry(
        domain="cosmo",
        version=2,
        title="Synthetic",
        unique_id=f"family_connection:{ID}",
        data={
            "backend": "family_connection",
            "email": EMAIL,
            "device_id": ID,
            "name": "Synthetic",
            "session": [],
        },
    )
    entry.add_to_hass(hass)
    return entry


def mock_refresh(mock):
    mock.get(
        ACTIVATION + "/otp/refresh",
        payload={"expiresIn": 600, "email": EMAIL, "isFireflyUser": True},
    )


def mock_devices(mock, ids=(ID,)):
    mock.get(
        ACTIVATION + "/web-portal/devices",
        payload=[{"imei": i, "username": "Synthetic"} for i in ids],
    )


def mock_metadata(mock, *, repeat=False, **updates):
    mock.get(
        PARENT + "/client-metadata/client/" + ID,
        payload={
            "battery_level": 72,
            "battery_charging": True,
            "latitude": 40,
            "longitude": -70,
            "location_updated_at": dt_util.utcnow().isoformat(),
            "location": "Synthetic private location",
            **updates,
        },
        repeat=repeat,
    )


async def start_family(hass):
    result = await hass.config_entries.flow.async_init(
        "cosmo", context={"source": SOURCE_USER}
    )
    assert result["data_schema"]({})["backend"] == "family_connection"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"backend": "family_connection"}
    )
    assert result["step_id"] == "family_email"
    return result


async def test_email_otp_masked_no_retention_and_choice(hass):
    with (
        aioresponses() as mock,
        patch("custom_components.cosmo.async_setup_entry", return_value=True),
    ):
        result = await start_family(hass)
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        assert result["step_id"] == "family_otp"
        schema = result["data_schema"]
        code_selector = next(v for k, v in schema.schema.items() if k.schema == "otp")
        assert code_selector.config["type"] == "password"
        # Redisplaying never sends another code.
        flow = hass.config_entries.flow._progress[result["flow_id"]]
        await flow.async_step_family_otp()
        assert sum(len(v) for v in mock.requests.values()) == 1
        mock.post(ACTIVATION + "/otp/verify", payload={})
        mock_devices(mock, (ID, "987654321098765"))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )
        assert result["step_id"] == "device"
        assert not any("otp" in key for key in vars(flow))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"device_id": ID}
        )
        await hass.async_block_till_done()
        assert result["type"] == "create_entry"
        assert result["data"]["backend"] == "family_connection"
        assert set(result["data"]) == {
            "backend",
            "email",
            "device_id",
            "name",
            "session",
        }
        assert result["result"].unique_id == f"family_connection:{ID}"
        assert flow._family_client is None


async def test_explicit_resend_wait_and_invalid_format(hass):
    with aioresponses() as mock:
        result = await start_family(hass)
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"resend": True}
        )
        assert result["errors"] == {"base": "rate_limited"}
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": " 123456"}
        )
        assert result["errors"] == {"base": "invalid_otp_format"}
        assert sum(len(v) for v in mock.requests.values()) == 1
        client = hass.config_entries.flow._progress[result["flow_id"]]._family_client
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()
        assert client._session.closed


@pytest.mark.parametrize(
    "status,payload,error",
    [(401, {}, "invalid_otp"), (400, {}, "invalid_otp"), (429, {}, "rate_limited")],
)
async def test_wrong_expired_or_rate_limited_otp_no_automatic_retry(
    hass, status, payload, error
):
    with aioresponses() as mock:
        result = await start_family(hass)
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        mock.post(
            ACTIVATION + "/otp/verify",
            status=status,
            payload=payload,
            headers={"Retry-After": "120"},
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )
        assert result["errors"] == {"base": error}
        assert sum(len(v) for v in mock.requests.values()) == 2
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()


async def test_captcha_stops_flow(hass):
    with aioresponses() as mock:
        result = await start_family(hass)
        mock.post(
            ACTIVATION + "/otp/send", status=403, payload={"code": "CAPTCHA_REQUIRED"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        assert result["reason"] == "captcha_required"
        assert sum(len(v) for v in mock.requests.values()) == 1
        await hass.async_block_till_done()


async def test_real_setup_supported_entities_freshness_and_unload(
    hass, family_entry, freezer
):
    hass.config_entries.async_update_entry(
        family_entry, options={"location_timeout_minutes": 5}
    )
    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        coordinator = family_entry.runtime_data.coordinator
        session = family_entry.runtime_data.client._session
        entries = er.async_entries_for_config_entry(
            er.async_get(hass), family_entry.entry_id
        )
        assert {e.unique_id.rsplit("_", 1)[-1] for e in entries} == {
            "tracker",
            "battery",
            "fix",
            "charging",
        }
        assert len(entries) == 4
        assert hass.states.get("sensor.synthetic_battery").state == "72.0"
        assert hass.states.get("binary_sensor.synthetic_charging").state == "on"
        tracker = hass.states.get("device_tracker.synthetic")
        assert tracker.attributes["latitude"] == 40
        assert tracker.attributes["gps_accuracy"] == 100
        assert "location" not in coordinator.data
        freezer.tick(timedelta(minutes=5, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert hass.states.get("device_tracker.synthetic").state == STATE_UNAVAILABLE
        assert "latitude" not in hass.states.get("device_tracker.synthetic").attributes
        assert sum(len(v) for v in mock.requests.values()) == 3
        assert await hass.config_entries.async_unload(family_entry.entry_id)
        assert session.closed
        assert coordinator._cancel_expiry is None


async def test_cookie_persistence_does_not_reload_and_restore_refresh(
    hass, family_entry
):
    from http.cookies import SimpleCookie

    from yarl import URL

    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        client = family_entry.runtime_data.client
        cookie = SimpleCookie()
        cookie["synthetic"] = "synthetic"
        cookie["synthetic"]["secure"] = True
        cookie["synthetic"]["httponly"] = True
        client._session.cookie_jar.update_cookies(cookie, URL(ACTIVATION))
        mock_refresh(mock)
        with patch.object(
            hass.config_entries, "async_reload", return_value=True
        ) as reload:
            await client.refresh()
            await hass.async_block_till_done()
            assert len(family_entry.data["session"]) == 1
            reload.assert_not_called()
            # A client retains ownership across its own successive cookie writes.
            cookie["synthetic"] = "rotated-again"
            client._jar.update_cookies(cookie, URL(ACTIVATION))
            mock_refresh(mock)
            await client.refresh()
            assert family_entry.data["session"][0]["value"] == "rotated-again"
            reload.assert_not_called()
        assert await hass.config_entries.async_unload(family_entry.entry_id)
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        assert len(family_entry.runtime_data.client.export_session()) == 1
        assert await hass.config_entries.async_unload(family_entry.entry_id)


@pytest.mark.parametrize("owned", [True, False])
async def test_reauth_watch_ownership_keeps_identity(hass, family_entry, owned):
    with (
        aioresponses() as mock,
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            "cosmo",
            context={"source": SOURCE_REAUTH, "entry_id": family_entry.entry_id},
            data=family_entry.data,
        )
        assert result["step_id"] == "family_email"
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        mock.post(ACTIVATION + "/otp/verify", payload={})
        mock_devices(mock, (ID,) if owned else ("different",))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )
        if owned:
            assert result["reason"] == "reauth_successful"
        else:
            assert result["errors"] == {"base": "watch_not_found"}
            hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()
        assert family_entry.data["device_id"] == ID
        assert family_entry.unique_id == f"family_connection:{ID}"
        assert "password" not in family_entry.data


async def test_reconfigure_family_never_requires_password(hass, family_entry):
    with (
        aioresponses() as mock,
        patch.object(hass.config_entries, "async_reload", return_value=True),
    ):
        result = await hass.config_entries.flow.async_init(
            "cosmo",
            context={"source": SOURCE_RECONFIGURE, "entry_id": family_entry.entry_id},
        )
        assert result["step_id"] == "family_email"
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        mock.post(ACTIVATION + "/otp/verify", payload={})
        mock_devices(mock, ("replacement",))
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"otp": "123456"}
        )
        await hass.async_block_till_done()
        assert result["reason"] == "reconfigure_successful"
        assert family_entry.data["device_id"] == "replacement"
        assert family_entry.data["backend"] == "family_connection"
        assert "password" not in family_entry.data


@pytest.mark.parametrize(
    "updates",
    [
        {"latitude": 91},
        {"longitude": float("nan")},
        {"latitude": None},
        {"location_updated_at": None, "updated_at": "2026-01-01T00:00:00Z"},
        {"location_updated_at": "invalid"},
        {"location_updated_at": "2000-01-01T00:00:00Z"},
        {"location_updated_at": "2100-01-01T00:00:00Z"},
    ],
)
async def test_family_invalid_gps_never_uses_other_metadata_times(
    hass, family_entry, updates
):
    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock, **updates)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        tracker = hass.states.get("device_tracker.synthetic")
        assert tracker.state == STATE_UNAVAILABLE
        assert "latitude" not in tracker.attributes
        assert "longitude" not in tracker.attributes
        assert family_entry.runtime_data.coordinator._cancel_expiry is None
        assert await hass.config_entries.async_unload(family_entry.entry_id)


async def test_family_option_reload_replaces_timer_preserves_entity_ids(
    hass, family_entry
):
    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        before = {
            e.entity_id: e.unique_id
            for e in er.async_entries_for_config_entry(
                er.async_get(hass), family_entry.entry_id
            )
        }
        old = family_entry.runtime_data.coordinator
        client = family_entry.runtime_data.client
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        result = await hass.config_entries.options.async_init(family_entry.entry_id)
        assert result["data_schema"]({})["location_timeout_minutes"] == 60
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"location_timeout_minutes": 45}
        )
        await hass.async_block_till_done()
        assert client._session.closed
        assert old._cancel_expiry is None
        assert family_entry.runtime_data.coordinator is not old
        assert family_entry.runtime_data.coordinator.location_timeout == timedelta(
            minutes=45
        )
        assert {
            e.entity_id: e.unique_id
            for e in er.async_entries_for_config_entry(
                er.async_get(hass), family_entry.entry_id
            )
        } == before
        assert await hass.config_entries.async_unload(family_entry.entry_id)


async def test_two_family_entries_have_isolated_timers_and_sessions(
    hass, family_entry, freezer
):
    second_id = "987654321098765"
    second = MockConfigEntry(
        domain="cosmo",
        version=2,
        title="Second",
        unique_id="family_connection:" + second_id,
        data={**family_entry.data, "device_id": second_id, "name": "Second"},
    )
    hass.config_entries.async_update_entry(
        family_entry, options={"location_timeout_minutes": 5}
    )
    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        second.add_to_hass(hass)
        hass.config_entries.async_update_entry(
            second, options={"location_timeout_minutes": 60}
        )
        mock_refresh(mock)
        mock_devices(mock, (second_id,))
        mock.get(
            PARENT + "/client-metadata/client/" + second_id,
            payload={
                "battery_level": 65,
                "latitude": 40,
                "longitude": -70,
                "location_updated_at": dt_util.utcnow().isoformat(),
            },
        )
        assert await hass.config_entries.async_setup(second.entry_id)
        await hass.async_block_till_done()
        assert (
            family_entry.runtime_data.client._session.cookie_jar
            is not second.runtime_data.client._session.cookie_jar
        )
        freezer.tick(timedelta(minutes=5, seconds=1))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        assert hass.states.get("device_tracker.synthetic").state == STATE_UNAVAILABLE
        assert hass.states.get("device_tracker.second").state != STATE_UNAVAILABLE
        assert await hass.config_entries.async_unload(family_entry.entry_id)
        assert second.runtime_data.coordinator._cancel_expiry is not None
        assert await hass.config_entries.async_unload(second.entry_id)


async def test_flow_private_jar_and_shutdown_cleanup(hass):
    from homeassistant.helpers.aiohttp_client import async_get_clientsession

    with aioresponses() as mock:
        result = await start_family(hass)
        mock.post(ACTIVATION + "/otp/send", payload={})
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        client = hass.config_entries.flow._progress[result["flow_id"]]._family_client
        assert (
            client._session.cookie_jar is not async_get_clientsession(hass).cookie_jar
        )
        await hass.async_stop()
        assert client._session.closed
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()


@pytest.mark.parametrize("limited_at", ["refresh", "devices", "metadata"])
async def test_setup_retry_deadline_survives_client_replacement(
    hass, family_entry, freezer, limited_at
):
    with aioresponses() as mock:
        urls = {
            "refresh": ACTIVATION + "/otp/refresh",
            "devices": ACTIVATION + "/web-portal/devices",
            "metadata": PARENT + "/client-metadata/client/" + ID,
        }
        if limited_at != "refresh":
            mock_refresh(mock)
        if limited_at == "metadata":
            mock_devices(mock)
        mock.get(urls[limited_at], status=429, headers={"Retry-After": "3600"})
        assert not await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.config_entries.async_unload(family_entry.entry_id)
        before = sum(map(len, mock.requests.values()))
        # Even a changed authentication session must not reset provider backoff.
        hass.config_entries.async_update_entry(
            family_entry, data={**family_entry.data, "session": []}
        )
        assert not await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.config_entries.async_unload(family_entry.entry_id)
        assert sum(map(len, mock.requests.values())) == before
        freezer.tick(timedelta(seconds=3601))
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        assert sum(map(len, mock.requests.values())) == before + 3
        await family_entry.runtime_data.coordinator.async_shutdown()


@pytest.mark.parametrize("source", [SOURCE_REAUTH, SOURCE_RECONFIGURE])
async def test_auth_flow_respects_existing_entry_retry_deadline(
    hass, family_entry, source
):
    with aioresponses() as mock:
        mock.get(
            ACTIVATION + "/otp/refresh", status=429, headers={"Retry-After": "3600"}
        )
        assert not await hass.config_entries.async_setup(family_entry.entry_id)
        result = await hass.config_entries.flow.async_init(
            "cosmo",
            context={"source": source, "entry_id": family_entry.entry_id},
            data=family_entry.data if source == SOURCE_REAUTH else None,
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL}
        )
        assert result["errors"] == {"base": "rate_limited"}
        assert sum(map(len, mock.requests.values())) == 1
        hass.config_entries.flow.async_abort(result["flow_id"])
        await hass.async_block_till_done()
        await hass.config_entries.async_remove(family_entry.entry_id)
        assert family_entry.entry_id not in hass.data["cosmo"]


@pytest.mark.parametrize(
    "unload,late_response", [(True, False), (True, True), (True, 503), (False, False)]
)
async def test_delayed_read_cannot_overwrite_replacement_auth(
    hass, family_entry, unload, late_response
):
    from http.cookies import SimpleCookie

    from yarl import URL

    with aioresponses() as mock:
        mock_refresh(mock)
        mock_devices(mock)
        mock_metadata(mock)
        assert await hass.config_entries.async_setup(family_entry.entry_id)
        await hass.async_block_till_done()
        client = family_entry.runtime_data.client
        coordinator = family_entry.runtime_data.coordinator
        before = coordinator.data
        cookie = SimpleCookie()
        cookie["synthetic"] = "obsolete"
        client._jar.update_cookies(cookie, URL(ACTIVATION))
        replacement = [{**client.export_session()[0], "value": "replacement"}]
        started, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def delayed(url, **kwargs):
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                if not late_response:
                    raise
                # Emulate transport completion racing cancellation.
                await release.wait()
            return CallbackResult(
                status=503 if late_response == 503 else 200,
                payload={"battery_level": 1},
            )

        mock.get(PARENT + "/client-metadata/client/" + ID, callback=delayed)
        task = asyncio.create_task(coordinator.async_refresh())
        await started.wait()
        unloading = None
        try:
            if unload:
                unloading = asyncio.create_task(
                    hass.config_entries.async_unload(family_entry.entry_id)
                )
                await cancelled.wait()
                if not late_response:
                    assert await unloading
            hass.config_entries.async_update_entry(
                family_entry, data={**family_entry.data, "session": replacement}
            )
            release.set()
            if unloading is not None:
                assert await unloading
            with suppress(asyncio.CancelledError):
                await task
            assert family_entry.data["session"] == replacement
            assert coordinator.data == before
            if unload:
                assert client._session.closed
                assert coordinator._cancel_expiry is None
            # A stale explicit persist callback is also permanently powerless.
            with suppress(asyncio.CancelledError):
                client._persist()
            assert family_entry.data["session"] == replacement
        finally:
            release.set()
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if not unload:
                await hass.config_entries.async_unload(family_entry.entry_id)


async def test_invalid_restored_session_closes_and_starts_reauth(hass, family_entry):
    hass.config_entries.async_update_entry(
        family_entry, data={**family_entry.data, "session": "invalid"}
    )
    assert not await hass.config_entries.async_setup(family_entry.entry_id)
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler("cosmo")
    assert len(flows) == 1
    assert flows[0]["step_id"] == "family_email"
    hass.config_entries.flow.async_abort(flows[0]["flow_id"])
    await hass.async_block_till_done()
