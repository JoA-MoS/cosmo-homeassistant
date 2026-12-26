"""Family Connection cached reads with a private, bounded cookie session.

Only OTP, device-list and cached metadata endpoints are used. Error text is
constant: aiohttp errors can contain credential-bearing URLs or headers.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.cookies import CookieError, SimpleCookie
from typing import Any
from urllib.parse import quote

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from yarl import URL

from .api import REQUEST_TIMEOUT, CosmoApiError, CosmoAuthError
from .validation import finite_number, parse_bool

ACTIVATION = "https://activation.api.cosmotogether.com"
PARENT = "https://parent.api.cosmotogether.com"
HOSTS = frozenset((URL(ACTIVATION).host, URL(PARENT).host))
# Allow the fixed common-parent domain without broadening any outbound host.
COOKIE_DOMAINS = HOSTS | {"cosmotogether.com"}
_DEVICE_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z", re.ASCII)
_OTP = re.compile(r"[0-9]{6}\Z", re.ASCII)


class FamilyCaptchaError(CosmoApiError):
    """An interactive portal security check is required; never bypass it."""


class FamilyRateLimitError(CosmoApiError):
    """Requests blocked until the provider's retry deadline."""


class FamilyPermissionError(CosmoApiError):
    """Forbidden is not assumed to mean an expired session."""


class FamilyOtpError(CosmoAuthError):
    """Rejected or expired OTP; no automatic retry."""


@dataclass
class FamilyRetryState:
    """Non-secret backoff shared by replacement clients for one HA entry."""

    retry_at: float = 0.0
    owner: object | None = None


