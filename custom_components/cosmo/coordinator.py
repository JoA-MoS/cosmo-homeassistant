"""Poll only the vendor server cache and own per-entry locate work."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CosmoApiError, CosmoAuthError, CosmoClient
from .const import (
    ACTIVE_TRACKING_DURATION,
    ACTIVE_TRACKING_FREQUENCY,
    CONF_LOCATION_TIMEOUT_MINUTES,
    DEFAULT_LOCATION_TIMEOUT_MINUTES,
    DOMAIN,
)
from .family_api import FamilyConnectionClient
from .validation import normalize_device, parse_timestamp

_POLL_DELAYS = (8, 8, 12, 15, 20, 25, 30)


class CosmoCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Poll /v2/map (server cache) — never wake the watch on a schedule."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: CosmoClient | FamilyConnectionClient,
        device_id: int | str,
        scan_interval: timedelta,
    ) -> None:
        super().__init__(
            hass,
            logging.getLogger(__name__),
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=scan_interval,
            config_entry=entry,
        )
        self.client = client
        self.entry = entry
        self.entry_id = entry.entry_id
        self.device_id = device_id
        self.location_timeout = timedelta(
            minutes=entry.options.get(
                CONF_LOCATION_TIMEOUT_MINUTES, DEFAULT_LOCATION_TIMEOUT_MINUTES
            )
        )
        self._locate_lock = asyncio.Lock()
        self._locate_task: asyncio.Task[None] | None = None
        self._unloading = False
        self._cancel_expiry: Callable[[], None] | None = None
        self._expiry_generation = 0

    async def _async_update_data(self) -> dict[str, Any]:
        if self._unloading:
            raise asyncio.CancelledError
        try:
            device = await self.client.get_device(self.device_id)
        except CosmoAuthError as err:
            raise ConfigEntryAuthFailed("Cosmo authentication failed") from err
        except CosmoApiError as err:
            raise UpdateFailed("Cosmo cloud update failed") from err
        if device is None:
            raise UpdateFailed("Configured watch not found on account")
        if self._unloading:
            raise asyncio.CancelledError
        data = normalize_device(device, self.location_timeout)
        self._schedule_expiry(data)
        return data

    @callback
    def _clear_expiry(self) -> None:
        self._expiry_generation += 1
        if self._cancel_expiry is not None:
            self._cancel_expiry()
            self._cancel_expiry = None

    @callback
    def _schedule_expiry(self, data: dict[str, Any]) -> None:
        """Publish coordinate removal at the fix deadline, without a cloud read."""
        self._clear_expiry()
        timestamp = parse_timestamp(data.get("gpsDate"))
        if self._unloading or timestamp is None or data.get("latitude") is None:
            return
        generation = self._expiry_generation

        @callback
        def expire(_now: datetime) -> None:
            # A newer poll or unload can supersede an already queued callback.
            if self._unloading or generation != self._expiry_generation:
                return
            self._cancel_expiry = None
            self.data = {**self.data, "latitude": None, "longitude": None}
            # Do not use async_set_updated_data: it marks failed cloud updates
            # successful and resets the independent ten-minute poll schedule.
            self.async_update_listeners()

        self._cancel_expiry = async_track_point_in_utc_time(
            self.hass, expire, timestamp + self.location_timeout
        )

    async def async_shutdown(self) -> None:
        """Dispose local timers/tasks on entry unload, failed setup, or HA stop."""
        self._unloading = True
        self._clear_expiry()
        if isinstance(self.client, FamilyConnectionClient):
            # Invalidate callbacks and cancel/await reads before unloading listeners.
            await self.client.close()
        await self.async_cancel_locate()
        await super().async_shutdown()

    async def async_request_location(self) -> None:
        """Start a single turbo/poll window per entry, including overlapping presses."""
        if isinstance(self.client, FamilyConnectionClient):
            raise HomeAssistantError(
                "Active locate is unsupported for Family Connection"
            )
        async with self._locate_lock:
            if self._unloading:
                raise HomeAssistantError("Cosmo integration is unloading")
            if self._locate_task is not None and not self._locate_task.done():
                return
            try:
                await self.client.set_active_tracking(
                    self.device_id,
                    enable=True,
                    duration=ACTIVE_TRACKING_DURATION,
                    frequency=ACTIVE_TRACKING_FREQUENCY,
                )
            except CosmoAuthError as err:
                self.entry.async_start_reauth(self.hass)
                raise HomeAssistantError(
                    "Cosmo authentication failed; reauthenticate the integration"
                ) from err
            except CosmoApiError as err:
                raise HomeAssistantError(
                    "Cosmo location request failed; check cloud connectivity"
                ) from err
            self._locate_task = self.hass.async_create_background_task(
                self._poll_for_fix(), "cosmo_locate_poll"
            )

    async def _poll_for_fix(self) -> None:
        for delay in _POLL_DELAYS:
            await asyncio.sleep(delay)
            await self.async_request_refresh()
        # The device remains in turbo for five minutes, beyond the early polls.
        # Keep the window reserved so another press cannot restart overlapping turbo.
        await asyncio.sleep(max(0, ACTIVE_TRACKING_DURATION - sum(_POLL_DELAYS)))

    async def async_cancel_locate(self) -> None:
        """Stop local expiry/polls and prevent racing work from restarting them."""
        async with self._locate_lock:
            self._unloading = True
            self._clear_expiry()
            if self._locate_task is not None:
                self._locate_task.cancel()
                with suppress(asyncio.CancelledError):
                    await self._locate_task
                self._locate_task = None
