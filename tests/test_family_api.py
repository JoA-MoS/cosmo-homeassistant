"""Synthetic Family Connection responses only; never contact vendor services."""

import asyncio
import time
from unittest.mock import Mock

import pytest
from aioresponses import aioresponses

from custom_components.cosmo.api import CosmoApiError, CosmoAuthError
from custom_components.cosmo.family_api import (
    ACTIVATION,
    PARENT,
    FamilyCaptchaError,
    FamilyConnectionClient,
    FamilyRateLimitError,
)


async def test_concurrent_failed_refresh_is_bounded():
    client = FamilyConnectionClient()
    try:
        with aioresponses() as mock:
            mock.get(ACTIVATION + "/web-portal/devices", status=401, repeat=True)
            mock.get(ACTIVATION + "/otp/refresh", status=401, repeat=True)
            results = await asyncio.gather(
                *(client.get_devices() for _ in range(5)), return_exceptions=True
            )
            assert all(isinstance(result, CosmoAuthError) for result in results)
            refresh_requests = [
                v
                for (method, url), v in mock.requests.items()
                if str(url).endswith("/otp/refresh")
            ]
            assert sum(map(len, refresh_requests)) == 1
    finally:
        await client.close()


async def test_concurrent_success_refresh_once():
    from unittest.mock import AsyncMock, patch

    arrived = 0
    barrier = asyncio.Event()
    client = FamilyConnectionClient()

    async def send(method, url, **kwargs):
        nonlocal arrived
        if url.endswith("/otp/refresh"):
            return {
                "expiresIn": 600,
                "email": "synthetic@example.test",
                "isFireflyUser": True,
            }
        if client._generation == 0:
            arrived += 1
            if arrived == 5:
                barrier.set()
            await barrier.wait()
            raise CosmoAuthError("Synthetic expired session")
        return []

    try:
        with patch.object(client, "_send", AsyncMock(side_effect=send)) as mock:
            assert (
                await asyncio.gather(*(client.get_devices() for _ in range(5)))
                == [[]] * 5
            )
            assert (
                sum(c.args[1].endswith("/otp/refresh") for c in mock.await_args_list)
                == 1
            )
    finally:
        await client.close()


async def test_cookie_scope_preserved_across_restart():
    from yarl import URL

    client = FamilyConnectionClient()
    try:
        base = {
            "name": "synthetic",
            "value": "synthetic",
            "path": "/cache",
            "secure": True,
            "http_only": True,
            "expires": None,
        }
        client.restore_session(
            [{**base, "domain": "activation.api.cosmotogether.com", "host_only": True}]
        )
        jar = client._session.cookie_jar
        assert len(jar.filter_cookies(URL(ACTIVATION + "/cache/item"))) == 1
        assert not jar.filter_cookies(URL(PARENT + "/cache/item"))
        assert not jar.filter_cookies(URL(ACTIVATION + "/other"))
        assert not jar.filter_cookies(
            URL("http://activation.api.cosmotogether.com/cache/item")
        )
        state = client.export_session()
        client.restore_session(state)
        assert not jar.filter_cookies(
            URL("https://sub.activation.api.cosmotogether.com/cache/item")
        )
        client.restore_session(
            [{**base, "domain": "cosmotogether.com", "host_only": False}]
        )
        assert len(jar.filter_cookies(URL(PARENT + "/cache/item"))) == 1
        assert len(jar.filter_cookies(URL(ACTIVATION + "/cache/item"))) == 1
        assert not jar.filter_cookies(
            URL("https://cosmotogether.com.evil.test/cache/item")
        )
    finally:
        await client.close()


@pytest.mark.parametrize(
    "change",
    [
        {"expires": float("inf")},
        {"expires": True},
        {"path": "relative"},
        {"host_only": "true"},
        {"name": "bad\r\nname"},
        {"value": "bad\r\nvalue"},
        {"domain": []},
        {"secure": 1},
        {"domain": "cosmotogether.com", "host_only": True},
    ],
)
async def test_invalid_cookie_state_is_auth_error(change):
    client = FamilyConnectionClient()
    try:
        row = {
            "name": "synthetic",
            "value": "synthetic",
            "domain": "activation.api.cosmotogether.com",
            "path": "/",
            "host_only": True,
            "secure": True,
            "http_only": True,
            "expires": None,
        }
        with pytest.raises(CosmoAuthError):
            client.restore_session([{**row, **change}])
    finally:
        await client.close()


async def test_http_errors_are_sanitized_and_redirects_disabled():
    import traceback

    import aiohttp

    client = FamilyConnectionClient()
    try:
        with aioresponses() as mock:
            mock.get(
                ACTIVATION + "/web-portal/devices",
                exception=aiohttp.ClientConnectionError("SYNTHETIC_PRIVATE_MARKER"),
            )
            with pytest.raises(CosmoApiError) as caught:
                await client.get_devices()
            assert "SYNTHETIC_PRIVATE_MARKER" not in "".join(
                traceback.format_exception(caught.value)
            )
            assert caught.value.__context__ is None
            call = next(iter(mock.requests.values()))[0]
            assert call.kwargs["allow_redirects"] is False
            assert call.kwargs["timeout"].total == 30
        with aioresponses() as mock:
            mock.get(
                ACTIVATION + "/web-portal/devices",
                status=302,
                headers={"Location": "https://evil.test"},
            )
            with pytest.raises(CosmoApiError):
                await client.get_devices()
            assert sum(len(v) for v in mock.requests.values()) == 1
        with aioresponses() as mock:
            mock.get(
                ACTIVATION + "/web-portal/devices",
                status=403,
                payload={"message": "Synthetic forbidden"},
            )
            with pytest.raises(CosmoApiError):
                await client.get_devices()
            assert sum(len(v) for v in mock.requests.values()) == 1
    finally:
        await client.close()


