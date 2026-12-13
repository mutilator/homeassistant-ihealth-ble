"""Every supported model sets up in Home Assistant with the right sensors."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from homeassistant.const import CONF_ADDRESS, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info_bleak

from custom_components.ihealth_ble.const import CONF_MODEL, DOMAIN
from custom_components.ihealth_ble.devices import MODELS, bg1a
from custom_components.ihealth_ble import session as session_mod
from custom_components.ihealth_ble.transport import service_uuid

from .conftest import ADDRESS, service_info
from .test_devices import bg1a_answer, make

pytestmark = pytest.mark.usefixtures("enable_bluetooth", "eastern_time")

EXPECTED = {
    "KN-550BT": {"systolic", "diastolic", "pulse", "last_measurement", "stored_readings"},
    "KD-723": {"systolic", "diastolic", "pulse", "last_measurement", "stored_readings"},
    "BG5S": {"glucose", "last_measurement", "stored_readings"},
    "BG1S": {"glucose", "last_measurement"},
    "BG1A": {"glucose", "last_measurement"},
    "PT3SBT": {"temperature", "last_measurement", "stored_readings"},
    "PO1": {"spo2", "pulse", "perfusion_index", "last_measurement"},
    "HS2S": {"weight", "body_fat", "muscle_mass", "bone_mass", "body_water", "protein",
             "visceral_fat", "bmi", "last_measurement", "stored_readings"},
    "HS2S Pro": {"weight", "body_fat", "muscle_mass", "bone_mass", "body_water", "protein",
                 "visceral_fat", "bmi", "last_measurement", "stored_readings"},
}


def test_every_model_has_expectations() -> None:
    """Adding a model means deciding its sensors here too."""
    assert set(EXPECTED) == set(MODELS)


@pytest.mark.parametrize("model", sorted(MODELS))
async def test_model_sets_up(hass: HomeAssistant, model: str) -> None:
    """Each model's entry loads and creates its sensors (plus battery and last sync)."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, title=f"{model} 5566",
        data={CONF_ADDRESS: ADDRESS, CONF_MODEL: model},
    )
    entry.add_to_hass(hass)
    with patch("custom_components.ihealth_ble.coordinator.establish_connection"):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    keys = {
        e.unique_id.removeprefix(f"{ADDRESS}_")
        for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    }
    assert keys == EXPECTED[model] | {"battery", "last_sync"}


async def test_unknown_model_fails_setup(hass: HomeAssistant) -> None:
    """An entry naming a model this version doesn't know doesn't load."""
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, data={CONF_ADDRESS: ADDRESS, CONF_MODEL: "XYZ"}
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)


async def test_glucose_meter_end_to_end(
    hass: HomeAssistant, hass_storage: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A BG1A sync fills the glucose sensors and fires ihealth_ble_glucose events."""
    monkeypatch.setattr(session_mod, "REPLY_TIMEOUT", 0.3)
    for name in ("LIVE_SECONDS", "IDLE_SECONDS", "HISTORY_QUIET", "HISTORY_FIRST"):
        monkeypatch.setattr(bg1a, name, 0.3)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, title="BG1A 5566",
        data={CONF_ADDRESS: ADDRESS, CONF_MODEL: "BG1A"},
    )
    entry.add_to_hass(hass)
    hass_storage[f"{DOMAIN}.{entry.entry_id}"] = {
        "version": 1, "minor_version": 1, "key": f"{DOMAIN}.{entry.entry_id}",
        "data": {"history_seen": True},
    }
    events: list[Event] = []

    @callback
    def _listener(event: Event) -> None:
        events.append(event)

    hass.bus.async_listen("ihealth_ble_glucose", _listener)
    device = make(bg1a.MODEL, bg1a_answer)
    with patch("custom_components.ihealth_ble.coordinator.establish_connection", return_value=device):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        inject_bluetooth_service_info_bleak(
            hass, service_info(name="BG1A", uuids=[service_uuid(bg1a.SERVICE_SUFFIX)])
        )
        await hass.async_block_till_done(wait_background_tasks=True)

    assert hass.states.get("sensor.bg1a_5566_glucose").state == "150"
    assert hass.states.get("sensor.bg1a_5566_glucose").attributes["unit_of_measurement"] == "mg/dL"
    assert hass.states.get("sensor.bg1a_5566_last_measurement").state != STATE_UNKNOWN
    assert [e.data["glucose"] for e in events] == [120, 150]
    assert events[0].data["model"] == "BG1A"
    assert 0xA6 not in device.command_ids
