"""Tests for the shared transport (framing, XXTEA, handshake) and the session."""

from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from custom_components.ihealth_ble import session as session_mod
from custom_components.ihealth_ble.devices import (
    bg5s,
    candidates,
    from_device_info,
    hs2s,
    identify,
    is_legacy,
    kn550bt,
)
from custom_components.ihealth_ble.session import (
    IHealthAuthError,
    IHealthError,
    IHealthSession,
)
from custom_components.ihealth_ble.transport import (
    FrameAssembler,
    answer_challenge,
    build_command,
    make_challenge,
    notify_uuid,
    service_uuid,
    split_writes,
    version_string,
    write_uuid,
    xxtea_decrypt,
    xxtea_encrypt,
)

from .conftest import DEVICE_ID, R2, FakeMonitor, h, response_frame

TZ = ZoneInfo("America/New_York")
KEY = kn550bt.KEY


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait the real 5 s for replies that never come."""
    monkeypatch.setattr(session_mod, "REPLY_TIMEOUT", 0.2)


def test_uuids_match_the_real_device() -> None:
    """Service and characteristic UUIDs as read from a real KN-550BT."""
    assert service_uuid("646576000000") == "636f6d2e-6a69-7561-6e2e-646576000000"
    assert notify_uuid("646576000000") == "7365642e-6a69-7561-6e2e-646576000000"
    assert write_uuid("646576000000") == "7265632e-6a69-7561-6e2e-646576000000"


def test_command_frames_match_capture() -> None:
    """Frames are byte-identical to what worked on a real KN-550BT."""
    assert build_command(0xA1, 0x62, b"", seq=5) == h("b0040005a16208")
    assert build_command(0xA1, 0x20, b"\0\0\0", seq=0x0B) == h("b007000ba120000000cc")
    assert build_command(0xA1, 0x4A, b"\x01\0\0", seq=0x0D) == h("b007000da14a010000f9")


def test_long_commands_are_split_into_20_byte_writes() -> None:
    """The 18-byte handshake command becomes a 23-byte frame written as 20 + 3."""
    r1 = h("15396e42487e7604795629124959274f")
    frame = build_command(0xA1, 0xFA, r1, seq=1)
    assert frame == h("b0140001a1fa15396e42487e7604795629124959274ffc")
    assert [len(p) for p in split_writes(frame)] == [20, 3]


def test_firmware_upgrade_commands_refused() -> None:
    """The SDK's upgrade pseudo-device (type 0xF0) can't be addressed."""
    with pytest.raises(ValueError):
        build_command(0xF0, 0xD1)


def test_xxtea_matches_sdk() -> None:
    """Vectors produced by the SDK's own XXTEA2 class, compiled from its source."""
    r1 = h("7f00017e0203047d050607087c090a0b")
    vectors = [
        ("00112233445566778899aabbccddeeff", "b574e4a093d501ce337825377cb7f627a006b18c",
         "78eb7a744c09bcf5f691fa360251c2fa9bb28e31"),
        ("0102030405060708090a0b0c0d0e0f10", "d32abb813decfca9a028b6d2cec8293f14ad8ad0",
         "0a808cb4a791fabe86b7e3f3e96474ad980da8a0"),
    ]
    for device_id, session_key, r1_enc in vectors:
        key = xxtea_encrypt(h(device_id), KEY)
        assert key.hex() == session_key
        assert xxtea_encrypt(r1, key).hex() == r1_enc
        assert xxtea_decrypt(h(r1_enc), key) == r1
    assert xxtea_decrypt(bytes(20), KEY) is None


def test_challenge_round_trip() -> None:
    """The handshake answer is the device's R2 encrypted with the session key."""
    r1 = make_challenge(lambda n: bytes(range(0x80, 0x80 + n)))
    # The SDK folds negative bytes to positive ones; 0x80 stays 0x80.
    assert r1[:3] == bytes([0x80, 0x7F, 0x7E])
    key = xxtea_encrypt(DEVICE_ID, KEY)
    challenge = R2 + xxtea_encrypt(r1, key) + DEVICE_ID
    assert answer_challenge(r1, challenge, KEY) == xxtea_encrypt(R2, key)
    with pytest.raises(ValueError):
        answer_challenge(bytes(16), R2 + bytes(20) + DEVICE_ID, KEY)
    with pytest.raises(ValueError):
        answer_challenge(bytes(16), b"short", KEY)


