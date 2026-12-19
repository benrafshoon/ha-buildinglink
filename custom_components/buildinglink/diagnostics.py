"""Diagnostics support for BuildingLink."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from .const import CONF_DEVICE_ID, CONF_FCM_CREDENTIALS, CONF_REFRESH_TOKEN
from .coordinator import BuildingLinkConfigEntry

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_REFRESH_TOKEN,
    CONF_DEVICE_ID,
    CONF_FCM_CREDENTIALS,
    "property_name",
    "title",
    "comment",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a BuildingLink config entry."""
    coordinator = entry.runtime_data
    packages = coordinator.data or []
    push_summary = (
        coordinator.push_listener.diagnostics_summary()
        if coordinator.push_listener is not None
        else None
    )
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
                "push": push_summary,
            },
            TO_REDACT,
        )
    )
