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
from .devices import identify, is_legacy
from .models import DeviceModel


def _title(model: DeviceModel, info: BluetoothServiceInfoBleak) -> str:
    """Name a device after its model and the last two bytes of its address."""
    return f"{model.model} {info.address.replace(':', '')[-4:].upper()}"


class IHealthConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for iHealth Bluetooth devices."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._model: DeviceModel | None = None
        self._discovered: dict[str, tuple[str, DeviceModel]] = {}

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a device found by Bluetooth discovery."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        model = identify(discovery_info.name, discovery_info.service_uuids)
        if model is None:
            return self.async_abort(
                reason="legacy_model" if is_legacy(discovery_info.service_uuids) else "not_supported"
            )
        self._discovery, self._model = discovery_info, model
        self.context["title_placeholders"] = {"name": _title(model, discovery_info)}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm a discovered device."""
        assert self._discovery is not None and self._model is not None
        title = _title(self._model, self._discovery)
        if user_input is not None:
            return self.async_create_entry(
                title=title,
                data={CONF_ADDRESS: self._discovery.address, CONF_MODEL: self._model.model},
            )
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": title, "kind": self._model.description},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a device from those in Bluetooth range."""
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            title, model = self._discovered[address]
            return self.async_create_entry(
                title=title, data={CONF_ADDRESS: address, CONF_MODEL: model.model}
            )

        configured = self._async_current_ids(include_ignore=False)
        for info in async_discovered_service_info(self.hass, connectable=True):
            if info.address in configured:
                continue
            if (model := identify(info.name, info.service_uuids)) is not None:
                self._discovered[info.address] = (_title(model, info), model)
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): vol.In(
                        {address: title for address, (title, _) in self._discovered.items()}
                    )
                }
            ),
        )
