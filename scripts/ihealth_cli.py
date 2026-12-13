"""Talk to an iHealth Bluetooth device from any Linux machine with bleak (e.g. a Raspberry Pi).

Uses the integration's own transport, session and device modules, without
importing Home Assistant, so what works here works in the integration.

    pip install bleak
    python scripts/ihealth_cli.py ADDRESS [--model MODEL] [--handshake-only] [--wait SECONDS] [-v]

By default it does exactly what the integration does on each sync (for the
KN-550BT: set the clock, download history, read the battery) and prints the
readings. The model is recognised from the advertised name unless --model is
given. iHealth devices sleep, so use the device or press its button first;
--wait keeps trying until it wakes. Needs this file's folder layout: scripts/
next to custom_components/ihealth_ble/.
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import importlib
import logging
from pathlib import Path
import sys
import types

COMPONENT = Path(__file__).resolve().parent.parent / "custom_components" / "ihealth_ble"


def load_lib() -> tuple[types.ModuleType, types.ModuleType]:
    """Import session.py and devices/ as a package, skipping the HA __init__."""
    package = types.ModuleType("ihealthlib")
    package.__path__ = [str(COMPONENT)]
    sys.modules["ihealthlib"] = package
    return importlib.import_module("ihealthlib.session"), importlib.import_module("ihealthlib.devices")


async def run(args: argparse.Namespace) -> None:
    from bleak import BleakClient, BleakScanner

    session_mod, devices = load_lib()
    if args.model and args.model not in devices.MODELS:
        sys.exit(f"unknown model {args.model}; known: {', '.join(devices.MODELS)}")

    loop = asyncio.get_running_loop()
    deadline = loop.time() + args.wait
    client = model = None
    attempt = 0
    # Devices sleep most of the time, so keep looking until this one wakes.
    while client is None:
        found = await BleakScanner.find_device_by_address(args.address, timeout=10)
        if found is not None:
            model = devices.MODELS.get(args.model) or devices.identify(found.name, [])
            if model is None:
                sys.exit(f"{found.name!r} is not a supported model; pass --model")
            attempt += 1
            try:
                candidate = BleakClient(found, timeout=20)
                await candidate.connect()
                client = candidate
                break
            except Exception as err:  # BlueZ aborts when the device isn't advertising
                print(f"connect attempt {attempt} failed: {err}")
        if loop.time() > deadline:
            sys.exit(f"could not connect to {args.address} (use the device to wake it)")
        await asyncio.sleep(1)

    print(f"{model.model} ({model.description}){'' if model.verified else ' - UNVERIFIED model'}")
    try:
        session = session_mod.IHealthSession(client, model, datetime.now().astimezone().tzinfo)
        info = await session.device_info()
        print(f"model {info.model}, firmware {info.firmware}, hardware {info.hardware}, protocol {info.protocol}")
        await session.start()
        print("handshake ok")
        if args.handshake_only:
            return
        result = await model.sync(session, datetime.now().astimezone())
    finally:
        await client.disconnect()

    print(f"battery {result.battery}, stored readings {result.stored_readings}, details {result.details}")
    for r in result.readings:
        values = " ".join(f"{k}={v}" for k, v in r.values.items())
        print(f"{r.kind:15s} {r.time:%Y-%m-%d %H:%M:%S}  {values}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("address", help="the device's Bluetooth address")
    parser.add_argument("--model", help="model name, if it can't be recognised from the advertisement")
    parser.add_argument("--handshake-only", action="store_true", help="stop after the handshake")
    parser.add_argument("--wait", type=float, default=30, help="seconds to keep trying to connect (default 30)")
    parser.add_argument("-v", action="store_true", help="log every byte")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if args.v:
        logging.getLogger("ihealthlib").setLevel(logging.DEBUG)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
