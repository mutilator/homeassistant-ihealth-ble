"""iHealth HS2S and HS2S Pro body-composition scales.

UNVERIFIED: implemented from the SDK (``Hs2sInsSet``, ``Hs2sProInsSet``, iOS
``HS2S.h``/``HS2SPRO.h`` and library disassembly) only. Nobody has run it
against a real scale yet.

The scales hold up to 8 users, created by the iHealth app and identified by
opaque 16-byte ids, plus "anonymous" measurements that matched no user. Each
sync sends 0x10 (device info; it also sets the clock, which the vendor says to
do on every connection), lists the users (0x20), reads each user's history
(0x31, paged) and the anonymous history (0x34, paged), then listens briefly:
a 0x24 push means a measurement just finished, so everything is read again.
Reading never needs the "specify user" command (0x23), which could overwrite
a stored profile.

Never sent: 0x12 (unit), 0x13/0x15/0x16 (broadcast, Bluetooth icon), 0x14,
0x21/0x22/0x23 (create, delete, specify users), 0x32/0x35 (delete history),
0x43/0x44 (heart-rate mode), 0x60 (factory reset).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..models import WEIGHT, DeviceModel, Reading, SyncData, dedupe
from ..session import IHealthError, IHealthSession

TYPE_BYTE = 0xA9
HS2S_SUFFIX = "424653563232"  # "com.jiuan.BFSV22"
HS2S_PRO_SUFFIX = "485332533032"  # "com.jiuan.HS2S02"
HS2S_KEY = bytes.fromhex("2ee5cf42871cf69bd50104c82b80827a")  # IdentifyIns2.Hs2sKey
HS2S_PRO_KEY = bytes.fromhex("b3c9d23d155fce5e51e7c8a2fed48e89")  # IdentifyIns2.Hs2sProKey

CMD_INFO = 0x10
CMD_USERS = 0x20
CMD_HISTORY = 0x31
CMD_ANONYMOUS = 0x34
HR_FLAG = 0x80  # newer HS2S hardware answers 0x20/0x31/0x34 as 0xA0/0xB1/0xB4
CMD_MEASURED = 0x24  # pushed: an offline measurement just finished
PUSHES = {0x24, 0x41, 0x42, 0x45, 0x47, 0x48, 0x50, 0xC2}  # acknowledged like the SDK

MAX_PAGES = 100
LIVE_SECONDS = 30
EARLIEST_VALID = datetime(2015, 1, 1, tzinfo=timezone.utc)


def _u16(b: bytes) -> int:
    return int.from_bytes(b, "big")


def _text(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0][:16].decode("ascii", "replace")


def parse_info(data: bytes) -> Dict[str, Any]:
    """Decode the 89-byte 0x10 reply."""
    if len(data) < 89:
        return {}
    return {
        "protocol": _text(data[0:16]),
        "model": _text(data[54:70]),
        "firmware": ".".join(chr(b) for b in data[32:35]),
        "hardware": ".".join(chr(b) for b in data[35:38]),
        "users": data[86],
        "display_unit": {1: "kg", 2: "lb", 3: "st"}.get(data[87], "unknown"),
        "battery": data[88],
    }


def parse_users(data: bytes) -> List[bytes]:
    """User ids from the 0x20 reply: count, then 27- or 28-byte entries."""
    count = data[0] if data else 0
    if not count or (len(data) - 1) % count:
        return []
    size = (len(data) - 1) // count
    return [data[1 + i * size : 17 + i * size] for i in range(count) if size >= 16]


def _water_corrected(water_x10: int, bmi: float) -> int:
    """The SDK's body-water correction for HS2S hardware 5.0.0."""
    if bmi <= 18.4:
        return water_x10 + 280
    if bmi <= 24.9:
        return water_x10 + 200
    if 25.0 <= bmi <= 29.9:
        return water_x10 + 50
    return water_x10 - 50


def _reading(
    weight_x100: int, ts: int, right_time: int, user: int, height: int, extra: Dict[str, Any], tz: Any
) -> Optional[Reading]:
    if weight_x100 == 0:
        return None
    when = datetime.fromtimestamp(ts, timezone.utc)
    weight = weight_x100 / 100
    values: Dict[str, Any] = {"weight": weight, "user_slot": user}
    if "bmi" not in extra and extra and height:
        extra["bmi"] = round(weight / (height / 100) ** 2, 1)
    values.update(extra)
    values["time_uncertain"] = not right_time or when < EARLIEST_VALID
    return Reading(WEIGHT, when.astimezone(tz), values)


def parse_classic(rec: bytes, hardware: str, tz: Any) -> Optional[Reading]:
    """25-byte (weight) or 56-byte (body composition) record from older HS2S hardware."""
    extra: Dict[str, Any] = {}
    if rec[0] == 1 and len(rec) >= 56:
        bmi = _u16(rec[42:44]) / 10
        water = _u16(rec[30:32])
        if hardware == "5.0.0":
            water = _water_corrected(water, bmi)
        extra = {
            "body_fat": _u16(rec[25:27]) / 10,
            "muscle_mass": _u16(rec[27:29]) / 10,
            "bone_mass": rec[29] / 10,
            "body_water": water / 10,
            "protein": _u16(rec[32:34]) / 10,
            "visceral_fat": _u16(rec[38:40]) / 10,
            "bmi": bmi,
        }
    return _reading(_u16(rec[1:3]), int.from_bytes(rec[19:23], "big"), rec[23], rec[15], rec[18], extra, tz)


