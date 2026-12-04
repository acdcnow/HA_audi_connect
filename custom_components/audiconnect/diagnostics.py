"""Diagnostics support for the Audi Connect integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    CONF_API_LEVEL,
    CONF_LOGIN_METHOD,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_REGION,
    CONF_SPIN,
    CONF_USERNAME,
)

# An account's sign-in material must never leave the installation: the refresh
# token grants the whole account, and the username is the owner's e-mail.
TO_REDACT = {CONF_USERNAME, CONF_PASSWORD, CONF_SPIN, CONF_REFRESH_TOKEN}


def _redact_vin(vin: str) -> str:
    """Keep the last four characters of a VIN, as the logs do."""
    return "*" * max(len(vin) - 4, 0) + vin[-4:]


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    runtime_data = getattr(entry, "runtime_data", None)
    vehicles: list[dict[str, Any]] = []
    if runtime_data is not None:
        for vehicle_data in runtime_data.account.config_vehicles:
            vehicle = getattr(vehicle_data, "vehicle", None)
            if vehicle is None:
                continue
            vin = getattr(vehicle, "vin", "") or ""
            vehicles.append(
                {
                    "vin": _redact_vin(vin),
                    "model": getattr(vehicle, "model", None),
                    "model_year": getattr(vehicle, "model_year", None),
                    "last_update_time": getattr(
                        vehicle_data, "last_update_time", None
                    ),
                }
            )

    return {
        "entry": {
            "version": entry.version,
            "region": entry.data.get(CONF_REGION),
            "api_level": entry.data.get(CONF_API_LEVEL),
            "login_method": entry.data.get(CONF_LOGIN_METHOD),
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": dict(entry.options),
        },
        "vehicles": vehicles,
    }
