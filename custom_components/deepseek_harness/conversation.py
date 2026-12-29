"""Conversation agent that routes HA Assist / voice to DeepSeek Harness.

Mirrors the role ha-claw's ``FallbackConversationAgent`` plays: it registers
itself as an Assist agent so that talking to HA (typed or via Whisper + Piper)
is forwarded to the DSH runtime and the reply streams back as TTS speech.
"""

from __future__ import annotations

import asyncio
import logging
import time

from homeassistant.components import conversation
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent

from .const import DOMAIN
from .dsh_client import DSHBusyError, DSHClientError

_LOGGER = logging.getLogger(__name__)

# 后台任务（只对微信通道生效）：仅显式前缀（「后台」「异步」「慢慢来」「不着急」）
# 才转异步，避免日常短句（总结/分析/对比…）被误判为长任务而变慢。
# 短任务不命中，仍走原来的同步路径。
_ASYNC_PREFIXES = ("后台", "异步", "慢慢来", "不着急")
_ASYNC_MAX_WAIT = 15 * 60
_ASYNC_POLL_INTERVAL = 5
# session_result 连续返回 unknown 的容忍次数：超过即认为查询失败，不再误报「任务没结束」
_ASYNC_MAX_UNKNOWN = 6


def _wechat_target(conversation_id: str) -> str | None:
    """``wechat:<account>:<user>`` -> ``<user>``；不是 IM 会话则返回 None。"""
    if not conversation_id or not conversation_id.startswith("wechat:"):
        return None
    parts = conversation_id.split(":", 2)
    if len(parts) == 3 and parts[2]:
        return parts[2]
    return None


def _looks_like_long_task(text: str) -> bool:
    """保守判断：只认显式前缀，宁可少转异步，也不要让快问答变慢。"""
    body = (text or "").strip()
    if not body:
        return False
    return body.startswith(_ASYNC_PREFIXES)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities,
) -> None:
    """Set up the conversation agent from a config entry."""
    async_add_entities([DeepseekConversationAgent(hass, entry)])


