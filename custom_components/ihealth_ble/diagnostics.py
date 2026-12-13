"""Diagnostics for the iHealth Bluetooth integration."""

from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from .coordinator import IHealthConfigEntry


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: IHealthConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": {"title": entry.title, "model": coordinator.model.model},
        "verified_model": coordinator.model.verified,
        "advertising": coordinator.available,
        "last_poll_successful": coordinator.last_poll_successful,
        "data": {
            "latest": {kind: r.as_dict() for kind, r in data.latest.items()},
            "stored_readings": data.stored_readings,
            "battery": data.battery,
            "last_sync": data.last_sync.isoformat() if data.last_sync else None,
            "firmware": data.firmware,
            "hardware": data.hardware,
            "details": data.details,
        },
    }
