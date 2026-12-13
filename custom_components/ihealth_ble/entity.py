"""Base entity for the iHealth Bluetooth integration."""

from __future__ import annotations

from homeassistant.components.bluetooth.passive_update_coordinator import (
    PassiveBluetoothCoordinatorEntity,
)
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo

from .const import MANUFACTURER
from .coordinator import IHealthCoordinator


class IHealthEntity(PassiveBluetoothCoordinatorEntity[IHealthCoordinator]):
    """An entity of one device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IHealthCoordinator, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            manufacturer=MANUFACTURER,
            model=coordinator.model.model,
            name=coordinator.config_entry.title,
            sw_version=coordinator.data.firmware,
            hw_version=coordinator.data.hardware,
        )

    @property
    def available(self) -> bool:
        """Stay available while the device sleeps, which is most of the time.

        Every value here is a fact about the last sync, not a live reading, so
        it stays valid until the next one.
        """
        return True
