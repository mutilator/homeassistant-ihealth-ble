"""Tests for the models implemented from the SDK alone (no hardware verification).

Each fake device runs the real handshake with its model's key and answers as
its spec says. The tests pin down the exact command sequence, the decoded
readings, and that no forbidden command (delete, settings, OTA) is ever sent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from custom_components.ihealth_ble import session as session_mod
from custom_components.ihealth_ble.devices import bg1a, bg1s, bg5s, kd723, po1, pt3sbt
from custom_components.ihealth_ble.models import DeviceModel, SyncData
from custom_components.ihealth_ble.session import IHealthSession

from .conftest import FakeDevice, h

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 13, 15, 0, 0, tzinfo=TZ)


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait the real timeouts and listening windows."""
    monkeypatch.setattr(session_mod, "REPLY_TIMEOUT", 0.3)
    for mod, names in (
        (bg1a, ("LIVE_SECONDS", "IDLE_SECONDS", "HISTORY_QUIET", "HISTORY_FIRST")),
        (bg1s, ("LIVE_SECONDS",)),
        (bg5s, ("LIVE_SECONDS", "IDLE_SECONDS")),
        (pt3sbt, ("LIVE_SECONDS",)),
        (po1, ("LIVE_SECONDS",)),
    ):
        for name in names:
            monkeypatch.setattr(mod, name, 0.3)


async def run_sync(device: FakeDevice, model: DeviceModel) -> SyncData:
    session = IHealthSession(device, model, TZ)
    await session.start()
    return await model.sync(session, NOW)


def make(model: DeviceModel, answer: Any, protocol: bytes = b"") -> FakeDevice:
    """A fake of `model` whose command answers come from `answer(device, cmd, payload)`."""

    class Fake(FakeDevice):
        type_byte = model.type_byte
        key = model.key
        model_name = model.model

        def answer(self, cmd: int, payload: bytes) -> Any:
            return answer(self, cmd, payload)

    Fake.protocol = protocol
    return Fake()


def forbidden(device: FakeDevice, cmds: set[int]) -> None:
    sent = set(device.command_ids) & cmds
    assert not sent, f"forbidden commands sent: {[hex(c) for c in sent]}"


# ---------- BG1A ----------

BG1A_LOG = h("01000BB800FA000004B00000000A000000140000001E000000280000000005" "0010")
BG1A_INFO = (
    h("0E0101010101" "32B11408" "313030313030")
    + b"com.jiuan.BGV44\0"
    + b"BG1A".ljust(16, b"\0")
    + b"100300"
    + b"iHealth".ljust(16, b"\0")
    + b"BG1A 11070".ljust(16, b"\0")
    + b"112233445566".ljust(16, b"\0")
)


def bg1a_answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
    if cmd == 0xA0:  # the meter reports the inserted strip as soon as it's connected
        return [(0xA2, h("000001")), (0xA0, BG1A_INFO)]
    if cmd == 0xA5:  # one stored result: 2026-12-13 08:30:00 local, 120 mg/dL
        return [(0xA5, h("01") + h("0032B1140800000078") + BG1A_LOG)]
    if cmd == 0xA4:  # clock set; then the user applies blood
        return [(0xA4, b""), (0xA2, h("06")), (0xA3, h("00000096") + BG1A_LOG)]
    return None


async def test_bg1a_sync() -> None:
    """Stored and live results, the clock set, every push acknowledged."""
    device = make(bg1a.MODEL, bg1a_answer)
    result = await run_sync(device, bg1a.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0xA0, 0xA2, 0xA5, 0xA4, 0xA2, 0xA3]
    assert device.commands[5] == (0xA4, h("32B16F70"))  # 2026-12-13 15:00:00 local
    assert [r.values["glucose"] for r in result.readings] == [120, 150]
    assert result.readings[0].time == datetime(2026, 12, 13, 8, 30, tzinfo=TZ)
    assert result.details["info"]["firmware"] == "1.0.0"
    forbidden(device, {0xA6, 0xC1, 0xAA, 0xA8})


