"""Tests for setup, syncing, persistence and events."""

from __future__ import annotations

from datetime import timedelta
import json
from typing import Any

from bleak.exc import BleakError
import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_ADDRESS, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.ihealth_ble import session as session_mod
from custom_components.ihealth_ble.const import CONF_MODEL, DOMAIN
from custom_components.ihealth_ble.devices import kn550bt
from custom_components.ihealth_ble.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    ADDRESS,
    READING_1,
    TITLE,
    FakeMonitor,
    record,
    service_info,
    setup_and_poll,
)

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "eastern_time")

PREFIX = "sensor.kn_550bt_5566"


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait the real 5 s for replies that never come."""
    monkeypatch.setattr(session_mod, "REPLY_TIMEOUT", 0.2)
    monkeypatch.setattr(kn550bt, "BATTERY_TIMEOUT", 0.2)


def state(hass: HomeAssistant, key: str) -> str:
    st = hass.states.get(f"{PREFIX}_{key}")
    assert st is not None, f"{PREFIX}_{key} missing"
    return st.state


def collect_events(hass: HomeAssistant) -> list[Event]:
    events: list[Event] = []

    @callback
    def _listener(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen("ihealth_ble_blood_pressure", _listener)
    return events


def stored_state(hass_storage: dict[str, Any], entry: MockConfigEntry, **data: Any) -> None:
    """Pretend a previous run already synced."""
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}",
        "data": data,
    }


async def test_sync_fills_sensors(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_monitor: FakeMonitor,
    mock_connect: Any,
) -> None:
    """An advertisement triggers a sync: handshake, clock, history, battery, disconnect."""
    await setup_and_poll(hass, config_entry)

    assert config_entry.state is ConfigEntryState.LOADED
    assert fake_monitor.command_ids == [0xFA, 0xFC, 0x21, 0x40, 0x4A, 0x4A, 0x20]
    assert 0x47 not in fake_monitor.command_ids, "history must never be erased"
    assert fake_monitor.disconnected

    # Latest made-up reading: 2026-01-21 07:30:15 EST, 126/82, pulse 74, irregular.
    assert state(hass, "systolic") == "126"
    assert state(hass, "diastolic") == "82"
    assert state(hass, "pulse") == "74"
    assert state(hass, "last_measurement") == "2026-01-21T12:30:15+00:00"
    attrs = hass.states.get(f"{PREFIX}_last_measurement").attributes
    assert attrs["irregular_heartbeat"] is True
    assert attrs["body_movement"] is False
    assert attrs["time_uncertain"] is False
    assert state(hass, "stored_readings") == "3"
    assert state(hass, "last_sync") != STATE_UNKNOWN

    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), config_entry.entry_id)
    assert (dr.CONNECTION_BLUETOOTH, ADDRESS.lower()) in device.connections
    assert (device.sw_version, device.hw_version) == ("3.0.8", "3.0.0")


async def test_battery_sensor_disabled_by_default(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_connect: Any
) -> None:
    """Firmware 3.0.8 has no battery gauge, so the sensor starts disabled."""
    await setup_and_poll(hass, config_entry)
    entry = er.async_get(hass).async_get(f"{PREFIX}_battery")
    assert entry is not None and entry.disabled


async def test_sensors_unknown_not_unavailable_before_sync(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_connect: Any
) -> None:
    """A sleeping monitor is normal: sensors are unknown, not unavailable."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "systolic") == STATE_UNKNOWN


async def test_first_sync_fires_no_events(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_connect: Any
) -> None:
    """Stored history does not flood automations on the first sync."""
    events = collect_events(hass)
    await setup_and_poll(hass, config_entry)
    await hass.async_block_till_done()
    assert events == []


async def test_new_readings_fire_events(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_connect: Any,
    hass_storage: dict[str, Any],
) -> None:
    """After the first sync, each reading newer than the last known one fires once."""
    stored_state(
        hass_storage,
        config_entry,
        history_seen=True,
        latest={
            "blood_pressure": {
                "kind": "blood_pressure",
                "time": "2026-01-20T08:00:00-05:00",
                "values": {"systolic": 118, "diastolic": 76, "pulse": 68},
            }
        },
    )
    events = collect_events(hass)
    await setup_and_poll(hass, config_entry)
    await hass.async_block_till_done()

    assert [e.data["systolic"] for e in events] == [122, 126]
    data = events[-1].data
    assert (data["diastolic"], data["pulse"]) == (82, 74)
    assert data["measured_at"] == "2026-01-21T07:30:15-05:00"
    assert data["irregular_heartbeat"] is True
    assert data["device_id"] is not None
    assert data["model"] == "KN-550BT"


async def test_readings_persist_across_reload(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_connect: Any,
    hass_storage: dict[str, Any],
) -> None:
    """The latest reading comes back from storage without reaching the monitor."""
    await setup_and_poll(hass, config_entry)
    assert f"{DOMAIN}.{config_entry.entry_id}" in hass_storage

    mock_connect.side_effect = BleakError("asleep")
    assert await hass.config_entries.async_reload(config_entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "systolic") == "126"
    assert state(hass, "stored_readings") == "3"


