"""The Cosmo (JrTrack kids watch) integration."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import CosmoApiError, CosmoAuthError, CosmoClient
from .const import (
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import CosmoCoordinator

PLATFORMS = [
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
]


@dataclass
class CosmoRuntime:
    client: CosmoClient
    coordinator: CosmoCoordinator


CosmoConfigEntry = ConfigEntry[CosmoRuntime]


def _migrate_unique_ids(hass: HomeAssistant, entry: CosmoConfigEntry) -> None:
    """One-time migration: entity unique_ids used to be keyed by the FiLIP
    device_id (f"{device_id}_tracker" etc). That breaks if the watch is ever
    replaced (new device_id) since a reconfigure would then spawn brand new
    entity_ids and orphan history. Re-key existing entities onto entry_id,
    which reconfigure never changes. Idempotent: no-op once migrated.
    """
    old_prefix = f"{entry.data[CONF_DEVICE_ID]}_"
    new_prefix = f"{entry.entry_id}_"
    registry = er.async_get(hass)
    for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
        if entity.unique_id in (old_prefix + "location", new_prefix + "location"):
            # Retire the address sensor without affecting tracker/entity identity.
            registry.async_remove(entity.entity_id)
            continue
        if entity.unique_id.startswith(old_prefix):
            registry.async_update_entity(
                entity.entity_id,
                new_unique_id=new_prefix + entity.unique_id[len(old_prefix) :],
            )

    old_device_ids = {(DOMAIN, str(entry.data[CONF_DEVICE_ID]))}
    device_registry = dr.async_get(hass)
    device = device_registry.async_get_device(identifiers=old_device_ids)
    if device is not None and entry.entry_id in device.config_entries:
        device_registry.async_update_device(
            device.id, new_identifiers={(DOMAIN, entry.entry_id)}
        )
    device = device_registry.async_get_device(identifiers={(DOMAIN, entry.entry_id)})
    if (
        device is not None
        and entry.entry_id in device.config_entries
        and device.serial_number is not None
    ):
        # Omitting serial_number from new DeviceInfo does not clear old registry data.
        device_registry.async_update_device(device.id, serial_number=None)


async def async_setup_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> bool:
    _migrate_unique_ids(hass, entry)
    client = CosmoClient(
        async_get_clientsession(hass),
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
    )
    try:
        await client.login()
    except CosmoAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except CosmoApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = CosmoCoordinator(
        hass, entry, client, entry.data[CONF_DEVICE_ID], DEFAULT_SCAN_INTERVAL
    )
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = CosmoRuntime(client, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_reload_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> None:
    """Apply changed per-watch options with a clean coordinator and timer."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.coordinator.async_cancel_locate()
    return unloaded
