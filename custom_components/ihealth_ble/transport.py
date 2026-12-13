"""Transport shared by current-generation iHealth Bluetooth devices.

Derived from the iHealth Android SDK (``iHealthSDK_2.15.0.jar``): classes
``BleCommProtocol2``, ``BleUnPackageData2``, ``IdentifyIns2`` and ``XXTEA2``.
Verified end to end on a KN-550BT (firmware 3.0.8). Every device in
``devices/`` uses this framing and handshake; only the device-type byte, the
shared key and the command set differ.

This module is pure Python with no Home Assistant or bleak imports, so the
command-line tool in ``scripts/`` can share it. Keep it Python 3.9 compatible.

Command frame (host to device), written in pieces of at most 20 bytes::

    B0 | len | 00 | seq | type | cmd | data | cks

Response frame (device to host), arriving as a byte stream over notifications::

    A0 | len | state | seq | type | cmd | data | cks

``len`` is the frame length minus 3, and ``cks`` is the low byte of the sum of
every byte from index 2 up to the checksum. ``seq`` starts at 1 and goes up by 2
for each command. The host does not acknowledge responses.
"""

from __future__ import annotations

import os
import struct
from typing import Callable, List, Optional, Tuple

# iHealth GATT UUIDs are ASCII: "com.jiuan." + a device-specific suffix for the
# service, and "rec." / "sed." (what the device receives / sends) for the two
# characteristics, all sharing the same last 6 bytes.
_UUID_MIDDLE = "-6a69-7561-6e2e-"


def service_uuid(suffix: str) -> str:
    """The service UUID for a 12-hex-digit device suffix."""
    return f"636f6d2e{_UUID_MIDDLE}{suffix}"


def write_uuid(suffix: str) -> str:
    """The characteristic the device receives commands on ("rec.")."""
    return f"7265632e{_UUID_MIDDLE}{suffix}"


def notify_uuid(suffix: str) -> str:
    """The characteristic the device sends replies on ("sed.")."""
    return f"7365642e{_UUID_MIDDLE}{suffix}"


# Device Information service. iHealth puts its protocol string in a vendor
# characteristic (0xFF01) rather than a standard one.
MODEL_UUID = "00002a24-0000-1000-8000-00805f9b34fb"
FIRMWARE_UUID = "00002a26-0000-1000-8000-00805f9b34fb"
HARDWARE_UUID = "00002a27-0000-1000-8000-00805f9b34fb"
PROTOCOL_UUID = "0000ff01-0000-1000-8000-00805f9b34fb"

TX_HEADER = 0xB0
RX_HEADER = 0xA0
WRITE_CHUNK = 20  # ATT MTU 23 minus the 3-byte header

CMD_IDENTIFY = 0xFA
CMD_IDENTIFY_CHALLENGE = 0xFB
CMD_IDENTIFY_RESPONSE = 0xFC
CMD_IDENTIFY_OK = 0xFD
CMD_IDENTIFY_FAILED = 0xFE

# IdentifyIns2 sends its firmware-upgrade commands (0xD0-0xD6) with this
# pseudo device-type byte. Nothing in this integration may send them.
OTA_TYPE_BYTE = 0xF0


# ---------- XXTEA, as in the SDK's XXTEA2 (little-endian words, length word) ----------

_DELTA = 0x9E3779B9
_M32 = 0xFFFFFFFF


