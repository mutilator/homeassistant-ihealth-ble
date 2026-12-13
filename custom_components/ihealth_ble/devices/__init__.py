"""Registry of supported iHealth models.

Pure Python (no Home Assistant or bleak imports), Python 3.9 compatible.
"""

from __future__ import annotations

from typing import Dict, Iterable, Optional

from ..models import DeviceModel
from ..transport import service_uuid
from . import bg1a, bg1s, bg5s, hs2s, kd723, kn550bt, po1, pt3sbt

# Order matters where models share a service: those that need a name match
# come before any that take the rest of that service.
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


def identify(name: Optional[str], service_uuids: Iterable[str]) -> Optional[DeviceModel]:
    """Match an advertisement to a supported model, or None.

    A model with a service UUID of its own is recognised by that alone (its
    advertised name isn't documented). Where models share a service, the
    advertised name decides. Without service UUIDs (e.g. passive scanning),
    the name alone is used.
    """
    uuids = {u.lower() for u in service_uuids}
    if uuids & set(LEGACY_SERVICE_UUIDS):
        return None
    for model in MODELS.values():
        name_ok = any((name or "").startswith(prefix) for prefix in model.local_names)
        if service_uuid(model.service_suffix) in uuids:
            if name_ok or not model.name_required:
                return model
        elif not uuids and name_ok:
            return model
    return None


def is_legacy(service_uuids: Iterable[str]) -> bool:
    """True for older hardware that uses the unsupported transport."""
    return bool({u.lower() for u in service_uuids} & set(LEGACY_SERVICE_UUIDS))
