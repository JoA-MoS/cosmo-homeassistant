"""Bounded, serialized authentication and transport for the FiLIP cloud API."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import aiohttp

from .const import (
    APP_BUILD,
    EP_MAP,
    EP_TOKEN,
    EP_TOKEN_REFRESH,
    TOKEN_REFRESH_MARGIN,
    WHITE_LABEL_ID,
    ep_settings,
)
from .validation import parse_timestamp

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)


class CosmoAuthError(Exception):
    """Invalid credentials / unrecoverable auth failure."""


class CosmoApiError(Exception):
    """Non-auth API failure."""


def _utc_offset_hours() -> int:
    off = datetime.now(UTC).astimezone().utcoffset()
    return int(off.total_seconds() // 3600) if off else 0


class CosmoClient:
    """Hold tokens in memory, with at most one auth recovery per data request."""

    def __init__(
        self, session: aiohttp.ClientSession, email: str, password: str
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._access: str | None = None
        self._refresh: str | None = None
        self._exp: datetime | None = None
        self._auth_lock = asyncio.Lock()
        self._auth_generation = 0

    async def login(self) -> None:
        async with self._auth_lock:
            await self._login()

    async def _login(self) -> None:
        # Auth endpoints use transport directly, never the recovery/retry path.
        data = await self._send(
            "POST",
            EP_TOKEN,
            auth=False,
            json={
                "appBuild": APP_BUILD,
                "email": self._email,
                "password": self._password,
                "whiteLabelId": WHITE_LABEL_ID,
            },
        )
        self._store_tokens(data)

    async def _refresh_token(self) -> None:
        """Called only while holding _auth_lock; at most one refresh + one login."""
        if self._refresh:
            try:
                data = await self._send(
                    "POST",
                    EP_TOKEN_REFRESH,
                    auth=False,
                    json={"refreshToken": self._refresh},
                )
                self._store_tokens(data)
                return
            except (CosmoAuthError, CosmoApiError):
                pass
        await self._login()

    def _store_tokens(self, payload: Any) -> None:
        data = payload.get("data", payload) if isinstance(payload, dict) else None
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("accessToken"), str)
            or not data["accessToken"]
        ):
            raise CosmoAuthError("Cosmo authentication returned no access token")
        exp = parse_timestamp(data.get("expDate"))
        if data.get("expDate") is not None and exp is None:
            raise CosmoAuthError("Cosmo authentication returned an invalid expiry")
        self._access = data["accessToken"]
        refresh = data.get("refreshToken")
        self._refresh = refresh if isinstance(refresh, str) and refresh else None
        self._exp = exp
        self._auth_generation += 1

    async def _ensure_token(self) -> None:
        async with self._auth_lock:
            if self._access is None:
                await self._login()
            elif self._exp and datetime.now(UTC) >= self._exp - TOKEN_REFRESH_MARGIN:
                await self._refresh_token()

    async def get_devices(self) -> list[dict[str, Any]]:
        data = await self._request("GET", EP_MAP)
        body = data.get("data") if isinstance(data, dict) else None
        if not isinstance(body, dict):
            raise CosmoApiError("Cosmo returned invalid watch data")
        devices = body.get("Devices")
        if devices is None:
            return []
        if not isinstance(devices, list) or any(
            not isinstance(d, dict) or "id" not in d for d in devices
        ):
            raise CosmoApiError("Cosmo returned invalid watch data")
        return devices

    async def get_device(self, device_id: int | str) -> dict[str, Any] | None:
        return next(
            (d for d in await self.get_devices() if str(d.get("id")) == str(device_id)),
            None,
        )

    async def set_active_tracking(
        self, device_id: int | str, enable: bool, duration: int, frequency: int
    ) -> None:
        await self._request(
            "PUT",
            ep_settings(device_id),
            json={
                "activeTrackingDuration": duration,
                "activeTrackingEnable": enable,
                "activeTrackingFrequency": frequency,
            },
        )

    async def _request(self, method: str, url: str, *, json: Any = None) -> Any:
        await self._ensure_token()
        generation = self._auth_generation
        try:
            return await self._send(method, url, json=json)
        except CosmoAuthError:
            async with self._auth_lock:
                # A concurrent request may already have renewed the failed token.
                if self._auth_generation == generation:
                    await self._refresh_token()
            # Exactly one replay; errors propagate instead of recursing.
            return await self._send(method, url, json=json)

    async def _send(
        self, method: str, url: str, *, json: Any = None, auth: bool = True
    ) -> Any:
        headers = {
            "x-accept-version": "1.0",
            "x-accept-offset": str(_utc_offset_hours()),
            "Content-Type": "application/json; charset=UTF-8",
        }
        if auth and self._access:
            headers["Authorization"] = f"Bearer {self._access}"
        try:
            async with self._session.request(
                method, url, json=json, headers=headers, timeout=REQUEST_TIMEOUT
            ) as resp:
                if resp.status in (401, 403):
                    raise CosmoAuthError("Cosmo authentication rejected")
                if resp.status >= 400:
                    raise CosmoApiError(f"Cosmo request returned HTTP {resp.status}")
                if resp.status == 204 or resp.content_length == 0:
                    return {}
                body = await resp.json()
                if isinstance(body, dict) and body.get("status") == 2:
                    raise CosmoAuthError("Cosmo authentication expired")
                return body
        except (TimeoutError, aiohttp.ClientError, ValueError):
            # Do not retain response bodies, URLs, headers or exception text in logs.
            raise CosmoApiError(
                "Cosmo cloud request failed or returned invalid JSON"
            ) from None
