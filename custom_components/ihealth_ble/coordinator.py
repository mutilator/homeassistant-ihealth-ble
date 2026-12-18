"""Coordinator for the iHealth Bluetooth integration.

iHealth devices sleep most of the time. They advertise for a while after being
used, and the coordinator syncs while they do. The latest reading of each kind
is persisted so it survives restarts and the device sleeping.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.active_update_coordinator import (
    ActiveBluetoothDataUpdateCoordinator,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.exceptions import ConfigEntryError, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_MODEL,
    DUPLICATE_WINDOW_SECONDS,
    DOMAIN,
    EVENT_PREFIX,
    MAX_FUTURE_SKEW_SECONDS,
    MIN_SECONDS_BETWEEN_SYNCS,
    RETRY_AFTER_FAILURE_SECONDS,
    STORAGE_VERSION,
)
from .devices import MODELS, from_device_info
from .models import DeviceModel, Reading, SyncData
from .session import DeviceInfo, IHealthError, IHealthSession

_LOGGER = logging.getLogger(__name__)

type IHealthConfigEntry = ConfigEntry[IHealthCoordinator]


@dataclass
class IHealthData:
    """The latest known state of a device."""

    latest: dict[str, Reading] = field(default_factory=dict)  # by kind
    stored_readings: int | None = None
    battery: int | None = None
    last_sync: datetime | None = None
    firmware: str | None = None
    hardware: str | None = None


class ModelMismatch(IHealthError):
    """The device says it is a different supported model than the entry assumed."""

    def __init__(self, actual: DeviceModel, assumed: DeviceModel) -> None:
        """Remember which model the device really is."""
        super().__init__(
            f"Set up as a {assumed.model}, but the device reports itself as a "
            f"{actual.model}; correcting the entry"
        )
        self.actual = actual


def _reading_from_dict(d: dict[str, Any] | None) -> Reading | None:
    if not d or not (when := dt_util.parse_datetime(d.get("time") or "")):
        return None
    return Reading(d["kind"], when, dict(d.get("values") or {}))


def _same_measurement(a: Reading, b: Reading) -> bool:
    """A live result (stamped with our clock) seen again from memory (device clock)."""
    return abs((a.time - b.time).total_seconds()) <= DUPLICATE_WINDOW_SECONDS and {
        k: v for k, v in a.values.items() if k != "time_uncertain"
    } == {k: v for k, v in b.values.items() if k != "time_uncertain"}


class IHealthCoordinator(ActiveBluetoothDataUpdateCoordinator[IHealthData]):
    """Sync a device whenever it wakes up and keep its latest readings."""

    def __init__(self, hass: HomeAssistant, entry: IHealthConfigEntry) -> None:
        """Initialize the coordinator."""
        assert entry.unique_id is not None
        if (model := MODELS.get(entry.data.get(CONF_MODEL, ""))) is None:
            raise ConfigEntryError(f"Unknown iHealth model {entry.data.get(CONF_MODEL)!r}")
        super().__init__(
            hass,
            _LOGGER,
            address=entry.unique_id,
            mode=bluetooth.BluetoothScanningMode.ACTIVE,
            needs_poll_method=self._needs_poll,
            poll_method=self._async_sync,
            connectable=True,
        )
        self.config_entry = entry
        self.model: DeviceModel = model
        self.data = IHealthData()
        self._lock = asyncio.Lock()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # Until the first full history download, every stored reading looks
        # "new"; events are held back until then so automations aren't flooded.
        self._history_seen = False

    # ---------- persistence ----------
    async def async_load(self) -> None:
        """Restore the state saved by a previous run."""
        if not (stored := await self._store.async_load()):
            return
        self._history_seen = bool(stored.get("history_seen"))
        latest = {}
        for kind, raw in (stored.get("latest") or {}).items():
            if (reading := _reading_from_dict(raw)) is not None:
                latest[kind] = reading
        self.data = IHealthData(
            latest=latest,
            stored_readings=stored.get("stored_readings"),
            battery=stored.get("battery"),
            last_sync=dt_util.parse_datetime(stored.get("last_sync") or ""),
            firmware=stored.get("firmware"),
            hardware=stored.get("hardware"),
        )

    async def _async_save(self) -> None:
        d = self.data
        await self._store.async_save(
            {
                "history_seen": self._history_seen,
                "latest": {kind: r.as_dict() for kind, r in d.latest.items()},
                "stored_readings": d.stored_readings,
                "battery": d.battery,
                "last_sync": d.last_sync.isoformat() if d.last_sync else None,
                "firmware": d.firmware,
                "hardware": d.hardware,
            }
        )

    @staticmethod
    async def async_remove_store(hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Delete the saved state of a removed entry."""
        await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()

    # ---------- syncing ----------
    def _needs_poll(
        self,
        service_info: bluetooth.BluetoothServiceInfoBleak,
        seconds_since_last_poll: float | None,
    ) -> bool:
        if self.hass.state is not CoreState.running or self._lock.locked():
            return False
        gap = (
            MIN_SECONDS_BETWEEN_SYNCS
            if self.last_poll_successful
            else RETRY_AFTER_FAILURE_SECONDS
        )
        if seconds_since_last_poll is not None and seconds_since_last_poll < gap:
            return False
        return (
            bluetooth.async_ble_device_from_address(
                self.hass, service_info.device.address, connectable=True
            )
            is not None
        )

    async def _async_read_device(self) -> tuple[SyncData, DeviceInfo]:
        """Connect, check the model, authenticate, run the model's sync, disconnect."""
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="not_in_range"
            )
        client = await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            ble_device.name or self.model.model,
            max_attempts=3,
        )
        try:
            session = IHealthSession(client, self.model, dt_util.get_default_time_zone())
            info = await session.device_info()
            actual = from_device_info(info.model, info.protocol)
            if actual is not None and actual is not self.model:
                raise ModelMismatch(actual, self.model)
            if not self.model.accepts_protocol(info.protocol):
                raise IHealthError(
                    f"This doesn't look like a {self.model.model}: it reports protocol "
                    f"{info.protocol!r}"
                )
            await session.start()
            result = await self.model.sync(session, dt_util.now())
            return result, info
        finally:
            await client.disconnect()

    async def _async_sync(
        self, service_info: bluetooth.BluetoothServiceInfoBleak
    ) -> IHealthData:
        async with self._lock:
            try:
                result, info = await self._async_read_device()
            except ModelMismatch as err:
                # Nothing but Device Information was read; fix the entry and reload.
                _LOGGER.warning("%s: %s", self.address, err)
                self.config_entry.async_create_background_task(
                    self.hass, self._async_correct_model(err.actual), "ihealth_ble model correction"
                )
                raise BleakError(str(err)) from err
            except (IHealthError, TimeoutError, HomeAssistantError) as err:
                # The base class logs BleakError once, without a traceback.
                raise BleakError(str(err)) from err
        self._merge(result, info)
        self._update_device_registry()
        await self._async_save()
        return self.data

    async def _async_correct_model(self, model: DeviceModel) -> None:
        """Re-point the entry at the model the device really is, then reload it.

        Several models share a Bluetooth service, and an advertisement often
        lacks the name that tells them apart, so an entry can start out wrong.
        Runs once the poll that found it has fully finished, so the reload
        cleans up after it.
        """
        async with self._debounced_poll.async_lock():
            pass
        entry = self.config_entry
        old = self.model.model
        title = model.model + entry.title[len(old) :] if entry.title.startswith(old) else entry.title
        self.hass.config_entries.async_update_entry(
            entry, title=title, data={**entry.data, CONF_MODEL: model.model}
        )
        if (device := self._device()) is not None:
            dr.async_get(self.hass).async_update_device(device.id, model=model.model, name=title)
        self.hass.config_entries.async_schedule_reload(entry.entry_id)

    # ---------- merging ----------
    def _merge(self, result: SyncData, info: DeviceInfo) -> None:
        # Device-specific extras go to the debug log only, never to diagnostics:
        # some of them (e.g. a glucose meter's "above range" error) are health data.
        _LOGGER.debug("%s: sync details %s", self.address, result.details)
        now = dt_util.now()
        limit = now + timedelta(seconds=MAX_FUTURE_SKEW_SECONDS)
        old = self.data
        latest = dict(old.latest)
        for reading in sorted(result.readings, key=lambda r: r.time):
            if reading.time > limit:
                continue
            current = latest.get(reading.kind)
            if current is not None and (
                reading.time <= current.time or _same_measurement(reading, current)
            ):
                continue
            if self._history_seen:
                self._fire_event(reading)
            latest[reading.kind] = reading
        self.data = IHealthData(
            latest=latest,
            stored_readings=result.stored_readings,
            battery=result.battery if result.battery is not None else old.battery,
            last_sync=now,
            firmware=info.firmware or old.firmware,
            hardware=info.hardware or old.hardware,
        )
        self._history_seen = True

    def _device(self) -> dr.DeviceEntry | None:
        """The entry's one device (lookup by connection is deprecated in 2026.11)."""
        devices = dr.async_entries_for_config_entry(
            dr.async_get(self.hass), self.config_entry.entry_id
        )
        return devices[0] if devices else None

    def _update_device_registry(self) -> None:
        device = self._device()
        if device is None:
            return
        if (device.sw_version, device.hw_version) != (self.data.firmware, self.data.hardware):
            dr.async_get(self.hass).async_update_device(
                device.id, sw_version=self.data.firmware, hw_version=self.data.hardware
            )

    def _fire_event(self, reading: Reading) -> None:
        device = self._device()
        self.hass.bus.async_fire(
            f"{EVENT_PREFIX}_{reading.kind}",
            {
                "device_id": device.id if device else None,
                "address": self.address,
                "model": self.model.model,
                "measured_at": reading.time.isoformat(),
                **reading.values,
            },
        )
