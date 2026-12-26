"""Device tracker showing the watch's last-known location on the HA map."""

from __future__ import annotations

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CosmoConfigEntry
from .entity import CosmoEntity
from .validation import accuracy, location, parse_bool


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CosmoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    rt = entry.runtime_data
    async_add_entities(
        [CosmoTracker(rt.coordinator, entry.data["name"], entry.data.get("model"))]
    )


class CosmoTracker(CosmoEntity, TrackerEntity):
    """The watch as a GPS tracker."""

    _attr_name = None
    _attr_icon = "mdi:watch"

    def __init__(self, coordinator, name, model) -> None:
        super().__init__(coordinator, name, model)
        self._attr_unique_id = f"{coordinator.entry_id}_tracker"

    @property
    def source_type(self) -> SourceType:
        return SourceType.GPS

    @property
    def available(self) -> bool:
        return (
            super().available
            and location(self._device, self.coordinator.location_timeout) is not None
        )

    @property
    def latitude(self) -> float | None:
        fix = location(self._device, self.coordinator.location_timeout)
        return fix[0] if fix else None

    @property
    def longitude(self) -> float | None:
        fix = location(self._device, self.coordinator.location_timeout)
        return fix[1] if fix else None

    @property
    def location_accuracy(self) -> int:
        return accuracy(self._device.get("radius"))

    @property
    def extra_state_attributes(self) -> dict:
        d = self._device
        attributes = {"gps_date": d.get("gpsDate")}
        if self.coordinator.entry.data.get("backend") != "family_connection":
            attributes["emergency_mode"] = parse_bool(d.get("emergencyMode"))
        return attributes
