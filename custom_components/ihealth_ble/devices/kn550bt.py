"""iHealth KN-550BT (iHealth Track) blood pressure monitor.

VERIFIED on real hardware (firmware 3.0.8, protocol string com.jiuan.BPAV21).
From the SDK classes ``A1InsSetCommon`` and ``A1InSet_KN550BT``.

The monitor sleeps; it advertises for about a minute after a measurement or a
button press. Each sync sets its clock (sent with the function-info query, as
the iHealth app does) and downloads every stored reading. Its memory (99
readings) is never erased: command 0x47 would do that.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, tzinfo
from typing import List, Optional, Tuple

from ..models import BLOOD_PRESSURE, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthError, IHealthSession

TYPE_BYTE = 0xA1  # every blood pressure monitor command starts with this
SERVICE_SUFFIX = "646576000000"  # "com.jiuan.dev", shared with the BG5S
SUPPORTED_PROTOCOL = "com.jiuan.BPAV21"
# Shared secret for the handshake (IdentifyIns2.KN550Key).
KEY = bytes.fromhex("19010796f2231a688b5434628c57eb19")

CMD_BATTERY = 0x20
CMD_FUNCTION_INFO = 0x21  # also sets the clock
CMD_ERROR = 0x38
CMD_HISTORY_COUNT = 0x40
# 0x47 tells the monitor the transfer is finished, which ERASES its memory.
CMD_HISTORY_DELETE = 0x47
CMD_HISTORY = 0x4A
CMD_GET_TIME = 0x62

RECORD_SIZE = 11
BATTERY_TIMEOUT = 2.5
MAX_HISTORY_CHUNKS = 200

ERRORS = {
    0: "No suitable zero pressure found within 20 s",
    1: "Systolic pressure not found",
    2: "Diastolic pressure not found, or lower than systolic",
    3: "Cuff inflated too fast",
    4: "Cuff inflated too slowly",
    5: "Pressure exceeded 300 mmHg",
    6: "Pressure stayed above 15 mmHg for more than 160 s",
    7: "Memory read/write error",
    8: "Memory backup error",
    10: "Calibration (span) error",
    11: "Checksum error",
    12: "Connection error",
    13: "Low battery",
    14: "Reading above the upper limit",
    16: "Reading below the lower limit",
    17: "Too much arm movement",
    32: "The monitor is measuring and can't respond",
}


@dataclass(frozen=True)
class FunctionInfo:
    """The reply to CMD_FUNCTION_INFO, for the BPAV21 protocol."""

    memory_groups: int
    max_memory: int
    unit_mmhg: bool
    backlight_on: bool
    clock_on: bool


def function_info_payload(now: datetime) -> bytes:
    """Local wall-clock time, as sent with CMD_FUNCTION_INFO."""
    return bytes(
        [max(now.year - 2000, 0), now.month, now.day, now.hour, now.minute, now.second]
    )


def parse_function_info(data: bytes) -> FunctionInfo:
    """Decode the BPAV21 function-info reply (A1InSet_KN550BT.analyzeFunctionInfo_new)."""
    data = data + bytes(max(0, 9 - len(data)))
    return FunctionInfo(
        memory_groups=data[2],
        max_memory=data[7] * 256 + data[3],
        unit_mmhg=not data[4] & 0x20,
        backlight_on=bool(data[8] & 1),
        clock_on=bool(data[8] & 2),
    )


def parse_time(data: bytes, tz: tzinfo) -> Optional[datetime]:
    """Decode the CMD_GET_TIME reply (local wall-clock time)."""
    if len(data) < 6:
        return None
    try:
        return datetime(2000 + data[0], data[1], data[2], data[3], data[4], data[5], tzinfo=tz)
    except ValueError:
        return None


def history_count(data: bytes) -> int:
    """Decode the CMD_HISTORY_COUNT reply: the number of stored readings."""
    return data[1] if len(data) > 1 else 0


def history_chunk(data: bytes) -> Tuple[bytes, bool]:
    """Split one CMD_HISTORY reply into (record bytes, more chunks follow)."""
    return data[2:], len(data) > 1 and data[1] != 0


def parse_records(raw: bytes, tz: tzinfo) -> List[Reading]:
    """Decode 11-byte BPAV21 records into readings, oldest first, de-duplicated.

    Record: ``yy mm dd hh mi ss | sys-dia | dia | pulse | scheme | flags``,
    with flags bit 7 = irregular heartbeat, bit 4 = arm movement, bit 0 = the
    time needs correction (the SDK's "isRightTime"; firmware 2.0.1 and later).
    """
    readings = []
    for i in range(len(raw) // RECORD_SIZE):
        r = raw[i * RECORD_SIZE : (i + 1) * RECORD_SIZE]
        try:
            when = datetime(2000 + r[0], r[1], r[2], r[3], r[4], r[5], tzinfo=tz)
        except ValueError:
            continue
        readings.append(
            Reading(
                BLOOD_PRESSURE,
                when,
                {
                    "systolic": r[7] + r[6],
                    "diastolic": r[7],
                    "pulse": r[8],
                    "irregular_heartbeat": bool(r[10] & 0x80),
                    "body_movement": bool(r[10] & 0x10),
                    "time_uncertain": bool(r[10] & 0x01),
                },
            )
        )
    return dedupe(readings)


# ---------- commands ----------


async def set_clock(session: IHealthSession, now: datetime) -> FunctionInfo:
    """Send the local time with the function-info query, which sets the clock."""
    return parse_function_info(
        await session.request(CMD_FUNCTION_INFO, function_info_payload(now))
    )


async def get_time(session: IHealthSession) -> Optional[datetime]:
    """Read the monitor's clock."""
    return parse_time(await session.request(CMD_GET_TIME), session.tz)


async def battery(session: IHealthSession) -> Optional[int]:
    """Battery percentage, or None if this firmware doesn't report it."""
    try:
        data = await session.request(CMD_BATTERY, b"\0\0\0", timeout=BATTERY_TIMEOUT)
    except IHealthError:
        return None
    level = data[0] if data else 0
    # Firmware without a battery gauge (3.0.8 among them) answers 0xFF.
    return level if 0 < level <= 100 else None


async def stored_count(session: IHealthSession) -> int:
    """Number of readings stored on the monitor."""
    return history_count(await session.request(CMD_HISTORY_COUNT, b"\x01\0\0"))


async def history(session: IHealthSession) -> List[Reading]:
    """Download every stored reading. The monitor keeps them afterwards."""
    if await stored_count(session) == 0:
        return []
    raw = b""
    for _ in range(MAX_HISTORY_CHUNKS):
        records, more = history_chunk(await session.request(CMD_HISTORY, b"\x01\0\0"))
        raw += records
        if not more:
            return parse_records(raw, session.tz)
    raise IHealthError("History download did not finish")


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Set the clock, download history, read the battery."""
    info = await set_clock(session, now)
    readings = await history(session)
    level = await battery(session)
    return SyncData(
        readings=readings,
        battery=level,
        stored_readings=len(readings),
        details={"function_info": asdict(info)},
    )


MODEL = DeviceModel(
    model="KN-550BT",
    description="Blood pressure monitor",
    local_names=("KN-550BT",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(BLOOD_PRESSURE,),
    sync=sync,
    protocol_prefixes=(SUPPORTED_PROTOCOL,),
    error_cmd=CMD_ERROR,
    errors=ERRORS,
    # Firmware 3.0.8 has no battery gauge; the sensor starts disabled.
    has_battery=False,
    # The BG5S advertises the same service.
    name_required=True,
    verified=True,
)
