"""Diagnostics support for DeepSeek Harness.

Provides the data behind the Home Assistant "Download diagnostics" button on
the integration entry: a redacted snapshot of the bridge/update state and the
coordinator payloads.  The API token is never included.
"""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


def _redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of ``data`` with credential-like keys blanked out."""
    redacted: dict[str, Any] = {}
    for key, value in data.items():
        low = key.lower()
        if any(part in low for part in ("token", "secret", "password", "key")):
            redacted[key] = "**REDACTED**" if value else value
        else:
            redacted[key] = value
    return redacted


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a DeepSeek Harness config entry."""
    stored = hass.data.get(DOMAIN, {}).get(entry.entry_id, {})
    coordinator = stored.get("coordinator")
    update_info = stored.get("update_info_coordinator")
    return {
        "entry": {
            "title": entry.title,
            "state": str(entry.state),
            "data": _redact_mapping(dict(entry.data)),
        },
        "status": (coordinator.data if coordinator else None),
        "update_info": (update_info.data if update_info else None),
    }