def test_bg1a_filters_control_solution_and_errors() -> None:
    """Control solution, other strips, errors and sentinel values aren't glucose."""
    ctl_log = bytearray(BG1A_LOG)
    ctl_log[27] = 1
    uric_log = bytearray(BG1A_LOG)
    uric_log[0] = 2
    when = datetime(2026, 1, 1, tzinfo=TZ)
    assert bg1a.parse_live_result(h("00000078") + BG1A_LOG, when) is not None
    assert bg1a.parse_live_result(h("00010078") + BG1A_LOG, when) is None  # CTL mode
    assert bg1a.parse_live_result(h("00000078") + bytes(ctl_log), when) is None
    assert bg1a.parse_live_result(h("00000078") + bytes(uric_log), when) is None
    assert bg1a.parse_live_result(h("0C000078") + BG1A_LOG, when) is None  # error 12
    assert bg1a.parse_live_result(h("0000FFFF") + BG1A_LOG, when) is None  # too high


async def test_bg1a_without_strip_disconnects_quickly() -> None:
    """With no strip in, the sync doesn't wait for a live result."""

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0xA0:
            return [(0xA0, BG1A_INFO)]
        if cmd == 0xA5:
            return [(0xA5, h("00"))]
        if cmd == 0xA4:
            return [(0xA4, b"")]
        return None

    device = make(bg1a.MODEL, answer)
    result = await run_sync(device, bg1a.MODEL)
    assert result.readings == []
    assert device.command_ids == [0xFA, 0xFC, 0xA0, 0xA5, 0xA4]


# ---------- BG1S ----------


async def test_bg1s_live_result() -> None:
    """The BG1S is armed for blood and its pushed result captured and acknowledged."""

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0xA0:
            return [(0xA0, h("500301"))]
        if cmd == 0xA1:
            return [(0xA1, h("00")), (0xA4, h("01")), (0xA3, b""), (0xA5, h("000078"))]
        return None

    device = make(bg1s.MODEL, answer)
    result = await run_sync(device, bg1s.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0xA0, 0xA1, 0xA4, 0xA5]
    assert device.commands[3] == (0xA1, h("0000"))  # blood mode
    assert device.commands[4] == (0xA4, h("0100"))  # strip ack echoes the status
    assert [r.values["glucose"] for r in result.readings] == [120]
    assert result.details["battery_raw"] == 0x50
    forbidden(device, {0xA9, 0x10, 0x11})


def test_bg1s_rejects_control_solution_and_out_of_range() -> None:
    """Control solution and values the SDK calls too low/high are dropped."""
    when = datetime(2026, 1, 1, tzinfo=TZ)
    assert bg1s.parse_result(h("01008C"), when) is None
    assert bg1s.parse_result(h("000010"), when) is None
    assert bg1s.parse_result(h("000300"), when) is None


async def test_bg1s_error_ends_the_wait() -> None:
    """An error push (here: blood applied too early) ends the sync without a reading."""

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0xA0:
            return [(0xA0, h("500301"))]
        if cmd == 0xA1:
            return [(0xA1, h("00")), (0xA2, h("07"))]
        return None

    device = make(bg1s.MODEL, answer)
    result = await run_sync(device, bg1s.MODEL)
    assert result.readings == []
    assert result.details["errors"] == ["7: Blood applied before the Bluetooth connection"]
    assert device.command_ids[-1] == 0xA2  # acknowledged


# ---------- BG5S ----------


def bg5s_record(when: datetime, value: int, correctable: bool = False) -> bytes:
    """Encode a 7-byte BG5S record (UTC time, time zone 0)."""
    s = when.second
    return bytes(
        [
            (0 if correctable else 0x80) | (when.year - 2000),
            ((s >> 2) << 4) | when.month,
            when.day,
            when.hour,
            ((s & 3) << 6) | when.minute,
            (value >> 8) & 3,
            value & 0xFF,
        ]
    )


