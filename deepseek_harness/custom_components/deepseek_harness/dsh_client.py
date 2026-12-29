"""HTTP client bridging Home Assistant to the DeepSeek Harness add-on API.

The add-on (ha-dsh-addon) exposes a small, stable HTTP API
(``/api/session``, ``/api/status``, ``/api/restart``) that
wraps the volatile DSH runtime. This client only depends on that stable
contract, so upstream DSH breaking changes only require updating the add-on,
never this component.

``chat_session`` walks the multi-turn session relay (DSH session memory);
uses the multi-turn session relay (/api/session), keeping the DSH sessionId
as the HA conversation_id so context survives across turns.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)


class DSHClientError(Exception):
    """Raised when communication with the DSH add-on fails."""


class DSHBusyError(DSHClientError):
    """The bridge rejected the request because it is already handling one."""


class DSHClient:
    """Thin async client for the DSH add-on bridge API."""

    def __init__(
        self,
        base_url: str,
        session: aiohttp.ClientSession | None = None,
        timeout: int = 180,
        api_token: str | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._session = session
        self._timeout = timeout
        self._owned = session is None
        self._api_token = api_token

    def _headers(self) -> dict[str, str]:
        """Return headers, attaching the shared API token when configured."""
        headers: dict[str, str] = {}
        if self._api_token:
            headers["Authorization"] = f"Bearer {self._api_token}"
        return headers

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def close(self) -> None:
        """Close the underlying session if we own it."""
        if self._owned and self._session is not None:
            await self._session.close()
            self._session = None

    async def chat_session(
        self,
        message: str,
        session_id: str | None = None,
    ) -> tuple[str, str | None]:
        """Send a message to a DSH session and return (text, sessionId).

        ``session_id`` of None lets the add-on reuse/create a session and
        returns the generated ``sessionId`` as the next turn conversation id.
        """
        session = await self._get_session()
        payload: dict[str, Any] = {"message": message}
        if session_id:
            payload["session"] = session_id
        try:
            async with asyncio.timeout(self._timeout):
                async with session.post(
                    f"{self._base_url}/api/session",
                    json=payload,
                    headers=self._headers(),
                ) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        if resp.status == 401:
                            raise DSHClientError(
                                "DSH 返回 401：API token 不匹配，请在 addon 与集成配置中填入相同的 api_token"
                            )
                        if resp.status == 429:
                            raise DSHBusyError(
                                "DSH 正忙（已有请求在处理中），请稍后再试"
                            )
                        raise DSHClientError(
                            f"DSH 返回 {resp.status}: {body[:200]}"
                        )
                    data = await resp.json()
                    return data.get("text", ""), data.get("sessionId")
        except asyncio.TimeoutError as err:
            raise DSHClientError("DSH 响应超时") from err
        except aiohttp.ClientError as err:
            raise DSHClientError(f"无法连接 DSH：{err}") from err

    async def chat_session_async(
        self,
        message: str,
        session_id: str | None = None,
    ) -> tuple[str | None, str | None]:
        """提交一条消息到 DSH 会话，不等回复，返回 (sessionId, None)。

        桥接侧会立刻回 202，真正的中继在后台跑（默认 15 分钟），
        结果用 :meth:`session_result` 轮询。sync 路径的 120s 不变。
        """
        session = await self._get_session()
        payload: dict[str, Any] = {"message": message, "async": True}
        if session_id:
            payload["session"] = session_id
        try:
            async with asyncio.timeout(30):
                async with session.post(
                    f"{self._base_url}/api/session",
                    json=payload,
                    headers=self._headers(),
                ) as resp:
                    if resp.status != 202:
                        body = await resp.text()
                        if resp.status == 401:
                            raise DSHClientError("DSH 返回 401：API token 不匹配")
                        raise DSHClientError(f"DSH 异步提交返回 {resp.status}: {body[:200]}")
                    data = await resp.json()
                    return data.get("sessionId"), None
        except asyncio.TimeoutError as err:
            raise DSHClientError("DSH 异步提交超时") from err
        except aiohttp.ClientError as err:
            raise DSHClientError(f"无法连接 DSH：{err}") from err

    async def session_result(self, session_id: str) -> dict[str, Any]:
        """查询异步任务结果：{status: pending|done|error|unknown, text, error}。"""
        session = await self._get_session()
        try:
            async with asyncio.timeout(15):
                async with session.get(
                    f"{self._base_url}/api/session/result",
                    params={"sessionId": session_id},
                    headers=self._headers(),
                ) as resp:
                    if resp.status == 404:
                        return {"status": "unknown"}
                    if resp.status != 200:
                        return {"status": "unknown", "error": f"HTTP {resp.status}"}
                    data = await resp.json()
                    return data if isinstance(data, dict) else {"status": "unknown"}
        except (asyncio.TimeoutError, aiohttp.ClientError) as err:
            return {"status": "unknown", "error": str(err)}

    async def status(self) -> dict[str, Any]:
        """Return runtime status dict; always includes ``online`` and ``reachable``.

        ``reachable`` says whether the bridge itself answered with HTTP 200.
        ``online`` is the bridge's verdict about the DSH web runtime.  The two
        differ when the bridge is up but DSH is down; entities must use
        ``reachable`` for ``available`` so a dead bridge shows as unavailable
        instead of as a permanently "offline" entity.
        """
        session = await self._get_session()
        try:
            async with asyncio.timeout(10):
                async with session.get(
                    f"{self._base_url}/api/status", headers=self._headers()
                ) as resp:
                    if resp.status != 200:
                        return {
                            "online": False,
                            "reachable": False,
                            "error": f"status {resp.status}",
                        }
                    data = await resp.json()
                    if isinstance(data, dict):
                        data.setdefault("reachable", True)
                    return data
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            return {"online": False, "reachable": False, "error": str(err)}

    async def update_status(self) -> dict[str, Any]:
        """Return DSH update info (current/latest/next, vendor in use)."""
        session = await self._get_session()
        try:
            async with asyncio.timeout(20):
                async with session.get(
                    f"{self._base_url}/api/update/status",
                    headers=self._headers(),
                ) as resp:
                    if resp.status != 200:
                        return {"ok": False, "error": f"status {resp.status}"}
                    return await resp.json()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            return {"ok": False, "error": str(err)}

    async def update_result(self) -> dict[str, Any]:
        """Return the add-on's last/current update result (``status`` key).

        ``reachable`` distinguishes a bridge that answered from a transport
        failure (which returns ``status: unknown`` plus ``reachable: False``).
        """
        session = await self._get_session()
        try:
            async with asyncio.timeout(10):
                async with session.get(
                    f"{self._base_url}/api/update/result",
                    headers=self._headers(),
                ) as resp:
                    if resp.status != 200:
                        return {
                            "status": "unknown",
                            "reachable": False,
                            "error": f"status {resp.status}",
                        }
                    data = await resp.json()
                    if isinstance(data, dict):
                        data.setdefault("reachable", True)
                    return data
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            return {"status": "unknown", "reachable": False, "error": str(err)}

    async def list_sessions(self) -> list[dict[str, Any]]:
        """Ask the bridge for known DSH sessions (empty if not supported).

        The bridge does not expose a sessions endpoint yet; when it answers
        non-200 / non-JSON we return an empty list instead of failing the
        service call.
        """
        session = await self._get_session()
        try:
            async with asyncio.timeout(10):
                async with session.get(
                    f"{self._base_url}/api/sessions", headers=self._headers()
                ) as resp:
                    if resp.status != 200:
                        return []
                    data = await resp.json()
                    return data.get("sessions", []) if isinstance(data, dict) else []
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return []

    async def trigger_update(self, channel: str = "next") -> dict[str, Any]:
        """Ask the add-on to update the DSH runtime in place.

        The add-on runs npm install into /data/dsh/vendor and swaps it
        atomically; it restarts DSH itself when it succeeds.
        """
        session = await self._get_session()
        try:
            async with asyncio.timeout(300):
                async with session.post(
                    f"{self._base_url}/api/update",
                    json={"channel": channel},
                    headers=self._headers(),
                ) as resp:
                    body = await resp.text()
                    # 桥接层成功时返回 202 Accepted（后台异步执行）；429 表示已在更新
                    if resp.status not in (200, 202):
                        return {"ok": False, "error": f"status {resp.status}: {body[:200]}"}
                    try:
                        return await resp.json()
                    except Exception:  # noqa: BLE001 - non-JSON body is tolerable
                        return {"ok": True, "raw": body[:200]}
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            return {"ok": False, "error": str(err)}

    async def restart(self) -> bool:
        """Ask the add-on to restart the DSH runtime."""
        session = await self._get_session()
        try:
            async with asyncio.timeout(30):
                async with session.post(
                    f"{self._base_url}/api/restart", headers=self._headers()
                ) as resp:
                    return resp.status == 200
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False
