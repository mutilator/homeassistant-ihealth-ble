"""iHealth KD-723 blood pressure monitor (current hardware, "com.jiuan.BPV30").

VERIFIED on real hardware (firmware 1.1.8, hardware 1.1.0), including the
clock write: a clock that had drifted was corrected. From the SDK
(``A1InSet_KD723``, ``Bp723Control``, iOS ``KD723_V2`` library). It is a close
relative of the KN-550BT: same type byte, its own key and service.

Each sync reads function info (versions, clock, 12/24 h display), the stored
count, then every record (0x41, continued while the "more" flag is set). The
clock (0x23) is only set if it is more than CLOCK_TOLERANCE_SECONDS off, and
the 12/24 h display setting it carries is sent back unchanged. If the monitor
didn't report that setting, the clock is left alone.

Never sent: 0x42 (delete memory), 0x22 (display unit), 0x31/0x37 (start/stop
a cuff measurement), 0x21 (meaning differs between models).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, tzinfo
from typing import List, Optional

from ..models import BLOOD_PRESSURE, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthError, IHealthSession

TYPE_BYTE = 0xA1
SERVICE_SUFFIX = "425056333000"  # "com.jiuan.BPV30"
KEY = bytes.fromhex("d42f2dd989d9de4e4d218c3deec9bcfc")  # IdentifyIns2.KD723Key

CMD_SET_TIME = 0x23
CMD_FUNCTION_INFO = 0x24
CMD_COUNT = 0x40
CMD_DATA = 0x41

USER = 0  # the SDK always reads user 0
RECORD_SIZE = 12
MAX_PACKETS = 100
CLOCK_TOLERANCE_SECONDS = 120
CLOCK_INFO_SIZE = 18  # function info up to the clock (11-16) and the 12/24 h flag (17)


@dataclass(frozen=True)
class FunctionInfo:
    """The reply to CMD_FUNCTION_INFO (A1InSet_KD723.analyzeFunctionInfo)."""

    capacity: int
    clock: Optional[str]
    hour24: Optional[bool]  # None if the reply was too short to include it
    firmware: str
    hardware: str
    protocol: str
    model: str


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0][:16].decode("ascii", "replace")


def _local(b: bytes, tz: tzinfo) -> Optional[datetime]:
    try:
        return datetime(2000 + b[0], b[1], b[2], b[3], b[4], b[5], tzinfo=tz)
    except ValueError:
        return None


def parse_function_info(data: bytes, tz: tzinfo) -> FunctionInfo:
    """Decode the >=107-byte function-info reply.

    A short reply is padded, but its clock and 12/24 h flag are then None
    instead of being read from the padding.
    """
    has_clock = len(data) >= CLOCK_INFO_SIZE
    data = data + bytes(max(0, 107 - len(data)))
    clock = _local(data[11:17], tz) if has_clock else None
    return FunctionInfo(
        capacity=data[7] * 256 + data[3],
        clock=clock.isoformat() if clock else None,
        hour24=data[17] == 0 if has_clock else None,
        firmware=".".join(chr(b) for b in data[53:56]),
        hardware=".".join(chr(b) for b in data[56:59]),
        protocol=_text(data[21:37]),
        model=_text(data[75:91]),
    )


def parse_count(data: bytes) -> int:
    """Stored records. The SDKs disagree on the layout; both agree on byte 1 (capacity is 99)."""
    return data[1] if len(data) > 1 else 0


def parse_records(raw: bytes, tz: tzinfo) -> List[Reading]:
    """Decode 12-byte records: time(6) | sys-dia | dia | pulse | scheme | flags | unused.

    Flags: bit 7 irregular heartbeat, bit 4 arm movement (as on iOS and the
    KN-550BT; Android reads bit 6), bit 0 the time needs correction.
    """
    readings = []
    for i in range(len(raw) // RECORD_SIZE):
        r = raw[i * RECORD_SIZE : (i + 1) * RECORD_SIZE]
        when = _local(r[0:6], tz)
        if when is None:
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


def time_payload(now: datetime, hour24: bool) -> bytes:
    """CMD_SET_TIME payload: local time and the 12/24 h display flag (0 = 24 h)."""
    return bytes(
        [now.year - 2000, now.month, now.day, now.hour, now.minute, now.second,
         0 if hour24 else 1]
    )


async def history(session: IHealthSession) -> List[Reading]:
    """Download every record, re-requesting while the "more" flag is set."""
    raw = b""
    data = await session.request(CMD_DATA, bytes([USER]))
    for _ in range(MAX_PACKETS):
        raw += data[2:]
        if len(data) < 2 or data[1] == 0:
            return parse_records(raw, session.tz)
        data = await session.request(CMD_DATA, bytes([data[0]]))
    raise IHealthError("KD-723 history download did not finish")


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Function info, count, history; fix the clock only if it drifted."""
    info = parse_function_info(await session.request(CMD_FUNCTION_INFO), session.tz)
    # The vendor notes say the count must be read before the data.
    count = parse_count(await session.request(CMD_COUNT, bytes([USER])))
    readings = await history(session) if count else []
    clock = datetime.fromisoformat(info.clock) if info.clock else None
    drifted = clock is None or abs((clock - now).total_seconds()) > CLOCK_TOLERANCE_SECONDS
    # The write also sets the 12/24 h display, so never send it without knowing that setting.
    if drifted and info.hour24 is not None:
        await session.request(CMD_SET_TIME, time_payload(now.astimezone(session.tz), info.hour24))
    return SyncData(readings=readings, stored_readings=count, details={"function_info": asdict(info)})


MODEL = DeviceModel(
    model="KD-723",
    description="Blood pressure monitor",
    local_names=("KD-723", "KD723"),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(BLOOD_PRESSURE,),
    sync=sync,
    has_battery=False,
    verified=True,
)