def test_bg5s_record_matches_spec_examples() -> None:
    """The spec's two worked records."""
    clock = datetime(2026, 12, 13, 10, 20, 30, tzinfo=timezone.utc)
    r1 = bg5s.parse_record(h("9AAC0D088F207B"), clock, clock)
    assert (r1.time, r1.values["glucose"]) == (datetime(2026, 12, 13, 8, 15, 42, tzinfo=timezone.utc), 123)
    r2 = bg5s.parse_record(h("1A1C8C13C3A11F"), clock, clock)
    assert (r2.time, r2.values["glucose"]) == (datetime(2026, 12, 12, 19, 3, 7, tzinfo=timezone.utc), 287)
    assert bg5s.parse_record(bg5s_record(clock, 99), clock, clock).time == clock


def test_bg5s_drift_correction() -> None:
    """Correctable records shift by the meter's clock error; others don't."""
    device_clock = datetime(2026, 12, 13, 10, 0, 0, tzinfo=timezone.utc)
    now = device_clock + timedelta(minutes=20)  # the meter runs 20 minutes slow
    taken = device_clock - timedelta(hours=1)
    fixed = bg5s.parse_record(bg5s_record(taken, 100, correctable=True), device_clock, now)
    assert fixed.time == taken + timedelta(minutes=20)
    kept = bg5s.parse_record(bg5s_record(taken, 100), device_clock, now)
    assert kept.time == taken


def test_bg5s_time_payload() -> None:
    """UTC fields and the time-zone byte, as in the spec's examples."""
    berlin = datetime(2026, 12, 13, 11, 20, 30, tzinfo=ZoneInfo("Europe/Berlin"))
    denver = datetime(2026, 12, 13, 3, 20, 30, tzinfo=ZoneInfo("America/Denver"))
    assert bg5s.time_payload(berlin) == h("1a0c0d0a141e04")
    assert bg5s.time_payload(denver) == h("1a0c0d0a141e9c")


async def test_bg5s_sync() -> None:
    """Status, 21 records in two packets, clock, then a live result."""
    base = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)
    records = [bg5s_record(base + timedelta(hours=i), 90 + i) for i in range(21)]
    clock = NOW.astimezone(timezone.utc)
    status = h("55") + bytes(
        [clock.year - 2000, clock.month, clock.day, clock.hour, clock.minute, clock.second]
    ) + h("94" "002a" "0015" "03" "03" "02")  # UTC-5

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0x26:
            return [(0x26, status)]
        if cmd == 0x4B:
            chunk = records[payload[0] * 19 : (payload[0] + 1) * 19]
            return [(0x4B, bytes([len(chunk), payload[0]]) + b"".join(chunk))]
        if cmd == 0x49:
            return [(0x49, b"")]
        if cmd == 0x31:
            return [(0x31, b""), (0x33, b""), (0x34, b""), (0x36, h("007B"))]
        return None

    device = make(bg5s.MODEL, answer, b"com.jiuan.BGV42")
    result = await run_sync(device, bg5s.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0x26, 0x4B, 0x4B, 0x49, 0x31, 0x33, 0x36]
    assert device.commands[6] == (0x31, h("01"))  # blood, never control solution
    assert device.commands[7] == (0x33, b"")  # short acks
    assert len(result.readings) == 22
    assert result.readings[-1].values["glucose"] == 123
    assert (result.battery, result.stored_readings) == (85, 21)
    assert result.details["tz_hours"] == -5.0
    forbidden(device, {0x43, 0x47, 0x23, 0x25, 0xA0, 0xA1, 0xA2})


def test_bg5s_rejects_a_kn550bt() -> None:
    """On the shared service, a KN-550BT's protocol string isn't a BG5S."""
    assert not bg5s.MODEL.accepts_protocol("com.jiuan.BPAV21")
    assert bg5s.MODEL.accepts_protocol("com.jiuan.BGV42")
    assert bg5s.MODEL.accepts_protocol(None)


