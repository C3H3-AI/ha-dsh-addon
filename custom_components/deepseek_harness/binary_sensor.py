"""Diagnostic binary sensors for DeepSeek Harness."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .dsh_client import DSHClient

SCAN_INTERVAL = timedelta(seconds=30)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the diagnostic binary sensors."""
    client: DSHClient = hass.data[DOMAIN][entry.entry_id]["client"]
    async_add_entities(
        [
            DSHDshReachableBinarySensor(entry, client),
            DSHUpdateInProgressBinarySensor(entry, client),
        ]
    )


class _DSHBinarySensor(BinarySensorEntity):
    """Common device plumbing for the DSH diagnostic binary sensors."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: ConfigEntry,
        client: DSHClient,
        description: BinarySensorEntityDescription,
    ) -> None:
        self._entry = entry
        self._client = client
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

    def __init__(self, entry: ConfigEntry, client: DSHClient) -> None:
        super().__init__(
            entry,
            client,
            BinarySensorEntityDescription(
                key="dsh_reachable",
                translation_key="dsh_reachable",
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )

    async def async_update(self) -> None:
        """Poll the add-on status endpoint."""
        status = await self._client.status()
        self._attr_is_on = bool(status.get("online"))
        self._attr_available = bool(status.get("reachable"))
        self._attr_extra_state_attributes = {
            key: value
            for key, value in status.items()
            if key not in ("online", "reachable")
        }


class DSHUpdateInProgressBinarySensor(_DSHBinarySensor):
    """True while an in-place DSH update is installing."""

    def __init__(self, entry: ConfigEntry, client: DSHClient) -> None:
        super().__init__(
            entry,
            client,
            BinarySensorEntityDescription(
                key="update_in_progress",
                translation_key="update_in_progress",
                entity_category=EntityCategory.DIAGNOSTIC,
            ),
        )

    async def async_update(self) -> None:
        """Read the bridge's update result endpoint."""
        result = await self._client.update_result()
        self._attr_is_on = result.get("status") == "installing"
        self._attr_available = bool(result.get("reachable"))
        self._attr_extra_state_attributes = {
            key: value
            for key, value in result.items()
            if key not in ("status", "reachable")
        }
