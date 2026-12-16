"""The BuildingLink integration."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiohttp

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import BuildingLinkClient
from .const import CONF_DEVICE_ID, CONF_REFRESH_TOKEN
from .coordinator import BuildingLinkConfigEntry, BuildingLinkCoordinator

PLATFORMS: list[Platform] = [Platform.SENSOR]

__all__ = ["BuildingLinkConfigEntry", "async_auth_session", "async_setup_entry", "async_unload_entry"]


@asynccontextmanager
async def async_auth_session(hass: HomeAssistant) -> AsyncIterator[aiohttp.ClientSession]:
    """Yield an isolated cookie-jar session backed by HA's non-blocking SSL context."""
    session = async_create_clientsession(
        hass,
        auto_cleanup=False,
        cookie_jar=aiohttp.CookieJar(),
    )
    try:
        yield session
    finally:
        session.detach()


async def async_setup_entry(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> bool:
    """Set up BuildingLink from a config entry."""

    def _persist_refresh_token(new_token: str) -> None:
        if entry.data.get(CONF_REFRESH_TOKEN) == new_token:
            return
        updated_data = {**entry.data, CONF_REFRESH_TOKEN: new_token}
        hass.config_entries.async_update_entry(entry, data=updated_data)

    client = BuildingLinkClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        device_id=entry.data.get(CONF_DEVICE_ID),
        on_refresh_token=_persist_refresh_token,
        auth_session_factory=lambda: async_auth_session(hass),
    )

    coordinator = BuildingLinkCoordinator(hass, client, entry)
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> bool:
    """Unload a BuildingLink config entry."""
    return bool(await hass.config_entries.async_unload_platforms(entry, PLATFORMS))
