"""Config flow for MultiCast integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import config_validation as cv

from .cast_manager import CastManager
from .const import (
    CONF_DEVICES,
    CONF_DRIFT_THRESHOLD,
    CONF_HARD_SYNC_THRESHOLD,
    CONF_SYNC_ENABLED,
    CONF_SYNC_INTERVAL,
    DEFAULT_DRIFT_THRESHOLD,
    DEFAULT_HARD_SYNC_THRESHOLD,
    DEFAULT_SYNC_ENABLED,
    DEFAULT_SYNC_INTERVAL,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


class MultiCastConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for MultiCast."""

    VERSION = 2
    MINOR_VERSION = 1

    def __init__(self) -> None:
        self._discovered_devices: dict[str, str] = {}
        self._user_input: dict[str, Any] = {}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Step 1: Name the group and discover devices."""
        errors: dict[str, str] = {}

        if user_input is not None:
            self._user_input["title"] = user_input.get("title", "MultiCast Group")
            try:
                self._discovered_devices = await self._discover_cast_devices()
            except Exception:
                _LOGGER.exception("Failed to discover Cast devices")
                errors["base"] = "cannot_discover"

            if not errors:
                if not self._discovered_devices:
                    errors["base"] = "no_devices"
                else:
                    return await self.async_step_devices()

        schema = vol.Schema(
            {
                vol.Required("title", default="MultiCast Group"): str,
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors,
        )

    async def async_step_devices(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Step 2: Select Cast devices for the group."""
        errors: dict[str, str] = {}

        if user_input is not None:
            raw = user_input.get(CONF_DEVICES, {})
            if isinstance(raw, dict):
                selected = [k for k, v in raw.items() if v]
            elif isinstance(raw, list):
                selected = raw
            else:
                selected = list(raw)

            if len(selected) < 2:
                errors[CONF_DEVICES] = "min_two_devices"
            else:
                self._user_input[CONF_DEVICES] = selected
                return self._create_entry()

        device_options = {
            str(uuid): str(name)
            for uuid, name in self._discovered_devices.items()
        }

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICES): cv.multi_select(device_options),
            }
        )
        return self.async_show_form(
            step_id="devices",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "device_count": str(len(self._discovered_devices))
            },
        )

    def _create_entry(self) -> dict[str, Any]:
        title = self._user_input.pop("title", "MultiCast Group")
        return self.async_create_entry(
            title=title,
            data=self._user_input,
            options={
                CONF_SYNC_ENABLED: DEFAULT_SYNC_ENABLED,
                CONF_SYNC_INTERVAL: DEFAULT_SYNC_INTERVAL,
                CONF_DRIFT_THRESHOLD: DEFAULT_DRIFT_THRESHOLD,
                CONF_HARD_SYNC_THRESHOLD: DEFAULT_HARD_SYNC_THRESHOLD,
            },
        )

    async def _discover_cast_devices(self) -> dict[str, str]:
        """Discover Cast devices using CastManager with shared Zeroconf."""
        zconf = None
        try:
            from homeassistant.components.zeroconf import async_get_instance
            zconf = await async_get_instance(self.hass)
        except Exception:
            _LOGGER.debug("Could not get shared Zeroconf for discovery")

        manager = CastManager(self.hass, zconf=zconf)
        return await manager.discover_devices()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> MultiCastOptionsFlow:
        return MultiCastOptionsFlow(config_entry)


class MultiCastOptionsFlow(OptionsFlow):
    """Handle options for MultiCast."""

    def __init__(self, config_entry: ConfigEntry) -> None:
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = self._config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SYNC_ENABLED,
                    default=options.get(CONF_SYNC_ENABLED, DEFAULT_SYNC_ENABLED),
                ): bool,
                vol.Required(
                    CONF_SYNC_INTERVAL,
                    default=options.get(CONF_SYNC_INTERVAL, DEFAULT_SYNC_INTERVAL),
                ): vol.All(vol.Coerce(int), vol.Range(min=5, max=60)),
                vol.Required(
                    CONF_DRIFT_THRESHOLD,
                    default=options.get(CONF_DRIFT_THRESHOLD, DEFAULT_DRIFT_THRESHOLD),
                ): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=5.0)),
                vol.Required(
                    CONF_HARD_SYNC_THRESHOLD,
                    default=options.get(CONF_HARD_SYNC_THRESHOLD, DEFAULT_HARD_SYNC_THRESHOLD),
                ): vol.All(vol.Coerce(float), vol.Range(min=2.0, max=30.0)),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