def test_assembler() -> None:
    """Fragments, batches, captured replies and corruption are all handled."""
    a = response_frame(0x40, h("01020000"), seq=9)
    b = response_frame(0xFD, b"", seq=3)
    asm = FrameAssembler()
    assert asm.feed(a[:5]) == []
    assert asm.feed(a[5:] + b) == [(0x40, h("01020000")), (0xFD, b"")]
    assert asm.feed(h("a0080009a14001020000ed")) == [(0x40, h("01020000"))]
    corrupt = bytearray(h("a00b0005a1621a0c0d1002090056"))
    corrupt[-1] ^= 0xFF
    assert asm.feed(bytes(corrupt) + h("a0040003a1fda1")) == [(0xFD, b"")]


def test_version_string() -> None:
    """Three ASCII digits become a dotted version."""
    assert version_string(b"308") == "3.0.8"
    assert version_string(b"1.2a\0") == "1.2a"


def test_identify_models() -> None:
    """Advertisements map to models; legacy hardware is recognised."""
    dev = service_uuid("646576000000")
    assert identify("KN-550BT", [dev]) is kn550bt.MODEL
    assert identify("KN-550BT", []) is kn550bt.MODEL
    assert identify("kn-550bt", [dev]) is kn550bt.MODEL  # case doesn't matter
    assert identify("BG5S 1234", [dev]) is bg5s.MODEL
    assert identify("KN-550BT", [service_uuid("425041563231")]) is None
    assert is_legacy([service_uuid("425041563231")])
    assert identify("Govee_H5074", []) is None
    # A unique service needs no name.
    assert identify("", [service_uuid("485332533032")]) is hs2s.HS2S_PRO_MODEL


def test_shared_service_without_a_name_is_ambiguous() -> None:
    """What Home Assistant saw from the user's KN-550BT: the shared service, and the
    address where the name should be. It must not be guessed to be a BG5S."""
    dev = service_uuid("646576000000")
    for name in ("00:4D:32:57:B1:D3", "", None, "iHealth Track"):
        assert identify(name, [dev]) is None
        assert sorted(m.model for m in candidates(name, [dev])) == ["BG5S", "KN-550BT"]


def test_longest_name_prefix_wins() -> None:
    """ "HS2S Pro" is not taken for an "HS2S"."""
    assert identify("HS2S Pro", []) is hs2s.HS2S_PRO_MODEL
    assert identify("HS2S", []) is hs2s.HS2S_MODEL


def test_device_information_names_the_model() -> None:
    """Once connected, Device Information settles it (values from the real KN-550BT)."""
    assert from_device_info("KN-550BT", "com.jiuan.BPAV21") is kn550bt.MODEL
    assert from_device_info(None, "com.jiuan.BPAV21") is kn550bt.MODEL
    assert from_device_info("HS2S PRO 11070", None) is hs2s.HS2S_PRO_MODEL
    assert from_device_info("HS2S 11070", None) is hs2s.HS2S_MODEL
    assert from_device_info("Something", "com.jiuan.XYZ") is None


async def started(device: FakeMonitor) -> IHealthSession:
    session = IHealthSession(device, kn550bt.MODEL, TZ)
    await session.start()
    return session


async def test_handshake() -> None:
    """start() passes the challenge-response, with sequence numbers 1 and 3."""
    device = FakeMonitor()
    await started(device)
    assert device.command_ids == [0xFA, 0xFC]
    assert [len(w) for w in device.writes] == [20, 3, 20, 7]
    assert device.writes[0][3] == 1 and device.writes[2][3] == 3


async def test_handshake_failures() -> None:
    """Rejection, a device that can't prove itself, and silence are all errors."""
    device = FakeMonitor()
    device.reject_handshake = True
    with pytest.raises(IHealthAuthError):
        await started(device)

    device = FakeMonitor()
    device.fake_proof = True
    with pytest.raises(IHealthAuthError):
        await started(device)
    assert device.command_ids == [0xFA]

    device = FakeMonitor()
    device.silent.add(0xFA)
    with pytest.raises(IHealthError):
        await started(device)


async def test_device_info() -> None:
    """Versions are reported as dotted strings."""
    info = await IHealthSession(FakeMonitor(), kn550bt.MODEL, TZ).device_info()
    assert (info.model, info.firmware, info.hardware) == ("KN-550BT", "3.0.8", "3.0.0")
    assert info.protocol == "com.jiuan.BPAV21"


async def test_error_reply() -> None:
    """The model's error frame is raised with its description."""
    device = FakeMonitor()
    device.errors[0x40] = 32
    session = await started(device)
    with pytest.raises(IHealthError, match="measuring"):
        await session.request(0x40, b"\x01\0\0")
