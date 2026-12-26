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
    BACKEND_FAMILY,
    CONF_BACKEND,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_PASSWORD,
    CONF_SESSION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import CosmoCoordinator
from .family_api import FamilyConnectionClient, FamilyRetryState

PLATFORMS = [
    Platform.DEVICE_TRACKER,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
]


@dataclass
class CosmoRuntime:
    client: CosmoClient | FamilyConnectionClient
    coordinator: CosmoCoordinator


CosmoConfigEntry = ConfigEntry[CosmoRuntime]


def _migrate_unique_ids(hass: HomeAssistant, entry: CosmoConfigEntry) -> None:
    """One-time migration: entity unique_ids used to be keyed by the FiLIP
    device_id (f"{device_id}_tracker" etc). That breaks if the watch is ever
    replaced (new device_id) since a reconfigure would then spawn brand new
    entity_ids and orphan history. Re-key existing entities onto entry_id,
    which reconfigure never changes. Idempotent: no-op once migrated.
    """
    if entry.data.get(CONF_BACKEND) == BACKEND_FAMILY:
        return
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
    family = entry.data.get(CONF_BACKEND) == BACKEND_FAMILY

    # Keep only non-secret backoff/ownership across setup retries and reloads.
    # Deliberately process-local: removed with the entry, not persisted over restart.
    states = hass.data.setdefault(DOMAIN, {})
    state = states.setdefault(entry.entry_id, FamilyRetryState()) if family else None
    owner = object()
    if state is not None:
        state.owner = owner
    expected_data = entry.data

    def persist(session):
        nonlocal expected_data
        # Object identity tracks config-entry data revisions. Our own rotations
        # advance the expected revision; external updates revoke this writer.
        if state is None or state.owner is not owner or entry.data is not expected_data:
            return False
        if session != entry.data.get(CONF_SESSION):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_SESSION: session}
            )
            expected_data = entry.data
        return True

    client = (
        FamilyConnectionClient(hass, on_session=persist, retry_state=state)
        if family
        else CosmoClient(
            async_get_clientsession(hass),
            entry.data[CONF_EMAIL],
            entry.data[CONF_PASSWORD],
        )
    )
    coordinator = CosmoCoordinator(
        hass, entry, client, entry.data[CONF_DEVICE_ID], DEFAULT_SCAN_INTERVAL
    )
    try:
        if family:
            client.restore_session(entry.data.get(CONF_SESSION))
            await client.refresh()
            devices = await client.get_devices()
            if not any(d["id"] == entry.data[CONF_DEVICE_ID] for d in devices):
                raise CosmoAuthError("Selected watch is not on this account")
        else:
            await client.login()
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = CosmoRuntime(client, coordinator)
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except CosmoAuthError:
        await coordinator.async_shutdown()
        raise ConfigEntryAuthFailed("Cosmo authentication failed") from None
    except CosmoApiError:
        await coordinator.async_shutdown()
        raise ConfigEntryNotReady("Cosmo cloud unavailable") from None
    except BaseException:
        await coordinator.async_shutdown()
        raise

    # Cookie rotation is data-only, not a reason to restart this entry.
    options = dict(entry.options)

    async def options_updated(hass, updated_entry):
        if dict(updated_entry.options) != options:
            await async_reload_entry(hass, updated_entry)

    entry.async_on_unload(entry.add_update_listener(options_updated))
    return True


async def async_remove_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> None:
    """Drop process-local non-secret retry state only when the entry is removed."""
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)


async def async_reload_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> None:
    """Apply changed per-watch options with a clean coordinator and timer."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: CosmoConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.coordinator.async_shutdown()
    return unloaded
