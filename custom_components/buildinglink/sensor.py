"""Sensor platform for BuildingLink."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import PackageItem
from .const import (
    ATTRIBUTION,
    CONF_PROPERTY_NAME,
    DOMAIN,
)
from .coordinator import BuildingLinkConfigEntry, BuildingLinkCoordinator

PARALLEL_UPDATES = 0

_MIN_UTC = datetime.min.replace(tzinfo=UTC)


def _package_sort_key(pkg: PackageItem) -> datetime:
    """Return a UTC-normalized datetime for chronological package ordering."""
    if not pkg.received_utc:
        return _MIN_UTC
    try:
        parsed = datetime.fromisoformat(pkg.received_utc)
    except ValueError:
        return _MIN_UTC
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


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
    _attr_attribution = ATTRIBUTION
    _attr_translation_key = "packages"
    _attr_native_unit_of_measurement = "packages"
    _attr_state_class = SensorStateClass.MEASUREMENT

    # Exclude the full packages list from the recorder DB to prevent state-attribute
    # bloat/16 KiB truncation while keeping latest_package and count history recorded.
    _unrecorded_attributes = frozenset({"packages"})

    def __init__(self, coordinator: BuildingLinkCoordinator) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_packages"
        device_name = (
            entry.data.get(CONF_PROPERTY_NAME)
            or f"BuildingLink ({entry.data[CONF_USERNAME]})"
        )
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=device_name,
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
        items = list(self.coordinator.data or [])
        packages = [pkg.to_dict() for pkg in items]
        attrs: dict[str, Any] = {"packages": packages}
        if items:
            latest = max(items, key=_package_sort_key)
            attrs["latest_package"] = latest.to_dict()
        return attrs
