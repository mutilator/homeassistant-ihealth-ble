"""iHealth PT3SBT infrared (forehead) thermometer.

UNVERIFIED: implemented from the SDK (``Pt3sbtInsSet``, ``Pt3sbtControl``, iOS
``PT3SBT.h`` and library disassembly) only. Nobody has run it against a real
thermometer yet.

Each sync reads battery, unit and the stored records (paged with 0x06), then
waits briefly for a live measurement (0x08), which it acknowledges as the SDK
does. Nothing else is written.

Not sent until verified on real hardware: 0x01 (set the clock). The vendor
says to set it on every connection; until this is verified, records keep the
thermometer's own time (set by the iHealth app), and those dated before 2020
are marked time_uncertain.

Never sent: 0x07 (delete records), 0x03 (set unit), 0x09 (factory data).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..models import TEMPERATURE, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthError, IHealthSession

TYPE_BYTE = 0xAE
SERVICE_SUFFIX = "505433534254"  # "com.jiuan.PT3SBT"
KEY = bytes.fromhex("ac35343c6dc19bc0e1fe5b753426bb56")  # IdentifyIns2.PT3Key

CMD_BATTERY = 0x02
CMD_UNIT = 0x04
CMD_COUNT = 0x05
CMD_PAGE = 0x06
CMD_LIVE = 0x08  # pushed
CMD_UNIT_CHANGED = 0x0A  # pushed

RECORD_SIZE = 16
MAX_PAGES = 256
LIVE_SECONDS = 20
# Before this the clock was never set and the time means nothing.
EARLIEST_VALID = datetime(2020, 1, 1, tzinfo=timezone.utc)


def body_celsius(raw: int) -> Optional[float]:
    """Body temperature from hundredths of a degree, in °C.

    Vendor examples are °C (3520 = 35.20 °C). Whether the value follows the
    display unit is undocumented, but human body temperatures in °C and °F
    can't be confused, so either is accepted. Anything else is not a reading.
    """
    value = raw / 100
    if 25 <= value <= 50:
        return round(value, 2)
    if 77 <= value <= 122:
        return round((value - 32) * 5 / 9, 2)
    return None


def parse_record(rec: bytes, tz: Any) -> Optional[Reading]:
    """Decode a 16-byte record: Tbody, Tobj, Tamb, Tex, distance, Vbat (u16), TS (u32 UTC)."""
    celsius = body_celsius(int.from_bytes(rec[0:2], "big"))
    if celsius is None:
        return None
    when = datetime.fromtimestamp(int.from_bytes(rec[12:16], "big"), timezone.utc)
    return Reading(
        TEMPERATURE,
        when.astimezone(tz),
        {"temperature": celsius, "time_uncertain": when < EARLIEST_VALID},
    )


def parse_page(data: bytes, tz: Any) -> List[Reading]:
    """Decode a CMD_PAGE reply: page index, count, then 16-byte records."""
    count = data[1] if len(data) > 1 else 0
    readings = []
    for i in range(count):
        rec = data[2 + i * RECORD_SIZE : 2 + (i + 1) * RECORD_SIZE]
        if len(rec) == RECORD_SIZE and (r := parse_record(rec, tz)) is not None:
            readings.append(r)
    return readings


async def history(session: IHealthSession) -> List[Reading]:
    """Read every page of stored records until an empty one. Nothing is deleted."""
    readings: List[Reading] = []
    for page in range(MAX_PAGES):
        data = await session.request(CMD_PAGE, bytes([page]))
        if len(data) < 2 or data[1] == 0:
            return readings
        if data[0] != page:
            raise IHealthError(f"PT3SBT sent page {data[0]}, expected {page}")
        readings += parse_page(data, session.tz)
    return readings


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Read battery, unit and memory, then wait briefly for a live reading."""
    live: List[Reading] = []
    state: Dict[str, Any] = {"done": False, "unit": None}

    async def on_push(cmd: int, data: bytes) -> None:
        if cmd == CMD_LIVE:
            await session.send(CMD_LIVE, b"\0\0")
            if len(data) >= 2 and (c := body_celsius(int.from_bytes(data[0:2], "big"))):
                live.append(
                    Reading(TEMPERATURE, datetime.now(session.tz), {"temperature": c, "time_uncertain": False})
                )
            state["done"] = True
        elif cmd == CMD_UNIT_CHANGED:
            await session.send(CMD_UNIT_CHANGED, b"\0\0")
            state["unit"] = data[0] if data else None

    session.unsolicited = on_push
    battery = (await session.request(CMD_BATTERY))[:1]
    unit = (await session.request(CMD_UNIT))[:1]
    count = (await session.request(CMD_COUNT))[:1]
    stored = await history(session)
    await session.listen(LIVE_SECONDS, lambda: state["done"])
    level = battery[0] if battery else None
    return SyncData(
        readings=dedupe(stored + live),
        battery=level if level is not None and 0 <= level <= 100 else None,
        stored_readings=count[0] if count else None,
        details={"display_unit": {1: "°C", 2: "°F"}.get(state["unit"] or (unit[0] if unit else 0), "unknown")},
    )


MODEL = DeviceModel(
    model="PT3SBT",
    description="Thermometer",
    local_names=("PT3SBT",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(TEMPERATURE,),
    sync=sync,
)
