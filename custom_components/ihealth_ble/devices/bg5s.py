"""iHealth BG5S blood glucose meter (current hardware, "com.jiuan.dev" service).

UNVERIFIED: implemented from the SDK (``Bg5sInsSet``, ``Bg5sControl``, iOS
``BG5S.h``) only. Nobody has run it against a real meter yet.

It advertises the same service as the KN-550BT; the SDK tells them apart only
by the KN-550BT's name. Each sync reads the status (battery, clock, record
count) and downloads stored results (0x4B, 19 per packet). It writes nothing:
pushed events are only acknowledged, as the SDK does.

Not sent until verified on real hardware: 0x49 (set the clock) and 0x31 (arm
a measurement), so nothing is caught live. The sync is short, and the meter
stores measurements taken while no host is connected; they arrive at the
next sync.

Never sent: 0x43 (delete records), 0x47 (reset strip counter), 0x23 (unit),
0x25 (strip code table; the SDK sends it on its own, we don't), 0xA0/0xA1/0xA2
(offline mode, Bluetooth off, display mode).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import List, Optional

from ..models import GLUCOSE, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthError, IHealthSession

TYPE_BYTE = 0xA2
SERVICE_SUFFIX = "646576000000"  # "com.jiuan.dev", shared with the KN-550BT
KEY = bytes.fromhex("748fa3a542cb02a746ffbfe07c61b866")  # IdentifyIns2.BG5SKey

CMD_STATUS = 0x26
CMD_RECORDS = 0x4B
# Pushed by the meter. All but CMD_BLOOD are acknowledged, as the SDK does.
CMD_ERROR = 0x2C
CMD_STRIP_IN = 0x33
CMD_BLOOD = 0x34
CMD_STRIP_OUT = 0x35
CMD_RESULT = 0x36
CMD_CHARGE_START = 0x37
CMD_CHARGE_END = 0x38
ACKED = {CMD_ERROR, CMD_STRIP_IN, CMD_STRIP_OUT, CMD_RESULT, CMD_CHARGE_START, CMD_CHARGE_END}

RECORD_SIZE = 7
PER_PACKET = 19


@dataclass(frozen=True)
class Status:
    """The reply to CMD_STATUS."""

    battery: Optional[int]
    clock: Optional[datetime]  # UTC
    tz_hours: float
    strips_used: int
    stored: int
    unit: str


def _tz_hours(byte: int) -> float:
    """Time-zone byte: bit 7 = negative, bits 0-6 = quarter hours."""
    return (-1 if byte & 0x80 else 1) * (byte & 0x7F) / 4


def parse_status(data: bytes) -> Optional[Status]:
    """Decode the CMD_STATUS reply; None if too short (the SDK ignores those too)."""
    if len(data) < 15:
        return None
    try:
        clock: Optional[datetime] = datetime(
            2000 + data[1], data[2], data[3], data[4], data[5], data[6], tzinfo=timezone.utc
        )
    except ValueError:
        clock = None
    return Status(
        battery=data[0] if 0 < data[0] <= 100 else None,
        clock=clock,
        tz_hours=_tz_hours(data[7]),
        strips_used=int.from_bytes(data[8:10], "big"),
        stored=int.from_bytes(data[10:12], "big"),
        unit={1: "mmol/L", 2: "mg/dL"}.get(data[14], "unset"),
    )


def parse_record(
    r: bytes, device_clock: Optional[datetime], now: datetime
) -> Optional[Reading]:
    """Decode one 7-byte record (Bg5sInsSet.java:554-610).

    Times are UTC. Records the meter marks as correctable (r0 bit 7 clear) are
    shifted by the meter's clock drift, as the SDK does.
    """
    second = ((r[1] >> 4) << 2) | (r[4] >> 6)
    try:
        when = datetime(
            2000 + (r[0] & 0x7F), r[1] & 0x0F, r[2] & 0x1F, r[3], r[4] & 0x3F, second,
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None
    value = ((r[5] & 0x03) << 8) | r[6]
    if value == 0:
        return None
    correctable = not r[0] & 0x80
    if correctable and device_clock is not None and when <= device_clock:
        when = now.astimezone(timezone.utc) - (device_clock - when)
    return Reading(GLUCOSE, when, {"glucose": value, "time_uncertain": False})


async def records(session: IHealthSession, status: Status, now: datetime) -> List[Reading]:
    """Download every stored record. The meter keeps them afterwards."""
    readings: List[Reading] = []
    for index in range(status.stored // PER_PACKET + 1):
        data = await session.request(CMD_RECORDS, bytes([index, 0, 0]))
        count = data[0] if data else 0
        if len(data) > 1 and data[1] != index:
            raise IHealthError(f"BG5S sent record packet {data[1]}, expected {index}")
        for i in range(count):
            rec = data[2 + i * RECORD_SIZE : 2 + (i + 1) * RECORD_SIZE]
            if len(rec) == RECORD_SIZE and (r := parse_record(rec, status.clock, now)):
                readings.append(r)
        if count < PER_PACKET:
            break
    return readings


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Status and stored records."""

    async def ack(cmd: int, data: bytes) -> None:
        if cmd in ACKED:
            await session.send(cmd)

    session.unsolicited = ack
    status = parse_status(await session.request(CMD_STATUS, b"\0\0\0"))
    if status is None:
        raise IHealthError("BG5S status reply too short")
    stored = await records(session, status, now) if status.stored else []
    details = asdict(status)
    details["clock"] = status.clock.isoformat() if status.clock else None
    return SyncData(
        readings=dedupe(stored),
        battery=status.battery,
        stored_readings=status.stored,
        details=details,
    )


MODEL = DeviceModel(
    model="BG5S",
    description="Blood glucose meter",
    local_names=("BG5S",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(GLUCOSE,),
    sync=sync,
    # Shares its service with the KN-550BT, which reports protocol
    # "com.jiuan.BPAV21": refuse that.
    protocol_excludes=("com.jiuan.BPAV",),
)
