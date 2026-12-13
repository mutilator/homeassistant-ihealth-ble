"""Registry of supported iHealth models.

Pure Python (no Home Assistant or bleak imports), Python 3.9 compatible.
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from ..models import DeviceModel
from ..transport import service_uuid
from . import bg1a, bg1s, bg5s, hs2s, kd723, kn550bt, po1, pt3sbt

MODELS: Dict[str, DeviceModel] = {
    m.model: m
    for m in (
        kn550bt.MODEL,
        bg5s.MODEL,
        kd723.MODEL,
        bg1s.MODEL,
        bg1a.MODEL,
        pt3sbt.MODEL,
        po1.MODEL,
        hs2s.HS2S_PRO_MODEL,
        hs2s.HS2S_MODEL,
    )
}

# Older hardware with iHealth's earlier transport (BleCommProtocol + IdentifyIns),
# which this integration does not implement: e.g. KN-550BT units advertising
# "com.jiuan.BPAV21" or "com.jiuan.BPAV10".
LEGACY_SERVICE_UUIDS = (
    service_uuid("425041563231"),
    service_uuid("425041563130"),
)


def _name_match(model: DeviceModel, name: Optional[str]) -> int:
    """Length of the longest of the model's name prefixes that `name` starts with (0: none)."""
    lowered = (name or "").lower()
    return max((len(p) for p in model.local_names if lowered.startswith(p.lower())), default=0)


def candidates(name: Optional[str], service_uuids: Iterable[str]) -> List[DeviceModel]:
    """Every supported model an advertisement could be.

    The service UUID narrows it down; where several models share a service
    (the KN-550BT and the BG5S), the advertised name decides if it names one
    of them. Home Assistant often doesn't see the name (it may only be in the
    scan response), so otherwise all of them stay candidates rather than one
    being guessed. Without service UUIDs, only a name match counts.
    """
    uuids = {u.lower() for u in service_uuids}
    if uuids & set(LEGACY_SERVICE_UUIDS):
        return []
    pool = [m for m in MODELS.values() if service_uuid(m.service_suffix) in uuids]
    best = max((_name_match(m, name) for m in (pool or MODELS.values())), default=0)
    if best:
        return [m for m in (pool or MODELS.values()) if _name_match(m, name) == best]
    return pool


def identify(name: Optional[str], service_uuids: Iterable[str]) -> Optional[DeviceModel]:
    """The model an advertisement belongs to, or None if unknown or ambiguous."""
    found = candidates(name, service_uuids)
    return found[0] if len(found) == 1 else None


def from_device_info(model_number: Optional[str], protocol: Optional[str]) -> Optional[DeviceModel]:
    """The model a connected device reports in Device Information, if it names one.

    This is authoritative where the advertisement was ambiguous: e.g. a KN-550BT
    reports model "KN-550BT" and protocol "com.jiuan.BPAV21".
    """
    best = max((_name_match(m, model_number) for m in MODELS.values()), default=0)
    if best:
        return next(m for m in MODELS.values() if _name_match(m, model_number) == best)
    for model in MODELS.values():
        if protocol and model.protocol_prefixes and protocol.startswith(model.protocol_prefixes):
            return model
    return None


def is_legacy(service_uuids: Iterable[str]) -> bool:
    """True for older hardware that uses the unsupported transport."""
    return bool({u.lower() for u in service_uuids} & set(LEGACY_SERVICE_UUIDS))
