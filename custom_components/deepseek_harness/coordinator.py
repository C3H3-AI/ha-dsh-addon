"""Shared polling coordinators for the DeepSeek Harness integration.

Before this module, ``sensor.runtime_status`` and ``binary_sensor.dsh_reachable``
each called ``/api/status`` on their own 30 s timer (two identical HTTP calls per
cycle) and ``binary_sensor.update_in_progress`` called ``/api/update/result``.
The coordinator polls once per cycle and every entity reads the shared snapshot.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN
from .dsh_client import DSHClient

import logging

_LOGGER = logging.getLogger(__name__)

STATUS_UPDATE_INTERVAL = timedelta(seconds=30)
# npm view is a network call; it does not need a 30 s cadence.
UPDATE_INFO_UPDATE_INTERVAL = timedelta(minutes=10)


class DSHStatusCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls /api/status + /api/update/result once per cycle."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: DSHClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_status",
            update_interval=STATUS_UPDATE_INTERVAL,
        )
        self.client = client
        self.entry = entry

    async def _async_update_data(self) -> dict[str, Any]:
        status = await self.client.status()
        result = await self.client.update_result()
        return {"status": status, "update_result": result}


class DSHUpdateInfoCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls /api/update/status (current / latest / next) every 10 minutes."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: DSHClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_update_info",
            update_interval=UPDATE_INFO_UPDATE_INTERVAL,
        )
        self.client = client
        self.entry = entry

    async def _async_update_data(self) -> dict[str, Any]:
        return await self.client.update_status()