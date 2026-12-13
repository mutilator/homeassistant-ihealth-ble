"""Fixtures for iHealth Bluetooth tests.

The fixed protocol frames below (handshake success, clock, battery, count and
function-info replies, and the command frames in test_protocol.py) are byte for
byte what a real KN-550BT (firmware 3.0.8) sent. The handshake is simulated with
a made-up device id, and the stored readings are made up but use the real
record layout. The address is fictional.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Generator
from datetime import datetime
import time
from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import (
    generate_advertisement_data,
    generate_ble_device,
    inject_bluetooth_service_info_bleak,
)

from custom_components.ihealth_ble.const import CONF_MODEL, DOMAIN
from custom_components.ihealth_ble.devices import kn550bt
from custom_components.ihealth_ble.transport import (
    FIRMWARE_UUID,
    HARDWARE_UUID,
    MODEL_UUID,
    PROTOCOL_UUID,
    service_uuid,
    xxtea_encrypt,
)

ADDRESS = "11:22:33:44:55:66"
TITLE = "KN-550BT 5566"

h = bytes.fromhex

# --- replies captured from a real monitor (no personal data in them) ---
FUNCTION_INFO_REPLY = h("5512016300000000030000")
CLOCK_REPLY = h("1a0c0d10020900")  # 2026-12-13 16:02:09
BATTERY_UNSUPPORTED = h("ff0000")


def response_frame(cmd: int, data: bytes = b"", seq: int = 1, type_byte: int = 0xA1) -> bytes:
    """Build a device-to-host frame: A0 | len | 00 | seq | type | cmd | data | cks."""
    body = bytes([0xA0, len(data) + 4, 0, seq & 0xFF, type_byte, cmd]) + data
    return body + bytes([sum(body[2:]) & 0xFF])


def record(when: datetime, sys: int, dia: int, pulse: int, flags: int = 0) -> bytes:
    """One stored reading in the BPAV21 layout."""
    return bytes(
        [when.year - 2000, when.month, when.day, when.hour, when.minute, when.second,
         sys - dia, dia, pulse, 0, flags]
    )


# Made-up history, as two download chunks. Latest: 2026-01-21 07:30:15,
# 126/82, pulse 74, irregular heartbeat.
READING_1 = record(datetime(2026, 1, 20, 8, 0, 0), 118, 76, 68)
READING_2 = record(datetime(2026, 1, 20, 20, 15, 30), 122, 80, 71, flags=0x10)
READING_3 = record(datetime(2026, 1, 21, 7, 30, 15), 126, 82, 74, flags=0x80)
HISTORY_CHUNKS = [b"\x01\x01" + READING_1 + READING_2, b"\x01\x00" + READING_3]

DEVICE_ID = h("112233445566") + bytes(10)
R2 = bytes(range(0x30, 0x40))


class FakeDevice:
    """A bleak-like client that runs the real iHealth handshake.

    Subclasses answer the model's own commands in `answer`.
    """

    type_byte = 0
    key = b""
    model_name = ""
    protocol = b""

    def __init__(self) -> None:
        """Start with real-looking Device Information."""
        self.dis: dict[str, bytes] = {
            MODEL_UUID: self.model_name.encode() + bytes(7),
            FIRMWARE_UUID: b"308",
            HARDWARE_UUID: b"300",
            PROTOCOL_UUID: self.protocol,
        }
        # Misbehaviour switches.
        self.reject_handshake = False
        self.fake_proof = False
        self.silent: set[int] = set()
        self.errors: dict[int, int] = {}
        self.error_cmd = 0x38
        # What happened.
        self.writes: list[bytes] = []
        self.commands: list[tuple[int, bytes]] = []
        self.disconnected = False
        self._rx = bytearray()
        self._callback: Callable[[Any, bytearray], None] | None = None
        self._session_key = xxtea_encrypt(DEVICE_ID, self.key)

    @property
    def command_ids(self) -> list[int]:
        """Command bytes of every command received, in order."""
        return [cmd for cmd, _ in self.commands]

    async def start_notify(self, _uuid: Any, callback: Any) -> None:
        """Subscribe."""
        self._callback = callback

    async def read_gatt_char(self, uuid: Any) -> bytearray:
        """Read a Device Information characteristic."""
        return bytearray(self.dis[uuid])

    async def disconnect(self) -> None:
        """Disconnect."""
        self.disconnected = True

    def push(self, cmd: int, data: bytes, seq: int = 0) -> None:
        """Send an unsolicited message, as a device does with live results."""
        out = response_frame(cmd, data, seq, self.type_byte)
        loop = asyncio.get_running_loop()
        # Notifications carry at most 20 bytes at the default MTU.
        for i in range(0, len(out), 20):
            loop.call_soon(self._callback, None, bytearray(out[i : i + 20]))

    async def write_gatt_char(self, _uuid: Any, data: bytes, response: bool | None = None) -> None:
        """Collect pieces of a command frame and answer complete commands."""
        assert response is False, "iHealth devices are written without response"
        assert len(data) <= 20, "writes must fit a 23-byte MTU"
        self.writes.append(bytes(data))
        self._rx.extend(data)
        if len(self._rx) < 2 or len(self._rx) < self._rx[1] + 3:
            return
        frame, self._rx = bytes(self._rx), bytearray()
        assert frame[0] == 0xB0 and frame[4] == self.type_byte
        assert frame[-1] == sum(frame[2:-1]) & 0xFF, "bad checksum"
        cmd, payload, seq = frame[5], frame[6:-1], frame[3]
        self.commands.append((cmd, payload))
        if cmd in self.silent:
            return
        if cmd in self.errors:
            self.push(self.error_cmd, bytes([self.errors[cmd]]), seq)
            return
        for reply in self._handshake(cmd, payload) or self.answer(cmd, payload) or []:
            self.push(reply[0], reply[1], seq)

    def _handshake(self, cmd: int, payload: bytes) -> list[tuple[int, bytes]] | None:
        if cmd == 0xFA:
            proof = bytes(20) if self.fake_proof else xxtea_encrypt(payload, self._session_key)
            return [(0xFB, R2 + proof + DEVICE_ID)]
        if cmd == 0xFC:
            ok = payload == xxtea_encrypt(R2, self._session_key) and not self.reject_handshake
            return [((0xFD if ok else 0xFE), b"")]
        return None

    def answer(self, cmd: int, payload: bytes) -> list[tuple[int, bytes]] | None:
        """Replies to a model command: a list of (cmd, payload)."""
        return None


class FakeMonitor(FakeDevice):
    """A KN-550BT blood pressure monitor."""

    type_byte = 0xA1
    key = kn550bt.KEY
    model_name = "KN-550BT"
    protocol = b"com.jiuan.BPAV21"

    def __init__(self) -> None:
        """Start with the made-up history and the real firmware's answers."""
        super().__init__()
        self.history_chunks: list[bytes] = list(HISTORY_CHUNKS)
        self.battery_reply = BATTERY_UNSUPPORTED

    def answer(self, cmd: int, payload: bytes) -> list[tuple[int, bytes]] | None:
        """Answer like firmware 3.0.8."""
        if cmd == 0x21:
            return [(0x21, FUNCTION_INFO_REPLY)]
        if cmd == 0x62:
            return [(0x62, CLOCK_REPLY)]
        if cmd == 0x20:
            return [(0x20, self.battery_reply)]
        if cmd == 0x40:
            count = sum((len(c) - 2) // 11 for c in self.history_chunks)
            return [(0x40, bytes([1, count, 0, 0]))]
        if cmd == 0x4A:
            return [(0x4A, self.history_chunks.pop(0) if self.history_chunks else b"\x01\x00")]
        return None


def service_info(
    address: str = ADDRESS,
    name: str = "KN-550BT",
    uuids: list[str] | None = None,
) -> BluetoothServiceInfoBleak:
    """A KN-550BT advertisement as seen now."""
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        device=generate_ble_device(address=address, name=name),
        rssi=-70,
        manufacturer_data={},
        service_data={},
        service_uuids=[service_uuid(kn550bt.SERVICE_SUFFIX)] if uuids is None else uuids,
        source="local",
        advertisement=generate_advertisement_data(local_name=name),
        connectable=True,
        time=time.monotonic(),
        tx_power=-127,
    )


async def setup_and_poll(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Set the entry up and let one advertisement trigger a sync."""
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    inject_bluetooth_service_info_bleak(hass, service_info())
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
async def eastern_time(hass: HomeAssistant) -> None:
    """Run in a fixed time zone (US Eastern)."""
    await hass.config.async_set_time_zone("America/New_York")


@pytest.fixture
def fake_monitor() -> FakeMonitor:
    """A fresh fake monitor."""
    return FakeMonitor()


@pytest.fixture
def mock_connect(fake_monitor: FakeMonitor) -> Generator[Any]:
    """Make the coordinator connect to the fake monitor."""
    with patch(
        "custom_components.ihealth_ble.coordinator.establish_connection",
        return_value=fake_monitor,
    ) as mock:
        yield mock


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry for the monitor."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ADDRESS,
        title=TITLE,
        data={CONF_ADDRESS: ADDRESS, CONF_MODEL: "KN-550BT"},
    )
    entry.add_to_hass(hass)
    return entry