def _to_ints(data: bytes, include_length: bool) -> List[int]:
    padded = data + b"\0" * (-len(data) % 4)
    words = list(struct.unpack("<%dI" % (len(padded) // 4), padded))
    if include_length:
        words.append(len(data))
    return words


def _to_bytes(words: List[int], include_length: bool) -> Optional[bytes]:
    raw = struct.pack("<%dI" % len(words), *words)
    if not include_length:
        return raw
    n = words[-1]
    if not len(raw) - 7 <= n <= len(raw) - 4:
        return None
    return raw[:n]


def _fix_key(key: bytes) -> List[int]:
    return _to_ints((key + b"\0" * 16)[:16], False)


def _mx(total: int, y: int, z: int, p: int, e: int, k: List[int]) -> int:
    return (
        (((z >> 5) ^ (y << 2) & _M32) + ((y >> 3) ^ (z << 4) & _M32))
        ^ ((total ^ y) + (k[(p & 3) ^ e] ^ z))
    ) & _M32


def xxtea_encrypt(data: bytes, key: bytes) -> bytes:
    """Encrypt like ``XXTEA2.encrypt``: the plain length is appended as a word."""
    if not data:
        return data
    v, k = _to_ints(data, True), _fix_key(key)
    n = len(v) - 1
    z, total = v[n], 0
    for _ in range(6 + 52 // (n + 1)):
        total = (total + _DELTA) & _M32
        e = (total >> 2) & 3
        for p in range(n):
            y = v[p + 1]
            v[p] = z = (v[p] + _mx(total, y, z, p, e, k)) & _M32
        y = v[0]
        v[n] = z = (v[n] + _mx(total, y, z, n, e, k)) & _M32
    return _to_bytes(v, False) or b""


def xxtea_decrypt(data: bytes, key: bytes) -> Optional[bytes]:
    """Decrypt like ``XXTEA2.decrypt``; None if the length word is implausible."""
    if not data:
        return data
    v, k = _to_ints(data, False), _fix_key(key)
    n = len(v) - 1
    y = v[0]
    total = ((6 + 52 // (n + 1)) * _DELTA) & _M32
    while total:
        e = (total >> 2) & 3
        for p in range(n, 0, -1):
            z = v[p - 1]
            v[p] = y = (v[p] - _mx(total, y, z, p, e, k)) & _M32
        z = v[n]
        v[0] = y = (v[0] - _mx(total, y, z, 0, e, k)) & _M32
        total = (total - _DELTA) & _M32
    return _to_bytes(v, True)


# ---------- authentication ----------


def make_challenge(random_bytes: Callable[[int], bytes] = os.urandom) -> bytes:
    """16 random bytes, folded into 0..128 the way the SDK does (it negates negatives)."""
    return bytes((0x100 - b) & 0xFF if b & 0x80 else b for b in random_bytes(16))


def answer_challenge(r1: bytes, challenge: bytes, shared_key: bytes) -> bytes:
    """Answer a device's 52-byte CMD_IDENTIFY_CHALLENGE.

    The payload is ``R2(16) | E(R1)(20) | device_id(16)``. The session key is
    the device id encrypted with the model's shared key. The device proves
    itself by returning our R1 encrypted, and we prove ourselves by returning
    its R2 encrypted. Raises ValueError if the device's proof is wrong.
    """
    if len(challenge) != 52:
        raise ValueError(f"challenge is {len(challenge)} bytes, expected 52")
    r2, r1_enc, device_id = challenge[:16], challenge[16:36], challenge[36:]
    session_key = xxtea_encrypt(device_id, shared_key)
    if xxtea_decrypt(r1_enc, session_key) != r1:
        raise ValueError("the device failed the challenge")
    return xxtea_encrypt(r2, session_key)


# ---------- framing ----------


def build_command(type_byte: int, cmd: int, data: bytes = b"", seq: int = 1) -> bytes:
    """Build one command frame (not yet split into writes)."""
    if type_byte == OTA_TYPE_BYTE:
        raise ValueError("refusing to build a firmware-upgrade command")
    ins = bytes([type_byte, cmd]) + data
    head = bytes([TX_HEADER, (len(ins) + 2) & 0xFF, 0, seq & 0xFF]) + ins
    return head + bytes([sum(head[2:]) & 0xFF])


def split_writes(frame: bytes) -> List[bytes]:
    """Split a frame into the pieces written one after another."""
    return [frame[i : i + WRITE_CHUNK] for i in range(0, len(frame), WRITE_CHUNK)]


class FrameAssembler:
    """Turn the notification byte stream back into (cmd, payload) messages."""

    def __init__(self) -> None:
        """Start with an empty buffer."""
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> List[Tuple[int, bytes]]:
        """Feed one notification; return every complete, valid message."""
        self._buf.extend(chunk)
        out: List[Tuple[int, bytes]] = []
        while True:
            start = self._buf.find(RX_HEADER)
            if start < 0:
                self._buf.clear()
                return out
            del self._buf[:start]
            if len(self._buf) < 2:
                return out
            total = self._buf[1] + 3
            if len(self._buf) < total:
                return out
            frame = bytes(self._buf[:total])
            if total > 6 and frame[-1] == sum(frame[2:-1]) & 0xFF:
                del self._buf[:total]
                out.append((frame[5], frame[6:-1]))
            else:
                # Not a real frame start: skip this header byte and resync.
                del self._buf[:1]


def version_string(raw: bytes) -> str:
    """Versions come as three ASCII digits, e.g. b"308" -> "3.0.8"."""
    text = raw.rstrip(b"\0").decode("ascii", "replace")
    if len(text) == 3 and text.isdigit():
        return ".".join(text)
    return text
