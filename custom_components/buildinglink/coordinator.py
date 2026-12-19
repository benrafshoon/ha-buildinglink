"""DataUpdateCoordinator for BuildingLink packages."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    BuildingLinkAuthError,
    BuildingLinkClient,
    BuildingLinkError,
    BuildingLinkRateLimitError,
    PackageItem,
)
from .const import DOMAIN, SCAN_INTERVAL

if TYPE_CHECKING:
    from .push import BuildingLinkPushListener

_LOGGER = logging.getLogger(__name__)

type BuildingLinkConfigEntry = ConfigEntry[BuildingLinkCoordinator]


class BuildingLinkCoordinator(DataUpdateCoordinator[list[PackageItem]]):
    """Polls BuildingLink for open packages."""

    config_entry: BuildingLinkConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: BuildingLinkClient,
        entry: BuildingLinkConfigEntry,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.entry_id}",
            update_interval=SCAN_INTERVAL,
            always_update=False,
        )
        self.client = client
        self.push_listener: BuildingLinkPushListener | None = None

    async def _async_update_data(self) -> list[PackageItem]:
        """Fetch current open packages from BuildingLink."""
        try:
            packages = await self.client.async_get_packages()
        except BuildingLinkAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN,
                translation_key="auth_failed",
            ) from err
        except BuildingLinkRateLimitError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
                retry_after=err.retry_after,
            ) from err
        except BuildingLinkError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        if self.push_listener is not None:
            await self.push_listener.async_ensure_running()
        return packages
