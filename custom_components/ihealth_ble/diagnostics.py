"""Diagnostics for the iHealth Bluetooth integration.

Diagnostics files get attached to public issues, so they hold no health data:
no reading values and no device-specific details (some, such as a glucose
meter's "result above range" error, are health data too). They also leave out
the entry title, which carries part of the Bluetooth address and may have been
renamed to a person's name. What remains is enough to see whether syncing
works: model, versions, counts and times.
"""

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
        "model": coordinator.model.model,
        "verified_model": coordinator.model.verified,
        "advertising": coordinator.available,
        "last_poll_successful": coordinator.last_poll_successful,
        "data": {
            # When each kind was last measured, without the measured values.
            "last_measured": {kind: r.time.isoformat() for kind, r in data.latest.items()},
            "stored_readings": data.stored_readings,
            "battery": data.battery,
            "last_sync": data.last_sync.isoformat() if data.last_sync else None,
            "firmware": data.firmware,
            "hardware": data.hardware,
        },
    }
