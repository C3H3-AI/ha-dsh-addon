"""Runtime status + update version sensors for DeepSeek Harness."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import DSHStatusCoordinator, DSHUpdateInfoCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the runtime status and version sensors."""
    data = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            DSHRuntimeSensor(entry, data["coordinator"]),
            DSHVersionSensor(entry, data["update_info_coordinator"]),
        ]
    )


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="DeepSeek Harness",
        manufacturer="DeepSeek",
        model="Harness",
    )


class DSHRuntimeSensor(CoordinatorEntity[DSHStatusCoordinator], SensorEntity):
    """Reports whether the DSH add-on API is reachable.

    ``/api/status`` always returns HTTP 200 — the real state is in the body
    (``online`` true/false).  The entity must therefore derive its
    ``available`` from the body, not from the HTTP call succeeding: otherwise a
    bridge that is up while DSH is down would look healthy.
    """

    _attr_has_entity_name = True
    _attr_name = "运行时状态"
    _attr_translation_key = "runtime_status"

    def __init__(self, entry: ConfigEntry, coordinator: DSHStatusCoordinator) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_runtime_status"
        self._attr_device_info = _device_info(entry)

    @property
    def _status(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("status") or {}

    @property
    def native_value(self) -> str:
        return "online" if self._status.get("online") else "offline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in self._status.items()
            if key not in ("online", "reachable")
        }

    @property
    def available(self) -> bool:
        # ``reachable`` says the bridge itself answered; ``online`` is the
        # bridge's verdict about DSH.  A dead bridge must show as unavailable,
        # not as a live entity with value "offline".
        return bool(self._status.get("reachable"))


class DSHVersionSensor(CoordinatorEntity[DSHUpdateInfoCoordinator], SensorEntity):
    """Current DSH runtime version, with latest/next as attributes."""

    _attr_has_entity_name = True
    _attr_translation_key = "dsh_version"
    _attr_icon = "mdi:package-up"

    def __init__(self, entry: ConfigEntry, coordinator: DSHUpdateInfoCoordinator) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_dsh_version"
        self._attr_device_info = _device_info(entry)

    @property
    def _info(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def native_value(self) -> str | None:
        return self._info.get("current")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        info = self._info
        return {
            "latest": info.get("latest"),
            "next": info.get("next"),
            "using_vendor": info.get("usingVendor"),
            "registry_reachable": info.get("registryReachable"),
        }

    @property
    def available(self) -> bool:
        info = self._info
        return bool(info) and info.get("ok") is not False