# ---------- PT3SBT ----------


PT3_RECORD = h("0DC00111011201 0C06F7011A5F5F0C2E".replace(" ", ""))  # 35.20 °C, 2020-09-14


def pt3_answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
    if cmd == 0x01:
        return [(0x01, b"")]
    if cmd == 0x02:
        return [(0x02, h("5A"))]
    if cmd == 0x04:
        return [(0x04, h("01"))]
    if cmd == 0x05:
        return [(0x05, h("01"))]
    if cmd == 0x06 and payload == h("00"):
        return [(0x06, h("0001") + PT3_RECORD)]
    if cmd == 0x06:  # last page; then a measurement is taken while connected
        return [(0x06, payload + h("00")), (0x08, h("0E6A01120113010D067F0119"))]
    return None


async def test_pt3sbt_sync() -> None:
    """Clock first, then battery, unit, count, pages until empty, then a live reading."""
    device = make(pt3sbt.MODEL, pt3_answer)
    result = await run_sync(device, pt3sbt.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0x01, 0x02, 0x04, 0x05, 0x06, 0x06, 0x08]
    assert device.commands[2] == (0x01, int(NOW.timestamp()).to_bytes(4, "big"))
    assert device.commands[-1] == (0x08, h("0000"))
    stored, live = result.readings
    assert stored.values == {"temperature": 35.2, "time_uncertain": False}
    assert stored.time == datetime(2020, 9, 14, 6, 22, 38, tzinfo=timezone.utc)
    assert live.values["temperature"] == 36.9
    assert (result.battery, result.stored_readings) == (90, 1)
    forbidden(device, {0x07, 0x03, 0x09})


def test_pt3sbt_units() -> None:
    """°C and °F raw values both normalise to °C; nonsense is dropped."""
    assert pt3sbt.body_celsius(3650) == 36.5
    assert pt3sbt.body_celsius(9860) == 37.0
    assert pt3sbt.body_celsius(1500) is None
    unset = bytearray(PT3_RECORD)
    unset[12:16] = (1000).to_bytes(4, "big")  # clock never set
    assert pt3sbt.parse_record(bytes(unset), TZ).values["time_uncertain"]


# ---------- KD-723 ----------


# The spec's example (clock 2024-02-29 17:07:02, 24 h display), fictional serial.
KD723_INFO = h(
    "55 51 01 63 00 00 02 00 00 00 00 18 02 1D 11 07 02 00 31 30 30".replace(" ", "")
) + b"com.jiuan.BPV30\0" + b"Push".ljust(16, b"\0") + b"110110" + b"iHealth".ljust(16, b"\0") + (
    b"KD-723 11070".ljust(16, b"\0")
) + b"112233445566".ljust(16, b"\0")


def kd723_answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
    if cmd == 0x24:
        return [(0x24, KD723_INFO)]
    if cmd == 0x40:
        return [(0x40, h("0003"))]
    if cmd == 0x41 and not getattr(device, "sent_first", False):
        device.sent_first = True  # type: ignore[attr-defined]
        return [(0x41, h("0001") + h("1A0C0D081E002D5048000000") + h("1A0C0D14051E32554E008000"))]
    if cmd == 0x41:
        return [(0x41, h("0000") + h("1A0C0D150000284B40001000"))]
    if cmd == 0x23:
        return [(0x23, b"")]
    return None


async def test_kd723_sync() -> None:
    """Info, count, history with continuation, and a clock fix keeping 24 h display."""
    device = make(kd723.MODEL, kd723_answer, b"com.jiuan.BPV30")
    result = await run_sync(device, kd723.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0x24, 0x40, 0x41, 0x41, 0x23]
    assert device.commands[3] == (0x40, h("00"))
    assert device.commands[6] == (0x23, h("1a0c0d0f000000"))  # 15:00:00, 24 h kept
    assert [r.values["systolic"] for r in result.readings] == [125, 135, 115]
    assert result.readings[1].values["irregular_heartbeat"]
    assert result.readings[2].values["body_movement"]
    assert result.stored_readings == 3
    assert result.details["function_info"]["model"] == "KD-723 11070"
    forbidden(device, {0x42, 0x22, 0x31, 0x37, 0x21})


