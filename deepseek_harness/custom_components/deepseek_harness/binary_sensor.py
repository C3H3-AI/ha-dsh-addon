"""Diagnostic binary sensors for DeepSeek Harness."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DSHStatusCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the diagnostic binary sensors."""
    coordinator: DSHStatusCoordinator = hass.data[DOMAIN][entry.entry_id]["coordinator"]
    async_add_entities(
        [
            DSHDshReachableBinarySensor(entry, coordinator),
            DSHUpdateInProgressBinarySensor(entry, coordinator),
        ]
    )


class _DSHBinarySensor(CoordinatorEntity[DSHStatusCoordinator], BinarySensorEntity):
    """Common device plumbing for the DSH diagnostic binary sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        coordinator: DSHStatusCoordinator,
        description: BinarySensorEntityDescription,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self.entity_description = description
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="DeepSeek Harness",
            manufacturer="DeepSeek",
            model="Harness",
        )


class DSHDshReachableBinarySensor(_DSHBinarySensor):
    """True when the DSH web runtime is reachable behind the bridge.

    Mirrors the body's ``online`` flag: a bridge that is up while DSH is down
    must read as off, not as healthy.
    """

    def __init__(self, entry: ConfigEntry, coordinator: DSHStatusCoordinator) -> None:
        super().__init__(
            entry,
            coordinator,
            BinarySensorEntityDescription(
                key="dsh_reachable",
                translation_key="dsh_reachable",
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )

    @property
    def _status(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("status") or {}

    @property
    def is_on(self) -> bool:
        return bool(self._status.get("online"))

    @property
    def available(self) -> bool:
        return bool(self._status.get("reachable"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self._status.items()
            if key not in ("online", "reachable")
        }


class DSHUpdateInProgressBinarySensor(_DSHBinarySensor):
    """True while an in-place DSH update is installing."""

    def __init__(self, entry: ConfigEntry, coordinator: DSHStatusCoordinator) -> None:
        super().__init__(
            entry,
            coordinator,
            BinarySensorEntityDescription(
                key="update_in_progress",
                translation_key="update_in_progress",
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )

    @property
    def _result(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("update_result") or {}

    @property
    def is_on(self) -> bool:
        return self._result.get("status") == "installing"

    @property
    def available(self) -> bool:
        return bool(self._result.get("reachable"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self._result.items()
            if key not in ("status", "reachable")
        }