class DeepseekConversationAgent(
    conversation.ConversationEntity,
    conversation.AbstractConversationAgent,
):
    """Assist agent backed by the DeepSeek Harness runtime."""

    _attr_has_entity_name = True

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._attr_name = "DeepSeek Harness"
        self._attr_unique_id = entry.entry_id

    @property
    def supported_languages(self) -> str:
        """Support all languages.

        上游 0.2.14 这里返回 None，会让 HA 的 ``conversation/agent/list``
        在 ``language_util.matches()`` 里 ``for tag in None`` 抛 TypeError
        （"NoneType object is not iterable"），进而让所有选 agent 的下拉框
        （Assist、集成配置页）全部空白。按 HA 契约必须返回 MATCH_ALL。
        """
        return MATCH_ALL

    async def async_added_to_hass(self) -> None:
        """Register this agent with the conversation subsystem."""
        await super().async_added_to_hass()
        conversation.async_set_agent(self.hass, self.entry, self)

    async def async_process(
        self, user_input: conversation.ConversationInput
    ) -> conversation.ConversationResult:
        """Process a single Assist turn by forwarding it to DSH."""
        client: DSHClient = self.hass.data[DOMAIN][self.entry.entry_id]["client"]
        # 多轮会话：conversation_id 即 DSH sessionId，跨轮保留上下文。
        # 首轮 conversation_id 为空，add-on 会新建/复用会话并回传 sessionId，
        # 作为后续轮次的 conversation_id。
        # HA 2026 首轮就给一个 ULID 型 conversation_id（不是 DSH 会话 id）。
        # 只有形如 "session-..." 的才是 DSH 会话，其余一律当首轮处理。
        #
        # 但 IM 通道（cn_im_hub 等）每轮都传同一个固定 id（如
        # "wechat:<账号>:<用户>"），从不回传 sessionId。若直接当首轮，
        # 每条微信消息都会新建一个 DSH 会话：没有上下文，还会刷爆会话列表。
        # 因此这里维护一张「外部 conversation_id -> DSH sessionId」映射。
        store = self.hass.data.setdefault(DOMAIN, {}).setdefault(self.entry.entry_id, {})
        conv_map: dict[str, str] = store.setdefault("conversation_sessions", {})
        raw_cid = user_input.conversation_id
        key = str(raw_cid) if raw_cid else ""

        # 微信通道：长任务转后台（回执 + 完成推送），短任务仍走同步。
        # 同步路径的 120s 桥接超时完全不变。
        wechat_user = _wechat_target(key)
        if wechat_user:
            pending = conv_map.get(key)
            if pending:
                try:
                    state = await client.session_result(pending)
                except Exception:  # noqa: BLE001 - 查询失败就当没有在跑
                    state = {}
                if state.get("status") == "pending":
                    return self._receipt(
                        user_input,
                        "上一个后台任务还在跑，跑完我直接把结果发你，这条先不处理。",
                    )
            if _looks_like_long_task(user_input.text):
                if await self._start_background(client, conv_map, key, wechat_user, user_input.text):
                    return self._receipt(
                        user_input,
                        "收到，这个我放后台跑了，完成后直接把结果发到微信（可能要几分钟）。",
                    )

        if key.startswith("session-"):
            cid: str | None = key
        elif key:
            cid = conv_map.get(key)
        else:
            cid = None

        session_id: str | None = None
        try:
            text, session_id = await client.chat_session(user_input.text, cid)
        except DSHBusyError:
            _LOGGER.info("DSH session chat busy (another request in flight)")
            text = "DeepSeek Harness 正忙，请稍后再试。"
        except DSHClientError as err:
            _LOGGER.warning("DSH session chat failed: %s", err)
            text = f"抱歉，DeepSeek Harness 暂时无法响应：{err}"

        # 把本轮真正的 DSH 会话记到外部 id 上，供下一轮复用。
        # 只记 "session-..."，避免把 "wechat:..." 这类外部 id 写回映射。
        if (
            session_id
            and session_id.startswith("session-")
            and key
            and not key.startswith("session-")
        ):
            conv_map[key] = session_id
            # 防止长期运行无限增长：只保留最近 200 条。
            if len(conv_map) > 200:
                for stale in list(conv_map)[:-200]:
                    conv_map.pop(stale, None)

        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(text)
        return conversation.ConversationResult(
            response=response,
            conversation_id=session_id or user_input.conversation_id,
        )

    # ---- 后台任务（异步） ----

    def _receipt(
        self, user_input: conversation.ConversationInput, text: str
    ) -> conversation.ConversationResult:
        """立刻回执：不改变 conversation_id，后续消息还进同一条微信线程。"""
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_speech(text)
        return conversation.ConversationResult(
            response=response,
            conversation_id=user_input.conversation_id,
        )

    async def _start_background(
        self,
        client: DSHClient,
        conv_map: dict[str, str],
        key: str,
        wechat_user: str,
        text: str,
    ) -> bool:
        """把消息异步提交给 DSH；成功则返回 True。"""
        try:
            session_id, _ = await client.chat_session_async(text, conv_map.get(key))
        except DSHClientError as err:
            _LOGGER.warning("DSH 异步提交失败，回退同步路径: %s", err)
            return False
        if not session_id:
            return False
        conv_map[key] = session_id
        tasks: set[asyncio.Task] = self.hass.data[DOMAIN][self.entry.entry_id].setdefault(
            "background_tasks", set()
        )
        task = asyncio.create_task(self._deliver(client, session_id, wechat_user))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return True

    async def _deliver(
        self,
        client: DSHClient,
        session_id: str,
        wechat_user: str,
    ) -> None:
        """轮询 DSH 后台任务结果，跑完主动推到微信。"""
        deadline = time.monotonic() + _ASYNC_MAX_WAIT
        unknown = 0
        while time.monotonic() < deadline:
            await asyncio.sleep(_ASYNC_POLL_INTERVAL)
            try:
                state = await client.session_result(session_id)
            except Exception as err:  # noqa: BLE001 - 单次查询失败要记录并重试，不能打断任务
                _LOGGER.warning("后台任务结果查询异常: %s", err)
                unknown += 1
                if unknown >= _ASYNC_MAX_UNKNOWN:
                    await self._push_wechat(
                        wechat_user,
                        "后台任务的查询结果失败，暂时拿不到结果；可以稍后在 DSH 面板查看。",
                    )
                    return
                continue
            status = state.get("status") if isinstance(state, dict) else None
            if status == "done":
                result = (state.get("text") or "").strip()
                await self._push_wechat(
                    wechat_user, result or "后台任务跑完了，但没拿到文字结果。"
                )
                return
            if status == "error":
                await self._push_wechat(
                    wechat_user,
                    f"后台任务失败：{state.get('error') or '未知错误'}",
                )
                return
            if status == "unknown":
                # 网络抖动 / DSH 重启 / 结果过期（404）等：计数，超过阈值告知查询失败，
                # 不把「查不到」误报成「任务没结束」。
                unknown += 1
                if unknown >= _ASYNC_MAX_UNKNOWN:
                    await self._push_wechat(
                        wechat_user,
                        "后台任务的查询结果失败，暂时拿不到结果；可以稍后在 DSH 面板查看。",
                    )
                    return
                continue
            unknown = 0
        await self._push_wechat(
            wechat_user,
            "后台任务超过 15 分钟还没结束，我先不打扰了；要看进度可以去 DSH 面板。",
        )

    async def _push_wechat(self, wechat_user: str, text: str) -> None:
        """用 cn_im_hub 的 send_message 把结果发回微信（HA 内部服务调用，不经过桥接）。"""
        if not self.hass.services.has_service("cn_im_hub", "send_message"):
            _LOGGER.warning("cn_im_hub.send_message 不存在，后台结果发不出去")
            return
        try:
            await self.hass.services.async_call(
                "cn_im_hub",
                "send_message",
                {
                    "channel": "wechat/user_id",
                    "target": wechat_user,
                    "message": (text or "").strip()[:1500],
                },
                blocking=True,
            )
            _LOGGER.info("后台任务结果已推到微信")
        except Exception as err:  # noqa: BLE001 - 推送失败只记日志
            _LOGGER.warning("后台结果推送微信失败: %s", err)
