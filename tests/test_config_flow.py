"""Tests for the config flow."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ihealth_ble.const import CONF_MODEL, DOMAIN
from custom_components.ihealth_ble.devices import LEGACY_SERVICE_UUIDS

from .conftest import ADDRESS, TITLE, service_info

DISCOVERED = "custom_components.ihealth_ble.config_flow.async_discovered_service_info"


@pytest.fixture(autouse=True)
def no_setup():
    """Don't set the entry up; these tests are about the flow."""
    with patch("custom_components.ihealth_ble.async_setup_entry", return_value=True):
        yield


async def test_bluetooth_discovery(hass: HomeAssistant) -> None:
    """A discovered monitor is confirmed and created."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"
    assert result["description_placeholders"] == {"name": TITLE, "kind": "Blood pressure monitor"}

    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {CONF_ADDRESS: ADDRESS, CONF_MODEL: "KN-550BT"}
    assert result["result"].unique_id == ADDRESS


async def test_bluetooth_discovery_legacy_model(hass: HomeAssistant) -> None:
    """Older hardware with the old protocol is turned away with a reason."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=service_info(uuids=[LEGACY_SERVICE_UUIDS[0]]),
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "legacy_model"


async def test_bluetooth_discovery_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A configured monitor is not offered again."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info()
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_user_picks_monitor(hass: HomeAssistant) -> None:
    """The user step lists supported iHealth devices only."""
    other = service_info(address="AA:BB:CC:DD:EE:FF", name="Govee_H5074_EAD3", uuids=[])
    legacy = service_info(address="AA:BB:CC:DD:EE:00", uuids=[LEGACY_SERVICE_UUIDS[1]])
    with patch(DISCOVERED, return_value=[service_info(), other, legacy]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["data_schema"].schema[CONF_ADDRESS].container == {ADDRESS: TITLE}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == ADDRESS
    assert result["data"][CONF_MODEL] == "KN-550BT"


async def test_bluetooth_discovery_without_name_asks_which(hass: HomeAssistant) -> None:
    """The user's case: the shared service, and the address where the name should be."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=service_info(name=ADDRESS)
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pick_model"
    assert set(result["data_schema"].schema[CONF_MODEL].container) == {"KN-550BT", "BG5S"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL: "KN-550BT"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {CONF_ADDRESS: ADDRESS, CONF_MODEL: "KN-550BT"}


async def test_user_step_ambiguous_device(hass: HomeAssistant) -> None:
    """Picking an ambiguous device by hand also asks which model it is."""
    with patch(DISCOVERED, return_value=[service_info(name=ADDRESS)]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["data_schema"].schema[CONF_ADDRESS].container == {
        ADDRESS: "iHealth 5566 (KN-550BT or BG5S)"
    }
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ADDRESS: ADDRESS}
    )
    assert result["step_id"] == "pick_model"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_MODEL: "KN-550BT"}
    )
    assert result["data"][CONF_MODEL] == "KN-550BT"


async def test_bluetooth_discovery_unknown_name(hass: HomeAssistant) -> None:
    """An advertisement that matches no model is turned away."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=service_info(name="KN-999XX", uuids=[]),  # no service, unknown name
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_user_no_devices(hass: HomeAssistant) -> None:
    """With no monitor awake in range the flow aborts."""
    with patch(DISCOVERED, return_value=[]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_user_skips_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry
) -> None:
    """A configured monitor is not listed."""
    with patch(DISCOVERED, return_value=[service_info()]):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"