async def test_kd723_clock_left_alone_when_right() -> None:
    """No clock write when the monitor's clock is within tolerance."""
    info = bytearray(KD723_INFO)
    info[11:17] = bytes([26, 12, 13, 15, 0, 30])

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0x24:
            return [(0x24, bytes(info))]
        if cmd == 0x40:
            return [(0x40, h("0000"))]
        return None

    device = make(kd723.MODEL, answer)
    result = await run_sync(device, kd723.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0x24, 0x40]
    assert result.readings == []


# ---------- PO1 ----------


async def test_po1_settles_on_stable_samples() -> None:
    """Invalid samples are skipped and the median of the settled ones recorded."""
    stream = [h("7FFF00000000000000"), h("5F6E283A2A29292928")] + [
        h(f"{spo2:02x}{pulse:02x}28{pi:02x}2A29292928")
        for spo2, pulse, pi in ((97, 72, 58), (98, 71, 60), (98, 72, 59), (97, 73, 58), (98, 72, 61))
    ]

    def answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
        if cmd == 0xE2:
            return [(0xE2, h("50"))] + [(0xE0, s) for s in stream]
        return None

    device = make(po1.MODEL, answer)
    result = await run_sync(device, po1.MODEL)
    assert device.command_ids == [0xFA, 0xFC, 0xE2]  # the stream needs no requests or acks
    (reading,) = result.readings
    assert reading.values == {"spo2": 98, "pulse": 72, "perfusion_index": 5.9}
    assert result.battery == 80
    forbidden(device, {0xE1, 0xE3})


def test_po1_sample_from_spec() -> None:
    """The spec's worked sample: 98 %, 90 bpm, PI 5.8 %; 100 % reads as 99 like the SDK."""
    when = datetime(2026, 1, 1, tzinfo=TZ)
    assert po1.parse_sample(h("625A283A2A29292928"), when) == (when, 98, 90, 5.8)
    assert po1.parse_sample(h("645A283A2A29292928"), when)[1] == 99
    assert po1.parse_sample(h("7FFF00000000000000"), when) is None


# ---------- HS2S / HS2S Pro ----------

from custom_components.ihealth_ble.devices import hs2s  # noqa: E402

USER_A = bytes(range(16))
USER_B = bytes(range(16, 32))
SCALE_INFO = (
    b"com.jiuan.HS2S02".ljust(16, b"\0")
    + b"HS2S Pro".ljust(16, b"\0")
    + b"100"
    + b"700"
    + b"iHealth".ljust(16, b"\0")
    + b"HS2S PRO 11070".ljust(16, b"\0")
    + b"112233445566".ljust(16, b"\0")
    + bytes([2, 1, 64])
)


def pro_record(user: int, weight_x100: int, ts: int, fat_x10: int | None = None) -> bytes:
    """A 22-byte (weight) or 35-byte (body composition) HS2S Pro record."""
    head = bytes([1 if fat_x10 is not None else 0]) + weight_x100.to_bytes(2, "big") + bytes(8)
    head += bytes([user, 1, 36, 176]) + ts.to_bytes(4, "big") + bytes([1, 0, 0])
    if fat_x10 is None:
        return head
    return head + fat_x10.to_bytes(2, "big") + h("0247" "1f" "0228" "00b5") + bytes(4)