class FamilyConnectionClient:
    """Own a session and cookie jar, never HA's shared integration cookie jar."""

    def __init__(
        self,
        hass: HomeAssistant | None = None,
        *,
        on_session: Callable[[list[dict[str, Any]]], bool | None] | None = None,
        retry_state: FamilyRetryState | None = None,
    ) -> None:
        self._ha_session = hass is not None
        self._jar = aiohttp.CookieJar()
        kwargs = {"cookie_jar": self._jar, "timeout": REQUEST_TIMEOUT}
        self._session = (
            async_create_clientsession(hass, **kwargs)
            if hass is not None
            else aiohttp.ClientSession(**kwargs)
        )
        self._on_session = on_session
        self._auth_lock = asyncio.Lock()
        self._generation = 0
        self._auth_invalid = False
        self._retry_state = retry_state or FamilyRetryState()
        self._closed = False
        self._requests: set[asyncio.Task] = set()
        self._send_at = 0.0
        self._captcha = False

    async def close(self) -> None:
        # Revoke writes before the first await; detach alone leaves reads alive.
        self._closed = True
        self._on_session = None
        tasks = self._requests - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._ha_session:
            # HA owns the shared connector, but this session/jar are private.
            self._session.detach()
        else:
            await self._session.close()

    def export_session(self) -> list[dict[str, Any]]:
        """Serialize session secrets only for trusted domains; never OTP/password."""
        jar = self._jar
        result = []
        for cookie in jar:
            domain, path, name = cookie["domain"], cookie["path"], cookie.key
            if domain not in COOKIE_DOMAINS:
                continue
            result.append(
                {
                    "name": name,
                    "value": cookie.value,
                    "domain": domain,
                    "path": path,
                    "expires": jar._expirations.get((domain, path.rstrip("/"), name)),
                    "host_only": (domain, name) in jar._host_only_cookies,
                    "secure": bool(cookie["secure"]),
                    "http_only": bool(cookie["httponly"]),
                }
            )
        return result

    def restore_session(self, state: Any) -> None:
        """Validate all storage first; never broaden domain/host/path scope."""
        invalid = False
        parsed = []
        if not isinstance(state, list) or len(state) > 100:
            raise CosmoAuthError("Invalid Family Connection session")
        try:
            for row in state:
                if not isinstance(row, dict) or set(row) != {
                    "name",
                    "value",
                    "domain",
                    "path",
                    "expires",
                    "host_only",
                    "secure",
                    "http_only",
                }:
                    raise ValueError
                if any(
                    type(row[k]) is not bool
                    for k in ("host_only", "secure", "http_only")
                ):
                    raise ValueError
                if row["domain"] not in COOKIE_DOMAINS or (
                    row["host_only"] and row["domain"] not in HOSTS
                ):
                    raise ValueError
                if not all(
                    isinstance(row[k], str) for k in ("name", "value", "domain", "path")
                ):
                    raise ValueError
                if (
                    not row["name"]
                    or len(row["value"]) > 16384
                    or not row["path"].startswith("/")
                    or any(
                        ord(c) < 32 or ord(c) == 127
                        for k in ("name", "value", "path")
                        for c in row[k]
                    )
                ):
                    raise ValueError
                expiry = row["expires"]
                if expiry is not None and (
                    type(expiry) not in (int, float) or not math.isfinite(expiry)
                ):
                    raise ValueError
                cookie = SimpleCookie()
                cookie[row["name"]] = row["value"]
                morsel = cookie[row["name"]]
                morsel["path"] = row["path"]
                morsel["secure"] = row["secure"]
                morsel["httponly"] = row["http_only"]
                if not row["host_only"]:
                    morsel["domain"] = row["domain"]
                if expiry is None or expiry > time.time():
                    parsed.append((cookie, row))
        except (ValueError, TypeError, KeyError, CookieError, OverflowError):
            invalid = True
        if invalid:
            raise CosmoAuthError("Invalid Family Connection session") from None
        jar = self._jar
        jar.clear()
        for cookie, row in parsed:
            origin = row["domain"] if row["domain"] in HOSTS else URL(ACTIVATION).host
            jar.update_cookies(
                cookie, URL.build(scheme="https", host=origin, path=row["path"])
            )
            if row["expires"] is not None:
                jar._expire_cookie(
                    row["expires"], row["domain"], row["path"].rstrip("/"), row["name"]
                )

    def _ensure_open(self) -> None:
        if self._closed:
            raise asyncio.CancelledError

    def _persist(self) -> None:
        self._ensure_open()
        if self._on_session is not None:
            if self._on_session(self.export_session()) is False:
                # An external auth revision permanently revokes this instance.
                self._closed = True
                self._on_session = None
                raise asyncio.CancelledError

    async def send_otp(self, email: str) -> None:
        if self._captcha:
            raise FamilyCaptchaError("Interactive portal verification required")
        if time.time() < self._send_at:
            raise FamilyRateLimitError("Wait before sending another code")
        await self._send("POST", ACTIVATION + "/otp/send", json={"email": email})
        self._send_at = time.time() + 60

    async def verify_otp(self, email: str, otp: str) -> None:
        if not isinstance(otp, str) or _OTP.fullmatch(otp) is None:
            raise ValueError("OTP must be exactly six ASCII digits")
        try:
            await self._send(
                "POST",
                ACTIVATION + "/otp/verify",
                json={"otp": otp, "email": email},
                otp=True,
            )
        finally:
            otp = None  # never retain the code on this client
        self._auth_invalid = False
        self._generation += 1
        self._persist()

    async def refresh(self) -> None:
        async with self._auth_lock:
            await self._refresh()

    async def _refresh(self) -> None:
        if self._auth_invalid:
            raise CosmoAuthError("Family Connection session expired")
        try:
            body = await self._send("GET", ACTIVATION + "/otp/refresh")
        except CosmoAuthError:
            self._auth_invalid = True
            raise
        if (
            not isinstance(body, dict)
            or not isinstance(body.get("email"), str)
            or type(body.get("isFireflyUser")) is not bool
            or finite_number(body.get("expiresIn")) is None
        ):
            self._auth_invalid = True
            raise CosmoAuthError("Invalid Family Connection refresh response")
        self._generation += 1
        self._persist()

    async def _read(self, url: str) -> Any:
        if self._auth_invalid:
            raise CosmoAuthError("Family Connection session expired")
        generation = self._generation
        try:
            body = await self._send("GET", url)
            self._persist()
            return body
        except CosmoAuthError:
            async with self._auth_lock:
                if self._generation == generation:
                    await self._refresh()
            try:
                body = await self._send("GET", url)  # one replay, no recursion
            except CosmoAuthError:
                self._auth_invalid = True
                raise
            self._persist()
            return body

    async def get_devices(self) -> list[dict[str, Any]]:
        body = await self._read(ACTIVATION + "/web-portal/devices")
        if not isinstance(body, list):
            raise CosmoApiError("Invalid Family Connection device list")
        devices = []
        for row in body:
            if (
                not isinstance(row, dict)
                or not isinstance(row.get("imei"), str)
                or not _DEVICE_ID.fullmatch(row["imei"])
            ):
                raise CosmoApiError("Invalid Family Connection device list")
            devices.append(
                {
                    "id": row["imei"],
                    "firstName": row.get("username")
                    if isinstance(row.get("username"), str)
                    else None,
                }
            )
        return devices

    async def get_device(self, device_id: str | int) -> dict[str, Any]:
        if not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id):
            raise ValueError("Invalid Family Connection device ID")
        body = await self._read(
            PARENT + "/client-metadata/client/" + quote(device_id, safe="")
        )
        if not isinstance(body, dict):
            raise CosmoApiError("Invalid Family Connection metadata")
        battery = finite_number(body.get("battery_level"))
        return {
            "batteryLevel": battery
            if battery is not None and 0 <= battery <= 100
            else None,
            "charging": parse_bool(body.get("battery_charging")),
            "gpsDate": body.get("location_updated_at"),
            "latitude": body.get("latitude"),
            "longitude": body.get("longitude"),
        }

    async def _send(
        self, method: str, url: str, *, json: Any = None, otp: bool = False
    ) -> Any:
        self._ensure_open()
        task = asyncio.current_task()
        assert task is not None
        self._requests.add(task)
        try:
            result = await self._send_request(method, url, json=json, otp=otp)
            self._ensure_open()
            return result
        except Exception:
            # A late failing response must not publish an update failure either.
            self._ensure_open()
            raise
        finally:
            self._requests.discard(task)

    async def _send_request(
        self, method: str, url: str, *, json: Any = None, otp: bool = False
    ) -> Any:
        # URLs are constructed internally; no caller-controlled hosts or redirects.
        target = URL(url)
        if target.scheme != "https" or target.host not in HOSTS or target.port != 443:
            raise CosmoApiError("Untrusted Family Connection endpoint")
        if self._captcha:
            raise FamilyCaptchaError("Interactive portal verification required")
        if time.time() < self._retry_state.retry_at:
            raise FamilyRateLimitError("Family Connection retry delay active")
        failed = False
        try:
            async with self._session.request(
                method, url, json=json, allow_redirects=False, timeout=REQUEST_TIMEOUT
            ) as response:
                if response.status == 429:
                    delay = 60.0
                    retry = response.headers.get("Retry-After", "")
                    try:
                        delay = max(0, float(retry))
                        if not math.isfinite(delay):
                            delay = 60
                    except ValueError:
                        try:
                            delay = max(
                                0,
                                (
                                    parsedate_to_datetime(retry).astimezone(UTC)
                                    - datetime.now(UTC)
                                ).total_seconds(),
                            )
                        except (ValueError, TypeError, OverflowError):
                            pass
                    self._retry_state.retry_at = time.time() + max(1, delay)
                    raise FamilyRateLimitError("Family Connection rate limited")
                if response.status == 403:
                    try:
                        body = await response.json()
                    except (ValueError, aiohttp.ClientError):
                        body = None
                    if (
                        isinstance(body, dict)
                        and body.get("code") == "CAPTCHA_REQUIRED"
                    ):
                        self._captcha = True
                        raise FamilyCaptchaError(
                            "Interactive portal verification required"
                        )
                    raise FamilyPermissionError("Family Connection permission denied")
                if response.status == 401:
                    raise (
                        FamilyOtpError("Wrong or expired code")
                        if otp
                        else CosmoAuthError("Family Connection session expired")
                    )
                if response.status >= 300:
                    if otp and response.status in (400, 422):
                        raise FamilyOtpError("Wrong or expired code")
                    raise CosmoApiError("Family Connection request rejected")
                body = (
                    {}
                    if response.status == 204 or response.content_length == 0
                    else await response.json()
                )
                return body
        except (aiohttp.ClientError, TimeoutError, ValueError):
            failed = True
        # Raise outside the handler so no sensitive exception context is attached.
        if failed:
            raise CosmoApiError("Family Connection request failed") from None
