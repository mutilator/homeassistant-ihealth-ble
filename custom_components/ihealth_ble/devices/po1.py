"""iHealth PO1 fingertip pulse oximeter.

UNVERIFIED: implemented from the SDK (``Po1Prot``, ``Po1Control``, iOS library)
only. Nobody has run it against a real oximeter yet.

The PO1 stores nothing. While a finger is in it streams live values (0xE0)
to an authenticated host, unasked and unacknowledged. A sync reads the battery,
then collects samples until SpO2 and pulse settle, and records their median.

Never sent: 0xE1 (buzzer on/off), 0xE3 (unknown).
"""

from __future__ import annotations

from datetime import datetime
from statistics import median
from typing import List, Optional, Tuple

from ..models import SPO2, DeviceModel, Reading, SyncData
from ..session import IHealthSession

TYPE_BYTE = 0xAC
SERVICE_SUFFIX = "504f31000000"  # "com.jiuan.PO1"
KEY = bytes.fromhex("cd1f6f59c48b37f7186e59fbd199dde9")  # IdentifyIns2.PO1Key

CMD_LIVE = 0xE0  # pushed
CMD_BATTERY = 0xE2

LIVE_SECONDS = 60
# A reading is taken once this many consecutive samples agree this closely.
STABLE_SAMPLES = 5
STABLE_SPO2_SPAN = 1
STABLE_PULSE_SPAN = 5

Sample = Tuple[datetime, int, int, float]


def parse_sample(data: bytes, when: datetime) -> Optional[Sample]:
    """Decode one 0xE0 payload: SpO2 %, pulse bpm, strength, PI x10, 5 wave samples."""
    if len(data) < 4:
        return None
    spo2, pulse = data[0], data[1]
    if spo2 in (0, 0x7F) or pulse in (0, 0xFF):
        return None  # no finger / not yet measured
    # Both SDKs report 100 % as 99 %.
    return when, min(spo2, 99), pulse, data[3] / 10


def stable(samples: List[Sample]) -> bool:
    """The last STABLE_SAMPLES samples agree."""
    if len(samples) < STABLE_SAMPLES:
        return False
    tail = samples[-STABLE_SAMPLES:]
    spo2 = [s[1] for s in tail]
    pulse = [s[2] for s in tail]
    return max(spo2) - min(spo2) <= STABLE_SPO2_SPAN and max(pulse) - min(pulse) <= STABLE_PULSE_SPAN


def summarise(samples: List[Sample]) -> Optional[Reading]:
    """The median of the last few samples, timed at the last one."""
    if len(samples) < 3:
        return None
    tail = samples[-STABLE_SAMPLES:]
    return Reading(
        SPO2,
        tail[-1][0],
        {
            "spo2": int(median(s[1] for s in tail)),
            "pulse": int(median(s[2] for s in tail)),
            "perfusion_index": round(median(s[3] for s in tail), 1),
        },
    )


async def sync(session: IHealthSession, now: datetime) -> SyncData:
    """Read the battery, then wait for the live values to settle."""
    samples: List[Sample] = []

    async def on_push(cmd: int, data: bytes) -> None:
        if cmd == CMD_LIVE and (s := parse_sample(data, datetime.now(session.tz))):
            samples.append(s)

    session.unsolicited = on_push
    battery = await session.request(CMD_BATTERY)
    await session.listen(LIVE_SECONDS, lambda: stable(samples))
    reading = summarise(samples)
    level = battery[0] if battery else None
    return SyncData(
        readings=[reading] if reading else [],
        battery=level if level is not None and 0 <= level <= 100 else None,
        details={"samples": len(samples)},
    )


MODEL = DeviceModel(
    model="PO1",
    description="Pulse oximeter",
    # "Pulse Oximeter" names a PO3 in the SDK, so match on the service only.
    local_names=("PO1",),
    service_suffix=SERVICE_SUFFIX,
    type_byte=TYPE_BYTE,
    key=KEY,
    kinds=(SPO2,),
    sync=sync,
    has_memory_count=False,
)