def scale_answer(device: FakeDevice, cmd: int, payload: bytes) -> Any:
    if cmd == 0x10:
        return [(0x10, SCALE_INFO)]
    if cmd == 0x20:
        entry = lambda uid: uid + bytes(12)  # noqa: E731 - 28-byte user entries
        return [(0x20, bytes([2]) + entry(USER_A) + entry(USER_B))]
    if cmd == 0x31 and payload[:16] == USER_A:
        index = int.from_bytes(payload[16:18], "big")
        if index == 0:  # two pages for user A
            return [(0x31, h("0000") + bytes([1]) + pro_record(1, 7950, 1765620000, 225) + h("01"))]
        return [(0x31, payload[16:18] + bytes([1]) + pro_record(1, 7900, 1765706400) + h("00"))]
    if cmd == 0x31:
        return [(0x31, h("0000") + bytes([0]) + h("00"))]
    if cmd == 0x34:  # one anonymous weigh-in, then a push: someone just stepped on
        if not getattr(device, "anon_read", False):
            device.anon_read = True  # type: ignore[attr-defined]
            return [(0x34, h("0000") + bytes([1]) + pro_record(0, 6230, 1765540000) + h("00")), (0x24, b"")]
        return [(0x34, h("0000") + bytes([2]) + pro_record(0, 6230, 1765540000)
                 + pro_record(0, 6240, 1765710000) + h("00"))]
    return None


async def test_hs2s_pro_sync() -> None:
    """Clock + info, users paged, anonymous, a re-read after the 'measured' push."""
    device = make(hs2s.HS2S_PRO_MODEL, scale_answer)
    result = await run_sync(device, hs2s.HS2S_PRO_MODEL)
    assert device.command_ids[:9] == [0xFA, 0xFC, 0x10, 0x20, 0x31, 0x31, 0x31, 0x34, 0x24]
    assert device.commands[2] == (0x10, int(NOW.timestamp()).to_bytes(4, "big"))
    assert device.commands[4] == (0x31, USER_A + h("0000"))
    assert device.commands[5] == (0x31, USER_A + h("0001"))  # index += count
    assert device.commands[7] == (0x34, h("0000") + bytes(16))
    assert device.commands[8] == (0x24, h("0000"))  # the push is acknowledged
    assert device.command_ids[9:] == [0x20, 0x31, 0x31, 0x31, 0x34]  # read again
    weights = [r.values["weight"] for r in result.readings]
    assert weights == [62.3, 79.5, 79.0, 62.4]
    first_a = result.readings[1].values
    assert (first_a["body_fat"], first_a["muscle_mass"], first_a["bmi"]) == (22.5, 58.3, 25.7)
    assert first_a["user_slot"] == 1 and result.readings[0].values["user_slot"] == 0
    assert result.battery == 64
    assert result.details["hardware"] == "7.0.0"
    forbidden(device, {0x12, 0x13, 0x14, 0x15, 0x16, 0x21, 0x22, 0x23, 0x32, 0x35, 0x43, 0x44, 0x60})


def test_hs2s_classic_record_and_water_correction() -> None:
    """The spec's classic 56-byte record; hardware 5.0.0 gets the SDK's water correction."""
    page = h(
        "000002"
        "011f0e01f401fe00000000000000000101 24b0693d39200100".replace(" ", "")
        + "00e102471f022800b5014a0000005a015e010102a9007200000072 00b30268".replace(" ", "")
        + "001f4a0000000000000000000000000101 24b0693be7a00100".replace(" ", "")
        + "00"
    )
    readings, count, more = hs2s.parse_page(page, False, "1.0.0", timezone.utc)
    assert (count, more) == (2, False)
    assert readings[0].values["visceral_fat"] == 9.0
    assert readings[0].values["body_water"] == 55.2
    corrected, _, _ = hs2s.parse_page(page, False, "5.0.0", timezone.utc)
    assert corrected[0].values["body_water"] == 55.2 + 5.0  # BMI 25.7: +50 (x10)
    assert readings[1].values == {"weight": 80.1, "user_slot": 1, "time_uncertain": False}


def test_hs2s_page_error_flag() -> None:
    """A hasMore byte other than 0/1 is an error, as in the SDK."""
    with pytest.raises(Exception, match="error"):
        hs2s.parse_page(h("000000" "07"), True, "", timezone.utc)
