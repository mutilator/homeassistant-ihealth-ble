"""Constants for the iHealth Bluetooth integration."""

from typing import Final

DOMAIN: Final = "ihealth_ble"
MANUFACTURER: Final = "iHealth"

CONF_MODEL: Final = "model"

# iHealth devices sleep most of the time and only advertise for a while after
# being used. While one is awake, sync at most this often.
MIN_SECONDS_BETWEEN_SYNCS: Final = 30
# After a failed sync (e.g. the device was busy measuring), retry this soon.
RETRY_AFTER_FAILURE_SECONDS: Final = 15

# Readings stamped further than this into the future come from a wrong device
# clock and would otherwise stay "latest" forever.
MAX_FUTURE_SKEW_SECONDS: Final = 600

# A reading with the same values this close to the latest one is the same
# measurement seen twice: live (our clock) and from memory (the device's clock).
DUPLICATE_WINDOW_SECONDS: Final = 120

STORAGE_VERSION: Final = 1

# One event per measurement kind, e.g. "ihealth_ble_blood_pressure".
EVENT_PREFIX: Final = DOMAIN
