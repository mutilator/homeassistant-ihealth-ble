"""Tests for the KN-550BT blood pressure monitor (verified on real hardware)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from custom_components.ihealth_ble import session as session_mod
from custom_components.ihealth_ble.devices import kn550bt
from custom_components.ihealth_ble.session import IHealthSession
from custom_components.ihealth_ble.transport import build_command

from .conftest import FUNCTION_INFO_REPLY, HISTORY_CHUNKS, FakeMonitor, h

TZ = ZoneInfo("America/New_York")


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait the real 5 s for replies that never come."""
    monkeypatch.setattr(session_mod, "REPLY_TIMEOUT", 0.2)
    monkeypatch.setattr(kn550bt, "BATTERY_TIMEOUT", 0.2)


async def started(device: FakeMonitor) -> IHealthSession:
    session = IHealthSession(device, kn550bt.MODEL, TZ)
    await session.start()
    return session


def test_clock_frame_matches_capture() -> None:
    """2026-12-13 15:42:35 sent with the function-info query, as captured."""
    now = datetime(2026, 12, 13, 15, 42, 35, tzinfo=TZ)
    payload = kn550bt.function_info_payload(now)
    assert build_command(0xA1, 0x21, payload, seq=7) == h("b00a0007a1211a0c0d0f2a2358")


def test_function_info_from_capture() -> None:
    """The real monitor reports 99 slots, mmHg, backlight and clock on."""
    info = kn550bt.parse_function_info(FUNCTION_INFO_REPLY)
    assert (info.max_memory, info.memory_groups) == (99, 1)
    assert info.unit_mmhg and info.backlight_on and info.clock_on


def test_parse_time() -> None:
    """The clock reply is local wall-clock time."""
    assert kn550bt.parse_time(h("1a0c0d10020900"), TZ) == datetime(2026, 12, 13, 16, 2, 9, tzinfo=TZ)
    assert kn550bt.parse_time(h("1a0d0d"), TZ) is None
    assert kn550bt.parse_time(h("1a0d0d10020900"), TZ) is None  # month 13


def test_history_helpers() -> None:
    """Count and chunk replies decode as in the SDK."""
    assert kn550bt.history_count(h("01020000")) == 2
    assert kn550bt.history_count(b"") == 0
    records, more = kn550bt.history_chunk(HISTORY_CHUNKS[0])
    assert more and len(records) == 22
    assert kn550bt.history_chunk(HISTORY_CHUNKS[1])[1] is False


def test_parse_records() -> None:
    """Records decode, with systolic = diastolic + difference, and flags."""
    raw = b"".join(kn550bt.history_chunk(c)[0] for c in HISTORY_CHUNKS)
    readings = kn550bt.parse_records(raw + raw[:11], TZ)  # duplicates collapse
    assert len(readings) == 3
    first, second, last = readings
    assert first.kind == "blood_pressure"
    assert first.time == datetime(2026, 1, 20, 8, 0, 0, tzinfo=TZ)
    assert first.values == {
        "systolic": 118,
        "diastolic": 76,
        "pulse": 68,
        "irregular_heartbeat": False,
        "body_movement": False,
        "time_uncertain": False,
    }
    assert second.values["body_movement"]
    assert last.values["irregular_heartbeat"]
    assert (last.values["systolic"], last.values["diastolic"]) == (126, 82)


def test_parse_records_skips_invalid_dates_and_flags_time() -> None:
    """A record with an impossible date is skipped; bit 0 marks an unreliable time."""
    bad = bytes([26, 2, 30, 8, 0, 0, 40, 80, 70, 0, 0])
    flagged = bytes([26, 2, 3, 8, 0, 0, 40, 80, 70, 0, 0x01])
    (reading,) = kn550bt.parse_records(bad + flagged, TZ)
    assert reading.values["time_uncertain"]


async def test_sync() -> None:
    """A sync sets the clock, counts, downloads in chunks, reads the battery."""
    device = FakeMonitor()
    session = await started(device)
    result = await kn550bt.sync(session, datetime(2026, 12, 13, 15, 42, 35, tzinfo=TZ))
    assert device.command_ids == [0xFA, 0xFC, 0x21, 0x40, 0x4A, 0x4A, 0x20]
    assert device.commands[2] == (0x21, h("1a0c0d0f2a23"))
    assert [r.values["systolic"] for r in result.readings] == [118, 122, 126]
    assert result.stored_readings == 3
    assert result.battery is None  # 0xFF: no gauge on 3.0.8
    assert result.details["function_info"]["max_memory"] == 99
    assert 0x47 not in device.command_ids, "history must never be erased"


async def test_empty_history_and_battery() -> None:
    """Nothing stored means no download; a real battery level is passed through."""
    device = FakeMonitor()
    device.history_chunks = []
    device.battery_reply = h("4b0000")
    session = await started(device)
    assert await kn550bt.history(session) == []
    assert 0x4A not in device.command_ids
    assert await kn550bt.battery(session) == 75
    device.silent.add(0x20)
    assert await kn550bt.battery(session) is None


async def test_get_time() -> None:
    """The clock can be read back."""
    session = await started(FakeMonitor())
    assert await kn550bt.get_time(session) == datetime(2026, 12, 13, 16, 2, 9, tzinfo=TZ)
