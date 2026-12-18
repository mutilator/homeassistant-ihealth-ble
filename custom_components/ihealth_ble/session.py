"""Async session with a connected iHealth device, over any bleak-compatible client.

Keep this Python 3.9 compatible so it also runs on older test machines.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Set, Tuple

from .models import DeviceModel
from .transport import (
    CMD_IDENTIFY,
    CMD_IDENTIFY_CHALLENGE,
    CMD_IDENTIFY_FAILED,
    CMD_IDENTIFY_OK,
    CMD_IDENTIFY_RESPONSE,
    FIRMWARE_UUID,
    HARDWARE_UUID,
    MODEL_UUID,
    PROTOCOL_UUID,
    FrameAssembler,
    answer_challenge,
    build_command,
    make_challenge,
    notify_uuid,
    split_writes,
    version_string,
    write_uuid,
)

_LOGGER = logging.getLogger(__name__)

# The SDK waits 4 s (AppsDeviceParameters.Delay_Medium) for most replies.
REPLY_TIMEOUT = 5.0


class IHealthError(Exception):
    """The device did not answer as expected."""


class IHealthAuthError(IHealthError):
    """The device rejected the handshake, or failed it."""


@dataclass(frozen=True)
class DeviceInfo:
    """Values from the Device Information service."""

    model: Optional[str] = None
    firmware: Optional[str] = None
    hardware: Optional[str] = None
    protocol: Optional[str] = None


class IHealthSession:
    """Talk to one connected device. Call start() first."""

    def __init__(self, client: Any, model: DeviceModel, tz: Any) -> None:
        """Wrap a connected client."""
        self._client = client
        self.model = model
        self.tz = tz
        self._assembler = FrameAssembler()
        self._queue: asyncio.Queue[Tuple[int, bytes]] = asyncio.Queue()
        self._seq = 1
        self._write_uuid = write_uuid(model.service_suffix)
        self._notify_uuid = notify_uuid(model.service_suffix)
        # Called for every message nobody is waiting for, e.g. live results a
        # device pushes, so the device module can acknowledge and keep them.
        self.unsolicited: Optional[Callable[[int, bytes], Awaitable[None]]] = None
        # What device_info() last read, for device modules that need it.
        self.info = DeviceInfo()

    def _on_notify(self, _sender: Any, data: bytearray) -> None:
        _LOGGER.debug("<< %s", bytes(data).hex())
        for item in self._assembler.feed(bytes(data)):
            self._queue.put_nowait(item)

    async def send(self, cmd: int, data: bytes = b"") -> None:
        """Send one command without waiting for a reply."""
        frame = build_command(self.model.type_byte, cmd, data, self._seq)
        self._seq = (self._seq + 2) & 0xFF
        for piece in split_writes(frame):
            _LOGGER.debug(">> %s", piece.hex())
            await self._client.write_gatt_char(self._write_uuid, piece, response=False)

    async def wait_for(self, cmds: Set[int], timeout: float) -> Optional[Tuple[int, bytes]]:
        """Return the next message whose command is in `cmds`, or None on timeout."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while (remaining := deadline - loop.time()) > 0:
            try:
                cmd, data = await asyncio.wait_for(self._queue.get(), remaining)
            except asyncio.TimeoutError:  # an alias of TimeoutError on 3.11+
                return None
            if cmd == self.model.error_cmd and cmd not in cmds:
                code = data[0] if data else -1
                meaning = self.model.errors.get(code, "unknown")
                raise IHealthError(f"{self.model.model} error {code}: {meaning}")
            if cmd in cmds:
                return cmd, data
            if self.unsolicited is not None:
                await self.unsolicited(cmd, data)
            else:
                _LOGGER.debug("Ignoring unexpected message 0x%02x %s", cmd, data.hex())
        return None

    async def listen(self, seconds: float, done: Callable[[], bool]) -> None:
        """Handle pushed messages (via `unsolicited`) until `done()` or time runs out."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        while not done() and (remaining := deadline - loop.time()) > 0:
            await self.wait_for(set(), min(0.5, remaining))

    async def exchange(
        self,
        cmd: int,
        data: bytes = b"",
        *,
        reply: Optional[Set[int]] = None,
        timeout: Optional[float] = None,
    ) -> Tuple[int, bytes]:
        """Send a command; return (reply cmd, payload). By default the reply has the same cmd."""
        await self.send(cmd, data)
        got = await self.wait_for(reply or {cmd}, REPLY_TIMEOUT if timeout is None else timeout)
        if got is None:
            raise IHealthError(f"No reply to command 0x{cmd:02x}")
        return got

    async def request(
        self,
        cmd: int,
        data: bytes = b"",
        *,
        reply: Optional[Set[int]] = None,
        timeout: Optional[float] = None,
    ) -> bytes:
        """Send a command and return the payload of its reply."""
        return (await self.exchange(cmd, data, reply=reply, timeout=timeout))[1]

    async def start(self) -> None:
        """Subscribe to notifications and pass the challenge-response handshake."""
        await self._client.start_notify(self._notify_uuid, self._on_notify)
        r1 = make_challenge()
        await self.send(CMD_IDENTIFY, r1)
        reply = await self.wait_for({CMD_IDENTIFY_CHALLENGE}, REPLY_TIMEOUT)
        if reply is None:
            raise IHealthError("No answer to the handshake")
        try:
            answer = answer_challenge(r1, reply[1], self.model.key)
        except ValueError as err:
            raise IHealthAuthError(str(err)) from err
        await self.send(CMD_IDENTIFY_RESPONSE, answer)
        reply = await self.wait_for({CMD_IDENTIFY_OK, CMD_IDENTIFY_FAILED}, REPLY_TIMEOUT)
        if reply is None:
            raise IHealthError("No answer to the handshake response")
        if reply[0] == CMD_IDENTIFY_FAILED:
            raise IHealthAuthError("The device rejected the handshake")

    async def device_info(self) -> DeviceInfo:
        """Read model, versions and protocol string from Device Information."""
        values: Dict[str, Optional[str]] = {}
        for name, uuid in (
            ("model", MODEL_UUID),
            ("firmware", FIRMWARE_UUID),
            ("hardware", HARDWARE_UUID),
            ("protocol", PROTOCOL_UUID),
        ):
            try:
                raw = bytes(await self._client.read_gatt_char(uuid))
            except Exception as err:  # noqa: BLE001 - optional information
                _LOGGER.debug("Could not read %s: %s", name, err)
                values[name] = None
                continue
            if name in ("firmware", "hardware"):
                values[name] = version_string(raw)
            else:
                values[name] = raw.rstrip(b"\0").decode("ascii", "replace")
        self.info = DeviceInfo(**values)
        return self.info
