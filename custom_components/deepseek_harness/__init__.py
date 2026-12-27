"""DeepSeek Harness integration: bridges Home Assistant to the DSH add-on.

Architecture (A+B):
  * A (base): the DSH add-on connects to HA via the native MCP Server, so the
    agent can read/control real devices. This is configuration only.
  * B (this shell): a custom_component that gives HA a native face for DSH -
    an Assist conversation agent, entities, services and (later) a panel.
    It talks to the add-on through a small stable HTTP bridge API, never to
    DSH's volatile RC internals directly.

Services (registered in ``async_setup_entry``):
  * ``deepseek_harness.ask``            — send a message, get the reply
  * ``deepseek_harness.new_session``    — reset / start a fresh session
  * ``deepseek_harness.list_sessions``  — ask the bridge for sessions
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

import aiohttp
import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse

from .const import (
    CONF_API_TOKEN,
    CONF_HOST,
    CONF_PORT,
    CONF_TIMEOUT,
    DEFAULT_HOST,
    DEFAULT_TIMEOUT,
    DOMAIN,
)
from .coordinator import DSHStatusCoordinator, DSHUpdateInfoCoordinator
from .dsh_client import DSHBusyError, DSHClient, DSHClientError

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["binary_sensor", "button", "conversation", "sensor"]

SERVICE_ASK = "ask"
SERVICE_NEW_SESSION = "new_session"
SERVICE_LIST_SESSIONS = "list_sessions"

ATTR_MESSAGE = "message"
ATTR_SESSION = "session"
ATTR_CONVERSATION_ID = "conversation_id"

_ASK_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_MESSAGE): str,
        vol.Optional(ATTR_SESSION): str,
    }
)
_NEW_SESSION_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONVERSATION_ID): str,
    }
)


async def _detect_addon_host(hass: HomeAssistant) -> str | None:
    """通过 Supervisor API 自动检测 DSH addon 的真实 hostname。

    HA Supervisor 为每个 addon 生成的 DNS 名 = slug.replace('_', '-')，
    而 slug = <仓库ID>_<addon名>。同一仓库在所有机器上仓库 ID 一致，
    但不同仓库（如官方仓库 vs 第三方仓库）的 ID 不同，导致默认值
    ``DEFAULT_HOST = "deepseek_harness"`` 在第三方仓库环境下解析失败。
    本函数通过 Supervisor API 遍历已安装 addon，找到 slug 中包含
    ``deepseek_harness`` 的条目，反向推导出正确的 hostname。
    """
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return None
    try:
        async with aiohttp.ClientSession() as session:
            headers = {"Authorization": f"Bearer {token}"}
            async with session.get(
                "http://supervisor/addons", headers=headers, timeout=5
            ) as resp:
                if resp.status != 200:
                    _LOGGER.debug(
                        "Supervisor API returned %s, cannot auto-detect hostname",
                        resp.status,
                    )
                    return None
                data = await resp.json()
                for addon in data.get("data", {}).get("addons", []):
                    slug = addon.get("slug", "")
                    if "deepseek_harness" in slug and slug != "deepseek_harness":
                        detected = slug.replace("_", "-")
                        _LOGGER.info(
                            "Auto-detected DSH addon hostname: %s (slug=%s)",
                            detected,
                            slug,
                        )
                        return detected
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        _LOGGER.debug("Failed to detect addon hostname via Supervisor API: %s", exc)
    return None


def _entry_data(hass: HomeAssistant) -> dict[str, Any]:
    return hass.data.get(DOMAIN, {})


def _client_for_call(hass: HomeAssistant) -> DSHClient | None:
    """Pick a configured entry's client for a service call."""
    for data in hass.data.get(DOMAIN, {}).values():
        client = data.get("client")
        if client is not None:
            return client
    return None


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up DeepSeek Harness from a config entry."""
    host = entry.data[CONF_HOST]
    port = entry.data[CONF_PORT]

    # 自动检测真实 addon hostname（解决不同仓库前缀的 slug 问题）
    # ⚠️ Supervisor API 的 SUPERVISOR_TOKEN 用法在 HA 2026.12 起被弃用
    # （2027.6 起失效），因此只在 host 仍是默认值时才探测；已显式配置就不调。
    detected = await _detect_addon_host(hass) if host == DEFAULT_HOST else None
    if detected and detected != host:
        _LOGGER.warning(
            "DSH addon hostname auto-detected as '%s' but configured as '%s'. "
            "Using detected hostname. Update your config entry to silence this warning.",
            detected,
            host,
        )
        host = detected

    timeout = entry.data.get(CONF_TIMEOUT, DEFAULT_TIMEOUT)
    api_token = entry.data.get(CONF_API_TOKEN) or None
    base_url = f"http://{host}:{port}"

    client = DSHClient(base_url, timeout=timeout, api_token=api_token)
    # Shared coordinators: one status/update_result poll per 30s cycle for all
    # entities, plus a slower (10 min) update-info poll for the version sensor.
    coordinator = DSHStatusCoordinator(hass, entry, client)
    update_info_coordinator = DSHUpdateInfoCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    await update_info_coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {
        "client": client,
        "coordinator": coordinator,
        "update_info_coordinator": update_info_coordinator,
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    _register_services(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        client = hass.data[DOMAIN].pop(entry.entry_id, {}).get("client")
        if client is not None:
            await client.close()
        if not hass.data.get(DOMAIN):
            hass.data.pop(DOMAIN, None)
            _unregister_services(hass)
    return unloaded


def _register_services(hass: HomeAssistant) -> None:
    """Register the DSH services (idempotent)."""

    async def async_handle_ask(call: ServiceCall) -> dict[str, Any]:
        client = _client_for_call(hass)
        if client is None:
            _LOGGER.warning("deepseek_harness.ask: no configured entry")
            return {"text": "", "sessionId": None, "error": "no configured entry"}
        try:
            text, session_id = await client.chat_session(
                call.data[ATTR_MESSAGE], call.data.get(ATTR_SESSION)
            )
        except DSHBusyError as err:
            _LOGGER.info("deepseek_harness.ask busy: %s", err)
            return {"text": "", "sessionId": None, "error": str(err), "busy": True}
        except DSHClientError as err:
            _LOGGER.warning("deepseek_harness.ask failed: %s", err)
            return {"text": "", "sessionId": None, "error": str(err)}
        hass.bus.async_fire(
            f"{DOMAIN}_ask_result",
            {"text": text, "sessionId": session_id},
        )
        return {"text": text, "sessionId": session_id}

    async def async_handle_new_session(call: ServiceCall) -> None:
        # The conversation agent keys its session on conversation_id; clearing
        # the stored id lets the next message start a fresh DSH session.
        _LOGGER.info(
            "deepseek_harness.new_session called (conversation_id=%s)",
            call.data.get(ATTR_CONVERSATION_ID),
        )
        hass.bus.async_fire(
            f"{DOMAIN}_new_session",
            {ATTR_CONVERSATION_ID: call.data.get(ATTR_CONVERSATION_ID)},
        )

    async def async_handle_list_sessions(call: ServiceCall) -> dict[str, Any]:
        client = _client_for_call(hass)
        if client is None:
            return {"sessions": [], "error": "no configured entry"}
        sessions = await client.list_sessions()
        return {"sessions": sessions}

    # supports_response=OPTIONAL: a caller can get the reply back with
    # ``response_variable`` while a fire-and-forget call still works.
    hass.services.async_register(
        DOMAIN,
        SERVICE_ASK,
        async_handle_ask,
        schema=_ASK_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_NEW_SESSION, async_handle_new_session, schema=_NEW_SESSION_SCHEMA
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LIST_SESSIONS,
        async_handle_list_sessions,
        supports_response=SupportsResponse.OPTIONAL,
    )


def _unregister_services(hass: HomeAssistant) -> None:
    """Remove the DSH services when the last entry unloads."""
    for service in (SERVICE_ASK, SERVICE_NEW_SESSION, SERVICE_LIST_SESSIONS):
        if hass.services.has_service(DOMAIN, service):
            hass.services.async_remove(DOMAIN, service)
