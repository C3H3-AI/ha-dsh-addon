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
# Right after an add-on restart the web runtime / npm view is still warming up.
# Retry the update-info poll shortly instead of waiting a full interval so the
# version sensor recovers on its own.
UPDATE_INFO_RETRY_INTERVAL = timedelta(minutes=1)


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

    async def async_config_entry_first_refresh(self) -> None:
        """First refresh that tolerates a transient failure.

        The base implementation raises ``ConfigEntryNotReady`` on the first
        refresh error, so a momentary timeout right after the add-on restarts
        leaves the version sensor unavailable until the next full interval.
        Here we fall back to an empty snapshot and retry on the short interval
        when the result is not OK, so setup and entity registration never fail.
        """
        try:
            await super().async_config_entry_first_refresh()
        except Exception as err:  # noqa: BLE001 - transient add-on warm-up
            _LOGGER.warning(
                "DSH update info first refresh failed (will retry shortly): %s",
                err,
            )
            self.data = self.data or {}

    async def _async_update_data(self) -> dict[str, Any]:
        result = await self.client.update_status()
        # If the add-on could not answer (warming up, bridge down), poll again
        # in a minute instead of waiting the full 10-minute interval.
        self.update_interval = (
            UPDATE_INFO_UPDATE_INTERVAL
            if isinstance(result, dict) and result.get("ok") is not False
            else UPDATE_INFO_RETRY_INTERVAL
        )
        return result
