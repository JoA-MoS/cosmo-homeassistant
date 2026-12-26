"""Binary sensors: emergency (SOS) mode, powered off."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CosmoConfigEntry
from .const import BACKEND_FAMILY, CONF_BACKEND
from .entity import CosmoEntity
from .validation import parse_bool


@dataclass(frozen=True, kw_only=True)
class CosmoBinaryDescription(BinarySensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], bool | None]


BINARY_SENSORS: tuple[CosmoBinaryDescription, ...] = (
    CosmoBinaryDescription(
        key="emergency",
        translation_key="emergency",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:alarm-light",
        value_fn=lambda d: parse_bool(d.get("emergencyMode")),
    ),
    CosmoBinaryDescription(
        key="powered_off",
        translation_key="powered_off",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=lambda d: parse_bool(d.get("shutdown")),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CosmoConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    descriptions = BINARY_SENSORS
    if entry.data.get(CONF_BACKEND) == BACKEND_FAMILY:
        descriptions = (
            CosmoBinaryDescription(
                key="charging",
                translation_key="charging",
                device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
                value_fn=lambda d: parse_bool(d.get("charging")),
            ),
        )
    rt = entry.runtime_data
    async_add_entities(
        CosmoBinarySensor(
            rt.coordinator, entry.data["name"], entry.data.get("model"), desc
        )
        for desc in descriptions
    )


class CosmoBinarySensor(CosmoEntity, BinarySensorEntity):
    entity_description: CosmoBinaryDescription

    def __init__(
        self, coordinator, name, model, description: CosmoBinaryDescription
    ) -> None:
        super().__init__(coordinator, name, model)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.entry_id}_{description.key}"

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self._device)
