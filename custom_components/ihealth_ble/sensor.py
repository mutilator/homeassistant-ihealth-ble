"""Sensors for the iHealth Bluetooth integration.

Each measurement kind has a set of value sensors plus a "last measurement"
timestamp that carries the reading's flags as attributes. Every device also
gets diagnostic sensors.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfBloodGlucoseConcentration,
    UnitOfMass,
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import IHealthConfigEntry, IHealthCoordinator, IHealthData
from .entity import IHealthEntity
from .models import BLOOD_PRESSURE, GLUCOSE, SPO2, TEMPERATURE, WEIGHT

UNIT_BPM = "bpm"


@dataclass(frozen=True, kw_only=True)
class IHealthSensorEntityDescription(SensorEntityDescription):
    """Describes an iHealth sensor."""

    value_fn: Callable[[IHealthData], StateType | datetime]
    attrs_fn: Callable[[IHealthData], dict[str, Any] | None] | None = None


def _value(kind: str, name: str) -> Callable[[IHealthData], StateType]:
    def get(data: IHealthData) -> StateType:
        reading = data.latest.get(kind)
        return reading.values.get(name) if reading else None

    return get


def _time(kind: str) -> Callable[[IHealthData], datetime | None]:
    def get(data: IHealthData) -> datetime | None:
        reading = data.latest.get(kind)
        return reading.time if reading else None

    return get


def _attrs(kind: str, names: tuple[str, ...]) -> Callable[[IHealthData], dict[str, Any] | None]:
    def get(data: IHealthData) -> dict[str, Any] | None:
        reading = data.latest.get(kind)
        if reading is None:
            return None
        return {n: reading.values[n] for n in names if n in reading.values}

    return get


@dataclass(frozen=True)
class KindSensors:
    """The sensors of one measurement kind."""

    values: tuple[SensorEntityDescription, ...]
    # Values shown as attributes of the "last measurement" sensor.
    attributes: tuple[str, ...] = ()


KIND_SENSORS: dict[str, KindSensors] = {
    BLOOD_PRESSURE: KindSensors(
        values=(
            SensorEntityDescription(
                key="systolic",
                translation_key="systolic",
                native_unit_of_measurement=UnitOfPressure.MMHG,
                state_class=SensorStateClass.MEASUREMENT,
            ),
            SensorEntityDescription(
                key="diastolic",
                translation_key="diastolic",
                native_unit_of_measurement=UnitOfPressure.MMHG,
                state_class=SensorStateClass.MEASUREMENT,
            ),
            SensorEntityDescription(
                key="pulse",
                translation_key="pulse",
                native_unit_of_measurement=UNIT_BPM,
                state_class=SensorStateClass.MEASUREMENT,
            ),
        ),
        attributes=("irregular_heartbeat", "body_movement", "time_uncertain"),
    ),
    GLUCOSE: KindSensors(
        values=(
            SensorEntityDescription(
                key="glucose",
                translation_key="glucose",
                device_class=SensorDeviceClass.BLOOD_GLUCOSE_CONCENTRATION,
                native_unit_of_measurement=UnitOfBloodGlucoseConcentration.MILLIGRAMS_PER_DECILITER,
                state_class=SensorStateClass.MEASUREMENT,
            ),
        ),
        attributes=("time_uncertain",),
    ),
    TEMPERATURE: KindSensors(
        values=(
            SensorEntityDescription(
                key="temperature",
                translation_key="body_temperature",
                device_class=SensorDeviceClass.TEMPERATURE,
                native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
        ),
        attributes=("time_uncertain",),
    ),
    SPO2: KindSensors(
        values=(
            SensorEntityDescription(
                key="spo2",
                translation_key="spo2",
                native_unit_of_measurement=PERCENTAGE,
                state_class=SensorStateClass.MEASUREMENT,
            ),
            SensorEntityDescription(
                key="pulse",
                translation_key="pulse",
                native_unit_of_measurement=UNIT_BPM,
                state_class=SensorStateClass.MEASUREMENT,
            ),
            SensorEntityDescription(
                key="perfusion_index",
                translation_key="perfusion_index",
                native_unit_of_measurement=PERCENTAGE,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
        ),
    ),
    WEIGHT: KindSensors(
        values=(
            SensorEntityDescription(
                key="weight",
                device_class=SensorDeviceClass.WEIGHT,
                native_unit_of_measurement=UnitOfMass.KILOGRAMS,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="body_fat",
                translation_key="body_fat",
                native_unit_of_measurement=PERCENTAGE,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="muscle_mass",
                translation_key="muscle_mass",
                device_class=SensorDeviceClass.WEIGHT,
                native_unit_of_measurement=UnitOfMass.KILOGRAMS,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="bone_mass",
                translation_key="bone_mass",
                device_class=SensorDeviceClass.WEIGHT,
                native_unit_of_measurement=UnitOfMass.KILOGRAMS,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="body_water",
                translation_key="body_water",
                native_unit_of_measurement=PERCENTAGE,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="protein",
                translation_key="protein",
                native_unit_of_measurement=PERCENTAGE,
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="visceral_fat",
                translation_key="visceral_fat",
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
            SensorEntityDescription(
                key="bmi",
                translation_key="bmi",
                state_class=SensorStateClass.MEASUREMENT,
                suggested_display_precision=1,
            ),
        ),
        attributes=("user_slot", "time_uncertain"),
    ),
}


def _descriptions(coordinator: IHealthCoordinator) -> list[IHealthSensorEntityDescription]:
    model = coordinator.model
    out: list[IHealthSensorEntityDescription] = []
    for kind in model.kinds:
        sensors = KIND_SENSORS[kind]
        for d in sensors.values:
            out.append(
                IHealthSensorEntityDescription(
                    key=d.key,
                    translation_key=d.translation_key,
                    device_class=d.device_class,
                    native_unit_of_measurement=d.native_unit_of_measurement,
                    state_class=d.state_class,
                    suggested_display_precision=d.suggested_display_precision,
                    value_fn=_value(kind, d.key),
                )
            )
        out.append(
            IHealthSensorEntityDescription(
                # One timestamp per kind; a single-kind device just calls it
                # "Last measurement".
                key="last_measurement" if len(model.kinds) == 1 else f"{kind}_measured_at",
                translation_key="last_measurement"
                if len(model.kinds) == 1
                else f"{kind}_measured_at",
                device_class=SensorDeviceClass.TIMESTAMP,
                value_fn=_time(kind),
                attrs_fn=_attrs(kind, sensors.attributes) if sensors.attributes else None,
            )
        )
    if model.has_memory_count:
        out.append(
            IHealthSensorEntityDescription(
                key="stored_readings",
                translation_key="stored_readings",
                state_class=SensorStateClass.MEASUREMENT,
                entity_category=EntityCategory.DIAGNOSTIC,
                value_fn=lambda d: d.stored_readings,
            )
        )
    out += [
        IHealthSensorEntityDescription(
            key="battery",
            device_class=SensorDeviceClass.BATTERY,
            native_unit_of_measurement=PERCENTAGE,
            state_class=SensorStateClass.MEASUREMENT,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=model.has_battery,
            value_fn=lambda d: d.battery,
        ),
        IHealthSensorEntityDescription(
            key="last_sync",
            translation_key="last_sync",
            device_class=SensorDeviceClass.TIMESTAMP,
            entity_category=EntityCategory.DIAGNOSTIC,
            value_fn=lambda d: d.last_sync,
        ),
    ]
    return out


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IHealthConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    descriptions = _descriptions(coordinator)
    # Drop sensors this model doesn't have, e.g. after the entry's model was
    # corrected (a KN-550BT first taken for a BG5S leaves glucose sensors behind).
    wanted = {f"{coordinator.address}_{d.key}" for d in descriptions}
    registry = er.async_get(hass)
    for stale in er.async_entries_for_config_entry(registry, entry.entry_id):
        if stale.domain == "sensor" and stale.unique_id not in wanted:
            registry.async_remove(stale.entity_id)
    async_add_entities(IHealthSensor(coordinator, d) for d in descriptions)


class IHealthSensor(IHealthEntity, SensorEntity):
    """An iHealth sensor."""

    entity_description: IHealthSensorEntityDescription

    def __init__(
        self, coordinator: IHealthCoordinator, description: IHealthSensorEntityDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