async def test_sync_failure_is_contained(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_connect: Any
) -> None:
    """A failed connection leaves the entry loaded and readings unknown."""
    mock_connect.side_effect = BleakError("connection aborted")
    await setup_and_poll(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    assert config_entry.runtime_data.last_poll_successful is False
    assert state(hass, "systolic") == STATE_UNKNOWN


async def test_handshake_failure_is_contained(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_monitor: FakeMonitor,
    mock_connect: Any,
) -> None:
    """A rejected handshake is a failed sync, and the link is still closed."""
    fake_monitor.reject_handshake = True
    await setup_and_poll(hass, config_entry)
    assert config_entry.runtime_data.last_poll_successful is False
    assert fake_monitor.disconnected


async def test_unsupported_protocol(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_monitor: FakeMonitor,
    mock_connect: Any,
) -> None:
    """A device reporting another protocol is not talked to."""
    fake_monitor.dis["0000ff01-0000-1000-8000-00805f9b34fb"] = b"com.jiuan.BPAV10"
    await setup_and_poll(hass, config_entry)
    assert config_entry.runtime_data.last_poll_successful is False
    assert fake_monitor.commands == []


async def test_wrong_model_is_corrected(
    hass: HomeAssistant,
    fake_monitor: FakeMonitor,
    mock_connect: Any,
) -> None:
    """The user's case: a KN-550BT set up as a BG5S fixes itself on its first wake."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title="BG5S 5566",
        data={CONF_ADDRESS: ADDRESS, CONF_MODEL: "BG5S"},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    registry = er.async_get(hass)
    assert registry.async_get("sensor.bg5s_5566_glucose") is not None

    # The monitor wakes up and advertises (without its name).
    inject_bluetooth_service_info_bleak(hass, service_info(name=ADDRESS))
    await hass.async_block_till_done(wait_background_tasks=True)

    # No BG5S command (type byte 0xA2) ever reached the monitor: the BG5S pass
    # stopped after Device Information, and the reloaded entry synced as a KN-550BT.
    assert entry.data[CONF_MODEL] == "KN-550BT"
    assert {w[4] for w in fake_monitor.writes if w[0] == 0xB0} == {0xA1}
    assert entry.title == "KN-550BT 5566"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.model.model == "KN-550BT"
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert (device.model, device.name) == ("KN-550BT", "KN-550BT 5566")
    # The glucose sensor is gone; blood pressure sensors exist.
    assert registry.async_get("sensor.bg5s_5566_glucose") is None
    keys = {e.unique_id.removeprefix(f"{ADDRESS}_") for e in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert {"systolic", "diastolic", "pulse"} <= keys and "glucose" not in keys

    # The reloaded entry synced as a KN-550BT while the monitor was still awake.
    assert fake_monitor.command_ids[:3] == [0xFA, 0xFC, 0x21]
    assert hass.states.get("sensor.kn_550bt_5566_systolic").state == "126"
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_future_readings_ignored(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    fake_monitor: FakeMonitor,
    mock_connect: Any,
) -> None:
    """A reading from a clock that runs far ahead does not become "latest"."""
    future = record((dt_util.now() + timedelta(days=2)).replace(tzinfo=None), 180, 110, 90)
    fake_monitor.history_chunks = [b"\x01\x00" + READING_1 + future]
    await setup_and_poll(hass, config_entry)
    assert state(hass, "systolic") == "118"
    assert state(hass, "stored_readings") == "2"


async def test_unload_and_remove(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_connect: Any,
    hass_storage: dict[str, Any],
) -> None:
    """Unloading works and removing the entry deletes its saved state."""
    await setup_and_poll(hass, config_entry)
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
    await hass.config_entries.async_remove(config_entry.entry_id)
    await hass.async_block_till_done()
    assert f"{DOMAIN}.{config_entry.entry_id}" not in hass_storage


async def test_diagnostics(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_connect: Any
) -> None:
    """Diagnostics say whether syncing works, without health data or the address."""
    await setup_and_poll(hass, config_entry)
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["last_poll_successful"] is True
    assert diag["model"] == "KN-550BT"
    assert diag["verified_model"] is True
    assert diag["data"]["firmware"] == "3.0.8"
    assert diag["data"]["stored_readings"] == 3
    assert diag["data"]["last_measured"] == {"blood_pressure": "2026-01-21T07:30:15-05:00"}
    assert set(diag) == {"model", "verified_model", "advertising", "last_poll_successful", "data"}
    assert set(diag["data"]) == {
        "last_measured", "stored_readings", "battery", "last_sync", "firmware", "hardware"
    }
    dumped = json.dumps(diag)
    for leak in ("systolic", "diastolic", "pulse", "irregular", TITLE, ADDRESS):
        assert leak not in dumped, leak
