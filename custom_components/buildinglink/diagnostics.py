"""Diagnostics support for BuildingLink."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_DEVICE_ID, CONF_REFRESH_TOKEN
from .coordinator import BuildingLinkConfigEntry

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_DEVICE_ID,
    "access_token",
    "title",
    "comment",
    "tracking",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a BuildingLink config entry."""
    coordinator = entry.runtime_data
    packages = coordinator.data or []
    return dict(
        async_redact_data(
            {
                "entry": {
                    "title": entry.title,
                    "data": dict(entry.data),
                },
                "coordinator": {
                    "last_update_success": coordinator.last_update_success,
                    "update_interval_seconds": (
                        coordinator.update_interval.total_seconds()
                        if coordinator.update_interval
                        else None
                    ),
                    "package_count": len(packages),
                    "packages": [pkg.to_dict() for pkg in packages],
                },
            },
            TO_REDACT,
        )
    )
