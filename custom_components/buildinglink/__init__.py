"""The BuildingLink integration."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
import logging
from typing import Any

import aiohttp

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant
from homeassistant.helpers.aiohttp_client import (
    async_create_clientsession,
    async_get_clientsession,
)

from .api import BuildingLinkClient
from .const import CONF_DEVICE_ID, CONF_FCM_CREDENTIALS, CONF_REFRESH_TOKEN, DOMAIN
from .coordinator import BuildingLinkConfigEntry, BuildingLinkCoordinator
from .push import BuildingLinkPushListener, extract_fcm_token

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR]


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


def _create_client(
    hass: HomeAssistant,
    entry: BuildingLinkConfigEntry,
    *,
    on_refresh_token: Callable[[str], None] | None = None,
) -> BuildingLinkClient:
    """Build a BuildingLinkClient from a config entry."""
    return BuildingLinkClient(
        async_get_clientsession(hass),
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        refresh_token=entry.data.get(CONF_REFRESH_TOKEN),
        device_id=entry.data.get(CONF_DEVICE_ID),
        on_refresh_token=on_refresh_token,
        auth_session_factory=lambda: async_auth_session(hass),
    )


async def async_setup_entry(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> bool:
    """Set up BuildingLink from a config entry."""

    def _persist_entry_field(key: str, value: Any) -> None:
        if entry.data.get(key) == value:
            return
        hass.config_entries.async_update_entry(entry, data={**entry.data, key: value})

    client = _create_client(
        hass,
        entry,
        on_refresh_token=lambda token: _persist_entry_field(CONF_REFRESH_TOKEN, token),
    )

    coordinator = BuildingLinkCoordinator(hass, client, entry)
    await coordinator.async_config_entry_first_refresh()

    def _schedule_push_refresh() -> None:
        hass.async_create_task(
            coordinator.async_request_refresh(),
            name=f"{DOMAIN}_{entry.entry_id}_push_refresh",
        )

    push_listener = BuildingLinkPushListener(
        hass,
        client,
        on_push=_schedule_push_refresh,
        fcm_credentials=entry.data.get(CONF_FCM_CREDENTIALS),
        on_credentials_updated=lambda creds: _persist_entry_field(CONF_FCM_CREDENTIALS, creds),
    )
    coordinator.push_listener = push_listener
    await push_listener.async_start()

    async def _async_stop_on_shutdown(_event: Event) -> None:
        await push_listener.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_stop_on_shutdown)
    )

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> bool:
    """Unload a BuildingLink config entry."""
    unload_ok = bool(await hass.config_entries.async_unload_platforms(entry, PLATFORMS))
    if unload_ok and entry.runtime_data.push_listener is not None:
        await entry.runtime_data.push_listener.async_stop()
    return unload_ok


async def async_remove_entry(
    hass: HomeAssistant, entry: BuildingLinkConfigEntry
) -> None:
    """Deactivate BuildingLink push registration when a config entry is removed."""
    token = extract_fcm_token(entry.data.get(CONF_FCM_CREDENTIALS))
    if not token:
        return

    client = _create_client(hass, entry)
    try:
        await client.async_register_push_device(token, active=False)
        _LOGGER.info(
            "Deactivated BuildingLink push device registration on entry removal (device_id=%s)",
            client.device_id,
        )
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning(
            "Failed to deactivate BuildingLink push device on entry removal (%s: %s)",
            type(err).__name__,
            err,
        )
