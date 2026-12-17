"""Config flow for DeepSeek Harness."""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import _detect_addon_host
from .const import (
    CONF_API_TOKEN,
    CONF_HOST,
    CONF_PORT,
    CONF_TIMEOUT,
    DEFAULT_HOST,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from .dsh_client import DSHClient

_LOGGER = logging.getLogger(__name__)


async def _validate_input(
    hass, user_input: dict
) -> dict[str, str]:
    """Try to reach the add-on bridge with the given settings.

    Returns an ``errors`` dict for the config flow (empty when valid).
    """
    errors: dict[str, str] = {}
    host = user_input.get(CONF_HOST, "").strip()
    if not host:
        # 用户没填时交给 Supervisor 自动探测（第三方仓库 slug 带前缀，
        # 默认值 deepseek_harness 在那种环境下解析不到）。
        host = await _detect_addon_host(hass) or ""
        if not host:
            errors[CONF_HOST] = "cannot_connect"
            return errors
        user_input[CONF_HOST] = host
    port = user_input.get(CONF_PORT, DEFAULT_PORT)
    if not isinstance(port, int) or not (1 <= port <= 65535):
        errors[CONF_PORT] = "invalid_port"
        return errors

    client = DSHClient(
        f"http://{host}:{port}",
        session=async_get_clientsession(hass),
        timeout=10,
        api_token=user_input.get(CONF_API_TOKEN) or None,
    )
    status = await client.status()
    if not status.get("online"):
        # 默认主机名在第三方仓库下解析不到；尝试 Supervisor 探测到的真实
        # hostname 再校验一次，成功则回写 user_input 让保存的 host 正确。
        if host == DEFAULT_HOST:
            detected = await _detect_addon_host(hass)
            if detected and detected != host:
                retry = DSHClient(
                    f"http://{detected}:{port}",
                    session=async_get_clientsession(hass),
                    timeout=10,
                    api_token=user_input.get(CONF_API_TOKEN) or None,
                )
                retry_status = await retry.status()
                if retry_status.get("online"):
                    user_input[CONF_HOST] = detected
                    return errors
        errors["base"] = "cannot_connect"
        return errors
    return errors


class DeepseekConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the config flow for DeepSeek Harness."""

    VERSION = 1

    async def async_step_user(self, user_input=None) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _validate_input(self.hass, user_input)
            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"DeepSeek Harness ({user_input[CONF_HOST]})",
                    data=user_input,
                )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=DEFAULT_HOST): str,
                vol.Required(CONF_PORT, default=DEFAULT_PORT): int,
                vol.Required(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): int,
                vol.Optional(CONF_API_TOKEN, default=""): str,
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=data_schema, errors=errors
        )

    async def async_step_reconfigure(self, user_input=None) -> FlowResult:
        """Handle reconfiguration from the HA UI."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _validate_input(self.hass, user_input)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    data=user_input,
                    title=f"DeepSeek Harness ({user_input[CONF_HOST]})",
                )

        data_schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=entry.data.get(CONF_HOST, DEFAULT_HOST)): str,
                vol.Required(CONF_PORT, default=entry.data.get(CONF_PORT, DEFAULT_PORT)): int,
                vol.Required(CONF_TIMEOUT, default=entry.data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)): int,
                vol.Optional(CONF_API_TOKEN, default=entry.data.get(CONF_API_TOKEN, "")): str,
            }
        )
        return self.async_show_form(
            step_id="reconfigure", data_schema=data_schema, errors=errors
        )
