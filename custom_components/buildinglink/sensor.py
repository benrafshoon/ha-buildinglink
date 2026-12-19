"""Sensor platform for BuildingLink."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BuildingLinkConfigEntry, BuildingLinkCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BuildingLinkConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the BuildingLink packages sensor."""
    async_add_entities([BuildingLinkPackagesSensor(entry.runtime_data)])


class BuildingLinkPackagesSensor(
    CoordinatorEntity[BuildingLinkCoordinator], SensorEntity
):
    """Number of packages currently waiting for pickup in BuildingLink."""

    _attr_has_entity_name = True
    _attr_translation_key = "packages"
    _attr_state_class = SensorStateClass.MEASUREMENT

    # Exclude the full packages list from the recorder DB to prevent state-attribute
    # bloat/16 KiB truncation while keeping package count history recorded.
    _unrecorded_attributes = frozenset({"packages"})

    def __init__(self, coordinator: BuildingLinkCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_packages"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="BuildingLink",
            model="Resident Portal",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> int:
        """Return the count of open packages."""
        return len(self.coordinator.data or [])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of each waiting package."""
        return {
            "packages": [pkg.to_dict() for pkg in (self.coordinator.data or [])],
        }
