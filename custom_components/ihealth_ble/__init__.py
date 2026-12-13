"""The iHealth Bluetooth integration."""

from __future__ import annotations

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant

from .coordinator import IHealthConfigEntry, IHealthCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: IHealthConfigEntry) -> bool:
    """Set up a device from a config entry."""
    coordinator = IHealthCoordinator(hass, entry)
    await coordinator.async_load()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # Start listening only after the entities exist, so the first sync's
    # update reaches them.
    entry.async_on_unload(coordinator.async_start())
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IHealthConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: IHealthConfigEntry) -> None:
    """Delete saved readings when the entry is removed."""
    await IHealthCoordinator.async_remove_store(hass, entry)
