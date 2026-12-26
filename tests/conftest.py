"""Real HA fixtures; all vendor data synthetic, calls mocked, sockets disabled."""

from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cosmo.const import DEFAULT_SCAN_INTERVAL
from custom_components.cosmo.coordinator import CosmoCoordinator


@pytest.fixture(autouse=True)
def enable_custom(enable_custom_integrations):
    yield


@pytest.fixture
def entry(hass):
    entry = MockConfigEntry(
        domain="cosmo",
        version=2,
        unique_id="42",
        title="Watch",
        data={
            "email": "parent@example.test",
            "password": "test-only",
            "device_id": "42",
            "name": "Watch",
            "model": "JrTrack",
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def client():
    client = AsyncMock()
    return client


@pytest.fixture
def coordinator(hass, entry, client):
    coordinator = CosmoCoordinator(hass, entry, client, "42", DEFAULT_SCAN_INTERVAL)
    coordinator.data = {}
    coordinator.last_update_success = True
    return coordinator
