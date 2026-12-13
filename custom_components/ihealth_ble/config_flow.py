"""Config flow for the iHealth Bluetooth integration."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_ADDRESS

from .const import CONF_MODEL, DOMAIN
from .devices import MODELS, candidates, is_legacy
from .models import DeviceModel


def _suffix(address: str) -> str:
    """The last two bytes of an address, e.g. "B1D3"."""
    return address.replace(":", "")[-4:].upper()


def _title(model: DeviceModel, address: str) -> str:
    """Name a device after its model and address, e.g. "KN-550BT B1D3"."""
    return f"{model.model} {_suffix(address)}"


class IHealthConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for iHealth Bluetooth devices."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._address: str | None = None
        self._candidates: list[DeviceModel] = []
        self._discovered: dict[str, list[DeviceModel]] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a device found by Bluetooth discovery."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        found = candidates(discovery_info.name, discovery_info.service_uuids)
        if not found:
            return self.async_abort(
                reason="legacy_model" if is_legacy(discovery_info.service_uuids) else "not_supported"
            )
        self._address, self._candidates = discovery_info.address, found
        name = _title(found[0], discovery_info.address) if len(found) == 1 else (
            f"iHealth {_suffix(discovery_info.address)}"
        )
        self.context["title_placeholders"] = {"name": name}
        if len(found) > 1:
            return await self.async_step_pick_model()
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered device whose model is known."""
        assert self._address is not None
        model = self._candidates[0]
        if user_input is not None:
            return self._create(model)
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={
                "name": _title(model, self._address),
                "kind": model.description,
            },
        )

    async def async_step_pick_model(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Several models share this device's Bluetooth service: ask which it is."""
        assert self._address is not None
        if user_input is not None:
            return self._create(MODELS[user_input[CONF_MODEL]])
        return self.async_show_form(
            step_id="pick_model",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MODEL): vol.In(
                        {m.model: f"{m.model} ({m.description})" for m in self._candidates}
                    )
                }
            ),
            description_placeholders={"address": self._address},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a device from those in Bluetooth range."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._address, self._candidates = address, self._discovered[address]
            if len(self._candidates) > 1:
                return await self.async_step_pick_model()
            return self._create(self._candidates[0])

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in configured:
                continue
            if found := candidates(info.name, info.service_uuids):
                self._discovered[info.address] = found
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {
                            address: _title(found[0], address)
                            if len(found) == 1
                            else f"iHealth {_suffix(address)} ({' or '.join(m.model for m in found)})"
                            for address, found in self._discovered.items()
                        }
                    )
                }
            ),
        )

    def _create(self, model: DeviceModel) -> ConfigFlowResult:
        assert self._address is not None
        return self.async_create_entry(
            title=_title(model, self._address),
            data={CONF_ADDRESS: self._address, CONF_MODEL: model.model},
        )