def parse_hr(rec: bytes, tz: Any) -> Optional[Reading]:
    """22-byte (weight) or 35-byte (body composition) record: HS2S Pro and newer HS2S."""
    extra: Dict[str, Any] = {}
    if rec[0] != 0 and len(rec) >= 35:
        extra = {
            "body_fat": _u16(rec[22:24]) / 10,
            "muscle_mass": _u16(rec[24:26]) / 10,
            "bone_mass": rec[26] / 10,
            "body_water": _u16(rec[27:29]) / 10,
            "protein": _u16(rec[29:31]) / 10,
        }
    return _reading(_u16(rec[1:3]), int.from_bytes(rec[15:19], "big"), rec[19], rec[11], rec[14], extra, tz)


def parse_page(data: bytes, hr: bool, hardware: str, tz: Any) -> Tuple[List[Reading], int, bool]:
    """Decode a history page: index echo(2) | count | records | hasMore.

    Returns (readings, records in this page, more pages follow).
    """
    if len(data) < 4:
        return [], 0, False
    count, more = data[2], data[-1]
    body, offset, readings = data[3:-1], 0, []
    for _ in range(count):
        if offset >= len(body):
            break
        if hr:
            size = 22 if body[offset] == 0 else 35
        else:
            size = 56 if body[offset] == 1 else 25
        rec = body[offset : offset + size]
        offset += size
        if len(rec) < size:
            break
        reading = parse_hr(rec, tz) if hr else parse_classic(rec, hardware, tz)
        if reading is not None:
            readings.append(reading)
    if more not in (0, 1):
        raise IHealthError(f"Scale reported an error reading history ({more})")
    return readings, count, more == 1


async def read_pages(
    session: IHealthSession, cmd: int, prefix: bytes, suffix: bytes, pro: bool, hardware: str
) -> List[Reading]:
    """Read one history (a user's, or the anonymous one) page by page."""
    readings: List[Reading] = []
    index = 0
    for _ in range(MAX_PAGES):
        got, data = await session.exchange(
            cmd, prefix + index.to_bytes(2, "big") + suffix, reply={cmd, cmd | HR_FLAG}
        )
        page, count, more = parse_page(data, pro or got == cmd | HR_FLAG, hardware, session.tz)
        readings += page
        index += count
        if not more or not count:
            return readings
    raise IHealthError("Scale history download did not finish")


async def read_all(session: IHealthSession, pro: bool, hardware: str) -> List[Reading]:
    """Every user's history and the anonymous one."""
    users = await session.request(CMD_USERS, reply={CMD_USERS, CMD_USERS | HR_FLAG})
    readings: List[Reading] = []
    for user_id in parse_users(users):
        readings += await read_pages(session, CMD_HISTORY, user_id, b"", pro, hardware)
    # The Android SDK pads the anonymous request with 16 zero bytes.
    readings += await read_pages(session, CMD_ANONYMOUS, b"", bytes(16), pro, hardware)
    return readings


def _make_sync(pro: bool):  # noqa: ANN202 - returns the model's sync coroutine
    async def sync(session: IHealthSession, now: datetime) -> SyncData:
        """Device info (sets the clock), every user's and the anonymous history."""
        state = {"measured": False}

        async def on_push(cmd: int, data: bytes) -> None:
            if cmd in PUSHES:
                await session.send(cmd, b"\0\0")
            if cmd == CMD_MEASURED:
                state["measured"] = True

        session.unsolicited = on_push
        info = parse_info(await session.request(CMD_INFO, int(now.timestamp()).to_bytes(4, "big")))
        hardware = info.get("hardware", "")
        readings = await read_all(session, pro, hardware)
        await session.listen(LIVE_SECONDS, lambda: state["measured"])
        if state["measured"]:
            readings += await read_all(session, pro, hardware)
        readings = dedupe(readings)
        battery = info.get("battery")
        return SyncData(
            readings=readings,
            battery=battery if battery is not None and 0 < battery <= 100 else None,
            stored_readings=len(readings),
            details=info,
        )

    return sync


HS2S_MODEL = DeviceModel(
    model="HS2S",
    description="Body-composition scale",
    local_names=("HS2S",),
    service_suffix=HS2S_SUFFIX,
    type_byte=TYPE_BYTE,
    key=HS2S_KEY,
    kinds=(WEIGHT,),
    sync=_make_sync(pro=False),
)

HS2S_PRO_MODEL = DeviceModel(
    model="HS2S Pro",
    description="Body-composition scale",
    local_names=("HS2S Pro",),
    service_suffix=HS2S_PRO_SUFFIX,
    type_byte=TYPE_BYTE,
    key=HS2S_PRO_KEY,
    kinds=(WEIGHT,),
    sync=_make_sync(pro=True),
)
