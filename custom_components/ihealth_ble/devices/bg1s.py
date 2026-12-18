"""iHealth BG1S blood glucose meter.

UNVERIFIED: implemented from the SDK (``Bg1sInsSet``, ``Bg1sControl``, iOS
``BG1S.h``) only. Nobody has run it against a real meter yet.

The BG1S stores nothing: results only exist as live messages to a connected,
authenticated host, and applying blood before the connection is an error
(code 7). So a sync reads the status and stays connected until the result,
an error, the strip coming out, or a timeout, acknowledging what the meter
pushes. Readings are only captured when Home Assistant connects before blood
is applied.

Not sent until verified on real hardware: 0xA1 (set the measurement mode).
The iHealth app sends it before a measurement; whether the meter reports a
result without it is unknown.

Never sent: 0xA9 (write strip code), 0x10/0x11 (clock commands; 0x11's meaning
is unknown).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from ..models import GLUCOSE, DeviceModel, Reading, SyncData
from ..session import IHealthSession

TYPE_BYTE = 0xA2
SERVICE_SUFFIX = "424756343300"  # "com.jiuan.BGV43"
KEY = bytes.fromhex("7aa4a4f682fdc6859ba7d35bb51c9d29")  # IdentifyIns2.Bg1sKey

CMD_STATUS = 0xA0
CMD_ERROR = 0xA2  # pushed
CMD_BLOOD = 0xA3  # pushed: blood detected (not acknowledged)
CMD_STRIP = 0xA4  # pushed: 1 strip in, 2 strip out
CMD_RESULT = 0xA5  # pushed: mode | u16 mg/dL
CMD_TIME_QUERY = 0x13  # pushed for unknown reasons; the SDK acks it

MODE_BLOOD = 0  # the mode byte of a result; 1 is control solution
STRIP_OUT = 2
LIVE_SECONDS = 150
# The SDK turns results outside this range into "too low"/"too high" errors.
MIN_MG_DL, MAX_MG_DL = 20, 600

ERRORS = {
    1: "Low battery",
    2: "2.5 V reference unstable",
    3: "Used or bad test strip",
    4: "Strip code read failure",
    5: "Temperature too low",
    6: "Temperature too high",
    7: "Blood applied before the Bluetooth connection",
    15: "Unknown error",
}


def parse_result(data: bytes, when: datetime) -> Optional[Reading]:
    """Decode a pushed CMD_RESULT; None for control solution or out-of-range values."""
    if len(data) < 3 or data[0] != MODE_BLOOD:
        return None
    value = int.from_bytes(data[1:3], "big")
    if not MIN_MG_DL <= value <= MAX_MG_DL:
        return None
    return Reading(GLUCOSE, when, {"glucose": value, "time_uncertain": False})


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Read the status, then wait for a live result."""
    live: List[Reading] = []
    state: Dict[str, Any] = {"done": False, "errors": []}

    async def on_push(cmd: int, data: bytes) -> None:
        if cmd == CMD_STRIP:
            status = data[0] if data else 0
            await session.send(CMD_STRIP, bytes([status, 0]))
            if status == STRIP_OUT:
                state["done"] = True
        elif cmd == CMD_RESULT:
            await session.send(CMD_RESULT, b"\0\0")
            if (reading := parse_result(data, datetime.now(session.tz))) is not None:
                live.append(reading)
            state["done"] = True
        elif cmd == CMD_ERROR:
            await session.send(CMD_ERROR, b"\0\0")
            code = data[0] if data else -1
            state["errors"].append(f"{code}: {ERRORS.get(code, 'unknown')}")
            state["done"] = True
        elif cmd == CMD_TIME_QUERY:
            await session.send(CMD_TIME_QUERY, b"\0\0")

    session.unsolicited = on_push
    status = await session.request(CMD_STATUS)
    await session.listen(LIVE_SECONDS, lambda: state["done"])
    status = status + bytes(max(0, 3 - len(status)))
    return SyncData(
        readings=live,
        details={
            "battery_raw": status[0],
            "blood_code_version": status[1],
            "control_code_version": status[2],
            "errors": state["errors"],
        },
    )


MODEL = DeviceModel(
    model="BG1S",
    description="Blood glucose meter",
    local_names=("BG1S",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(GLUCOSE,),
    sync=sync,
    has_battery=False,
    has_memory_count=False,
)