async def test_private_session_and_restore():
    first = FamilyConnectionClient()
    second = FamilyConnectionClient()
    try:
        assert first._session.cookie_jar is not second._session.cookie_jar
        first.restore_session(
            [
                {
                    "name": "synthetic",
                    "value": "synthetic",
                    "domain": "activation.api.cosmotogether.com",
                    "path": "/",
                    "host_only": True,
                    "secure": True,
                    "http_only": True,
                    "expires": time.time() + 600,
                }
            ]
        )
        restored = first.export_session()
        assert len(restored) == 1
        assert restored[0]["host_only"] is True
        second.restore_session(restored)
        assert second.export_session() == restored
    finally:
        await first.close()
        await second.close()


@pytest.mark.parametrize(
    "domain",
    [
        "evil.test",
        "api.cosmotogether.com",
        ".evil.test",
        "activation.api.cosmotogether.com.evil.test",
    ],
)
async def test_restore_rejects_domains(domain):
    client = FamilyConnectionClient()
    try:
        with pytest.raises(CosmoAuthError):
            client.restore_session(
                [
                    {
                        "name": "synthetic",
                        "value": "synthetic",
                        "domain": domain,
                        "path": "/",
                        "host_only": False,
                        "secure": True,
                        "http_only": True,
                        "expires": None,
                    }
                ]
            )
    finally:
        await client.close()


async def test_expired_cookie_skipped():
    client = FamilyConnectionClient()
    try:
        client.restore_session(
            [
                {
                    "name": "synthetic",
                    "value": "synthetic",
                    "domain": "activation.api.cosmotogether.com",
                    "path": "/",
                    "host_only": True,
                    "secure": True,
                    "http_only": True,
                    "expires": time.time() - 1,
                }
            ]
        )
        assert client.export_session() == []
    finally:
        await client.close()


async def test_cached_read_one_refresh_persisted():
    persist = Mock()
    client = FamilyConnectionClient(on_session=persist)
    try:
        with aioresponses() as mock:
            mock.get(ACTIVATION + "/web-portal/devices", status=401)
            mock.get(
                ACTIVATION + "/otp/refresh",
                payload={
                    "expiresIn": 600,
                    "email": "synthetic@example.test",
                    "isFireflyUser": True,
                },
            )
            mock.get(
                ACTIVATION + "/web-portal/devices",
                payload=[{"imei": "123456789012345", "username": "Synthetic Watch"}],
            )
            assert (await client.get_devices())[0]["id"] == "123456789012345"
            assert persist.call_count == 2
    finally:
        await client.close()


async def test_no_recursive_refresh():
    client = FamilyConnectionClient()
    try:
        with aioresponses() as mock:
            mock.get(ACTIVATION + "/web-portal/devices", status=401)
            mock.get(
                ACTIVATION + "/otp/refresh",
                payload={
                    "expiresIn": 600,
                    "email": "synthetic@example.test",
                    "isFireflyUser": True,
                },
            )
            mock.get(ACTIVATION + "/web-portal/devices", status=401)
            with pytest.raises(CosmoAuthError):
                await client.get_devices()
            assert sum(len(v) for v in mock.requests.values()) == 3
    finally:
        await client.close()


async def test_otp_validation_captcha_and_rate_limit():
    client = FamilyConnectionClient()
    try:
        for code in [" 123456", "123456 ", "１２３４５６", "12345", "1234567"]:
            with pytest.raises(ValueError):
                await client.verify_otp("synthetic@example.test", code)
        with aioresponses() as mock:
            mock.post(
                ACTIVATION + "/otp/send", status=429, headers={"Retry-After": "60"}
            )
            with pytest.raises(FamilyRateLimitError):
                await client.send_otp("synthetic@example.test")
            with pytest.raises(FamilyRateLimitError):
                await client.send_otp("synthetic@example.test")
            assert sum(len(v) for v in mock.requests.values()) == 1
    finally:
        await client.close()
    client = FamilyConnectionClient()
    try:
        with aioresponses() as mock:
            mock.post(
                ACTIVATION + "/otp/send",
                status=403,
                payload={"code": "CAPTCHA_REQUIRED"},
            )
            with pytest.raises(FamilyCaptchaError):
                await client.send_otp("synthetic@example.test")
    finally:
        await client.close()


async def test_metadata_allowlist_and_path_guard():
    client = FamilyConnectionClient()
    try:
        for value in ["../secret", "123?foo", "123/abc", "", "https://evil.test"]:
            with pytest.raises(ValueError):
                await client.get_device(value)
        with aioresponses() as mock:
            mock.get(
                PARENT + "/client-metadata/client/123456789012345",
                payload={
                    "battery_level": 75,
                    "battery_charging": True,
                    "latitude": 1,
                    "longitude": 2,
                    "location_updated_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2027-01-01T00:00:00Z",
                    "location": "Synthetic private address",
                },
            )
            data = await client.get_device("123456789012345")
            assert data["batteryLevel"] == 75
            assert data["charging"] is True
            assert data["gpsDate"] == "2026-01-01T00:00:00Z"
            assert "location" not in data
            assert "updated_at" not in data
    finally:
        await client.close()
