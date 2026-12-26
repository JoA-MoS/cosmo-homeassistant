"""Button to request an on-demand fresh GPS fix from the watch.

Enables FiLIP "active tracking" (turbo mode): the watch reports a fix every
~10s for a few minutes. This is the ONLY action that wakes the watch — it is
never triggered on a schedule. After enabling it we re-poll /v2/map a few
times so the tracker reflects the fresh fix as it lands.
"""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CosmoConfigEntry
from .const import BACKEND_FAMILY, CONF_BACKEND
from .entity import CosmoEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CosmoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    if entry.data.get(CONF_BACKEND) == BACKEND_FAMILY:
        return
    rt = entry.runtime_data
    async_add_entities(
        [CosmoLocateButton(rt.coordinator, entry.data["name"], entry.data.get("model"))]
    )


class CosmoLocateButton(CosmoEntity, ButtonEntity):
    """Request a fresh location now (turbo mode)."""

    _attr_translation_key = "request_location"
    _attr_icon = "mdi:crosshairs-gps"

    def __init__(self, coordinator, name, model) -> None:
        super().__init__(coordinator, name, model)
        self._attr_unique_id = f"{coordinator.entry_id}_request_location"

    async def async_press(self) -> None:
        await self.coordinator.async_request_location()
