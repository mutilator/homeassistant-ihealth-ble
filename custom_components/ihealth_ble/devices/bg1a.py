"""iHealth BG1A blood glucose meter.

UNVERIFIED: implemented from the SDK (``Bg1aInsSet``, ``Bg1aControl``, iOS
``BG1A.h``) only. Nobody has run it against a real meter yet.

The meter keeps results taken without a phone and hands them over with 0xA5,
so it is useful when Home Assistant only reaches it later. iOS notes say it
only becomes connectable once a strip is inserted; while one is in, the sync
also stays connected to catch the live result (0xA3).

Never sent: 0xA6 (delete history), 0xC1 (factory/calibration mode), 0xAA and
0xA8 (strip code write/query).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, tzinfo
from typing import Any, Dict, List, Optional

from ..models import GLUCOSE, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthSession

TYPE_BYTE = 0xA2
SERVICE_SUFFIX = "424756343400"  # "com.jiuan.BGV44"
KEY = bytes.fromhex("722005a5009c569b07b6abc1818bc44f")  # IdentifyIns2.Bg1aKey

CMD_INFO = 0xA0
CMD_PROCESS = 0xA2  # pushed: strip status, or an error when payload[0] == 7
CMD_RESULT = 0xA3  # pushed: live result
CMD_SET_TIME = 0xA4
CMD_HISTORY = 0xA5

RECORD_SIZE = 42
STRIP_GLUCOSE = 1
# Strip statuses (payload[0] of 0xA2): 0 inserted, 1 removed, 2-6 blood drawing.
STRIP_REMOVED = 1
PROCESS_ERROR = 7

# How long to wait for a live result while a strip is in, and otherwise.
LIVE_SECONDS = 120
IDLE_SECONDS = 3
# History may come as several 0xA5 frames; stop after this much quiet.
HISTORY_QUIET = 2.0
HISTORY_FIRST = 5.0

ERRORS = {
    1: "Calculation result is zero",
    2: "Abnormally low current",
    3: "Algorithm error",
    4: "Blood-draw timeout",
    5: "Missing XM1",
    6: "Sample exception",
    10: "Self-check error",
    11: "Unrecognised strip type",
    12: "Used strip",
    14: "Low battery",
    15: "Voltage too high",
    16: "Temperature too low",
    17: "Temperature too high",
    18: "Flash write failed",
    20: "No calibration-check mark",
    21: "No calibration-recheck mark",
    22: "No strip-socket check mark",
    23: "Blood applied too early",
}


@dataclass(frozen=True)
class Info:
    """The reply to CMD_INFO."""

    battery: int
    history_pending: bool
    clock: Optional[str]
    firmware: str
    hardware: str
    protocol: str


def _epoch(tz: tzinfo) -> float:
    """The meter counts seconds from 2000-01-01 00:00 in the phone's local zone."""
    return datetime(2000, 1, 1, tzinfo=tz).timestamp()


def encode_time(now: datetime, tz: tzinfo) -> bytes:
    """Clock payload for CMD_SET_TIME."""
    return max(0, int(now.timestamp() - _epoch(tz))).to_bytes(4, "big")


def decode_time(seconds: int, tz: tzinfo) -> datetime:
    """Inverse of encode_time."""
    return datetime.fromtimestamp(_epoch(tz) + seconds, tz)


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0][:16].decode("ascii", "replace")


def _dotted(raw: bytes) -> str:
    return ".".join(chr(b) for b in raw)


def parse_info(data: bytes, tz: tzinfo) -> Info:
    """Decode the ~102-byte CMD_INFO reply (Bg1aInsSet.analyzeDeviceInfo)."""
    data = data + bytes(max(0, 54 - len(data)))
    seconds = int.from_bytes(data[6:10], "big")
    return Info(
        battery=data[0],
        history_pending=data[5] == 1,
        clock=decode_time(seconds, tz).isoformat() if seconds else None,
        firmware=_dotted(data[48:51]),
        hardware=_dotted(data[51:54]),
        protocol=_text(data[16:32]),
    )


