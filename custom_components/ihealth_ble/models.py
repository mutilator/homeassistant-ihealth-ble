"""Device-independent data model shared by every supported iHealth device.

Pure Python (no Home Assistant or bleak imports), Python 3.9 compatible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

if TYPE_CHECKING:
    from .session import IHealthSession

# Measurement kinds. Each has its own sensors and its own event.
BLOOD_PRESSURE = "blood_pressure"
GLUCOSE = "glucose"
WEIGHT = "weight"
TEMPERATURE = "temperature"
SPO2 = "spo2"


@dataclass(frozen=True)
class Reading:
    """One measurement: its kind, when it was taken, and its named values."""

    kind: str
    time: datetime
    values: Dict[str, Any] = field(hash=False)

    def as_dict(self) -> Dict[str, Any]:
        """JSON-friendly form, for storage."""
        return {"kind": self.kind, "time": self.time.isoformat(), "values": dict(self.values)}


def dedupe(readings: Iterable[Reading]) -> List[Reading]:
    """Drop exact duplicates and sort oldest first."""
    seen: Dict[Tuple[Any, ...], Reading] = {}
    for r in readings:
        seen.setdefault((r.kind, r.time, tuple(sorted(r.values.items()))), r)
    return sorted(seen.values(), key=lambda r: r.time)


@dataclass
class SyncData:
    """What one connection to a device returned."""

    readings: List[Reading] = field(default_factory=list)
    battery: Optional[int] = None
    stored_readings: Optional[int] = None
    # Anything else worth showing in diagnostics.
    details: Dict[str, Any] = field(default_factory=dict)


SyncMethod = Callable[["IHealthSession", datetime], Awaitable[SyncData]]


@dataclass(frozen=True)
class DeviceModel:
    """Everything the integration needs to know about one iHealth model."""

    model: str  # e.g. "KN-550BT"; stored in the config entry
    description: str  # e.g. "Blood pressure monitor"
    local_names: Tuple[str, ...]  # advertised name prefixes
    service_suffix: str  # last 12 hex digits of the service UUID
    type_byte: int  # first byte of every command
    key: bytes  # shared secret for the handshake (IdentifyIns2)
    kinds: Tuple[str, ...]  # measurement kinds it produces
    sync: SyncMethod
    # Accepted Device Information protocol string prefixes (0xFF01); empty = don't check.
    protocol_prefixes: Tuple[str, ...] = ()
    # Protocol string prefixes that mean "a different model" (for shared services).
    protocol_excludes: Tuple[str, ...] = ()
    # Command the device uses to report an error, and the meanings of its codes.
    error_cmd: Optional[int] = None
    errors: Dict[int, str] = field(default_factory=dict)
    has_battery: bool = True
    # The device reports how many readings it stores.
    has_memory_count: bool = True
    # The advertised name must match too: for services several models share.
    name_required: bool = False
    # Verified on real hardware. False means implemented from the SDK only.
    verified: bool = False

    def accepts_protocol(self, protocol: Optional[str]) -> bool:
        """Whether a Device Information protocol string fits this model (None: unknown, ok)."""
        if protocol is None:
            return True
        if self.protocol_excludes and protocol.startswith(self.protocol_excludes):
            return False
        return not self.protocol_prefixes or protocol.startswith(self.protocol_prefixes)