def is_glucose(mode: int, value: int, log: bytes) -> bool:
    """A blood reading on a glucose strip, not control solution, with a value."""
    if mode != 0 or not 0 < value < 0xFFFF:
        return False
    if len(log) >= 29:
        strip_type, is_ctl, error = log[0], log[27], log[28]
        return strip_type == STRIP_GLUCOSE and is_ctl == 0 and error == 0
    return True


def parse_history(data: bytes, tz: tzinfo) -> List[Reading]:
    """Decode one CMD_HISTORY reply: count, then 42-byte records.

    Record: ``time_flag | u32 seconds | error | mode | u16 mg/dL | 33-byte log``.
    """
    readings = []
    count = data[0] if data else 0
    for i in range(count):
        rec = data[1 + i * RECORD_SIZE : 1 + (i + 1) * RECORD_SIZE]
        if len(rec) < RECORD_SIZE:
            break
        value = int.from_bytes(rec[7:9], "big")
        if rec[5] != 0 or not is_glucose(rec[6], value, rec[9:]):
            continue
        readings.append(
            Reading(
                GLUCOSE,
                decode_time(int.from_bytes(rec[1:5], "big"), tz),
                {"glucose": value, "time_uncertain": bool(rec[0])},
            )
        )
    return readings


def parse_live_result(data: bytes, when: datetime) -> Optional[Reading]:
    """Decode a pushed CMD_RESULT: ``status | mode | u16 mg/dL | 33-byte log``.

    It carries no time, so the time it arrived is used.
    """
    if len(data) < 4 or data[0] != 0:
        return None
    value = int.from_bytes(data[2:4], "big")
    if not is_glucose(data[1], value, data[4:]):
        return None
    return Reading(GLUCOSE, when, {"glucose": value, "time_uncertain": False})


async def history(session: IHealthSession) -> List[Reading]:
    """Request stored results; collect every 0xA5 frame until the line goes quiet."""
    await session.send(CMD_HISTORY)
    readings: List[Reading] = []
    got = await session.wait_for({CMD_HISTORY}, HISTORY_FIRST)
    while got is not None:
        readings += parse_history(got[1], session.tz)
        got = await session.wait_for({CMD_HISTORY}, HISTORY_QUIET)
    return readings


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Read stored results, set the clock, then catch a live result if a strip is in."""
    live: List[Reading] = []
    state: Dict[str, Any] = {"strip_in": False, "done": False, "errors": []}

    async def on_push(cmd: int, data: bytes) -> None:
        if cmd == CMD_PROCESS:
            await session.send(CMD_PROCESS, b"\0\0")  # the SDK acks every one
            status = data[0] if data else STRIP_REMOVED
            if status == PROCESS_ERROR:
                code = int.from_bytes(data[1:3], "big")
                state["errors"].append(f"{code}: {ERRORS.get(code, 'unknown')}")
                state["done"] = True
            elif status == STRIP_REMOVED:
                state["strip_in"], state["done"] = False, True
            else:
                state["strip_in"] = True
        elif cmd == CMD_RESULT:
            await session.send(CMD_RESULT, b"\0\0")
            if (reading := parse_live_result(data, datetime.now(session.tz))) is not None:
                live.append(reading)
            state["done"] = True

    session.unsolicited = on_push
    info = parse_info(await session.request(CMD_INFO), session.tz)
    stored = await history(session)
    await session.request(CMD_SET_TIME, encode_time(now, session.tz))
    await session.listen(
        LIVE_SECONDS if state["strip_in"] else IDLE_SECONDS, lambda: state["done"]
    )
    return SyncData(
        readings=dedupe(stored + live),
        details={"info": asdict(info), "errors": state["errors"]},
    )


MODEL = DeviceModel(
    model="BG1A",
    description="Blood glucose meter",
    local_names=("BG1A",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(GLUCOSE,),
    sync=sync,
    # The battery byte's unit is undocumented, so it only goes to diagnostics.
    has_battery=False,
    has_memory_count=False,
)
