"""DingTalk (钉钉) 渠道。

支持两种接入模式：

**1. Webhook 模式（传统）** — 需要公网可访问的 HTTP 端点
   - 钉钉出站机器人 POST 消息到 webhook
   - 回复通过 sessionWebhook 回传
   - 依赖公网 IP 或内网穿透

**2. Stream 模式（推荐）** — 不需要公网 IP
   - 客户端主动建立 WebSocket 长连接到钉钉服务器
   - 支持双向通信：接收消息 + 主动推送消息
   - 使用 ``dingtalk-stream`` SDK
   - 需要 appKey + appSecret + robotCode

架构：
    inbound (stream/webhook)
        → DingTalkChannel → InboundGateway → bus:inbound
    outbound
        bus:outbound:dingtalk → OutboundForwarder → DingTalkChannel.send() → 钉钉 API
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time
from dataclasses import dataclass
from typing import Any

import aiohttp
from loguru import logger

from sagentclaw.channels.base import BaseChannel, InboundMessage, OutboundMessage


# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

DINGTALK_GETTOKEN_URL = "https://oapi.dingtalk.com/gettoken"
DINGTALK_ROBOT_SEND_URL = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"
DINGTALK_GROUP_SEND_URL = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


@dataclass
class DingTalkConfig:
    """钉钉渠道配置。"""

    # 钉钉应用凭证（Stream 模式和 API 发送都需要）
    app_key: str = ""
    app_secret: str = ""
    # 机器人编码（钉钉开放平台中配置的 robotCode，Stream 模式必需）
    robot_code: str = ""
    # 接入模式: "stream"（推荐，无公网IP）或 "webhook"（需公网）
    mode: str = "stream"
    # 出站机器人 Webhook 签名校验令牌（仅 webhook 模式需要）
    webhook_token: str = ""


# ---------------------------------------------------------------------------
# Access Token 管理
# ---------------------------------------------------------------------------


class AccessTokenManager:
    """钉钉 access_token 管理：缓存 + 自动刷新。

    Token 有效期 2 小时（7200s），在过期前 300s 自动刷新。
    """

    def __init__(self, app_key: str, app_secret: str) -> None:
        self._app_key = app_key
        self._app_secret = app_secret
        self._token: str = ""
        self._expires_at: float = 0
        self._lock = asyncio.Lock()

    async def get_token(self) -> str:
        """获取有效的 access_token（缓存或刷新）。"""
        if time.monotonic() >= self._expires_at - 300:
            async with self._lock:
                if time.monotonic() >= self._expires_at - 300:
                    await self._refresh()
        return self._token

    async def _refresh(self) -> None:
        """从钉钉 API 获取新的 access_token。"""
        async with aiohttp.ClientSession() as session:
            params = {
                "appkey": self._app_key,
                "appsecret": self._app_secret,
            }
            try:
                async with session.get(
                    DINGTALK_GETTOKEN_URL, params=params, timeout=aiohttp.ClientTimeout(total=10)
                ) as resp:
                    body = await resp.json()
                    if body.get("errcode") != 0:
                        raise RuntimeError(f"获取 access_token 失败: {body.get('errmsg', 'unknown')}")
                    self._token = body["access_token"]
                    expires_in = body.get("expires_in", 7200)
                    self._expires_at = time.monotonic() + expires_in
                    logger.debug("钉钉 access_token 已刷新，有效期 {}s", expires_in)
            except Exception as exc:
                logger.error("钉钉 access_token 刷新异常: {}", exc)
                raise


# ---------------------------------------------------------------------------
# Channel 实现
# ---------------------------------------------------------------------------


class DingTalkChannel(BaseChannel):
    """钉钉渠道适配器。

    处理钉钉机器人消息收发，支持：
    - sessionWebhook 回复
    - 钉钉服务端 API 主动推送
    """

    name = "dingtalk"
    display_name = "钉钉"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__(config)
        self.dt_config = DingTalkConfig(**(config or {}))
        self._http: aiohttp.ClientSession | None = None
        self._token_mgr: AccessTokenManager | None = None
        if self.dt_config.app_key and self.dt_config.app_secret:
            self._token_mgr = AccessTokenManager(self.dt_config.app_key, self.dt_config.app_secret)
        # conversationId → sessionWebhook 映射
        self._webhook_map: dict[str, str] = {}

    # -- 生命周期 ---------------------------------------------------------------

    async def start(self) -> None:
        self._http = aiohttp.ClientSession()
        await super().start()

    async def stop(self) -> None:
        if self._http is not None:
            await self._http.close()
            self._http = None
        await super().stop()

    # -- 身份解析 ---------------------------------------------------------------

    def extract_identity(self, message: InboundMessage) -> tuple[str, str]:
        """钉钉以 ``corpId:senderId`` 作为外部身份标识。

        在多租户场景下，同一员工 ID 在不同企业可能对应不同用户，
        因此需要拼接企业 ID 以确保唯一性。
        """
        corp_id = message.metadata.get("senderCorpId", "")
        sender_id = message.metadata.get("senderStaffId", "") or message.metadata.get("senderId", "") or message.sender_id
        if corp_id and sender_id:
            return self.name, f"{corp_id}:{sender_id}"
        return self.name, sender_id

    # -- 出站消息 ---------------------------------------------------------------

    async def send(self, message: OutboundMessage) -> None:
        """发送回复或主动消息。

        优先级：
        1. sessionWebhook（回复当前会话）
        2. 钉钉 Robot API（主动推送）
        """
        webhook_url = message.metadata.get(
            "sessionWebhook",
            self._webhook_map.get(message.chat_id, ""),
        )
        if webhook_url:
            await self._send_via_webhook(webhook_url, message.text)
        elif self._token_mgr is not None:
            await self._send_via_api(message)
        else:
            logger.warning(
                "无法发送钉钉消息 chat_id={}: 无 sessionWebhook 也无 API 凭证",
                message.chat_id,
            )

    async def send_delta(self, message: OutboundMessage) -> None:
        """钉钉不支持流式增量输出。"""
        return None

    # -- 内部方法 ---------------------------------------------------------------

    async def _send_via_webhook(self, webhook_url: str, text: str) -> None:
        """通过会话级别的 sessionWebhook 发送回复消息。"""
        if self._http is None:
            self._http = aiohttp.ClientSession()

        payload = {
            "msgtype": "text",
            "text": {"content": text},
        }
        try:
            async with self._http.post(
                webhook_url,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                body = await resp.text()
                if resp.status != 200:
                    logger.error("钉钉 webhook 发送失败 status={} body={}", resp.status, body)
                else:
                    logger.debug("钉钉 webhook 发送成功: {}", body)
        except Exception as exc:
            logger.error("钉钉 webhook 发送异常: {}", exc)
            raise

    async def _send_via_api(self, message: OutboundMessage) -> None:
        """通过钉钉 Robot API 主动发送消息。

        支持单聊和群聊两种场景。
        """
        if self._http is None:
            self._http = aiohttp.ClientSession()
        if self._token_mgr is None:
            logger.error("钉钉 API 发送失败: 未配置 appKey/appSecret")
            return

        try:
            token = await self._token_mgr.get_token()
        except Exception as exc:
            logger.error("获取钉钉 access_token 失败: {}", exc)
            return

        # 从 chat_id 推断目标类型:
        # 如果 chat_id 以 "cid" 开头，可能是 conversationId（群聊或单聊）
        # 单聊: 使用 robot oToMessages API 按 userIds 发送
        # 群聊: 使用 robot groupMessages API

        # 默认走单聊发送（通过 senderStaffId）
        recipients = [message.chat_id]
        headers = {
            "x-acs-dingtalk-access-token": token,
            "Content-Type": "application/json",
        }
        body = {
            "robotCode": self.dt_config.robot_code,
            "userIds": recipients,
            "msgKey": "sampleText",
            "msgParam": f'{{"content":"{message.text}"}}',
        }

        try:
            async with self._http.post(
                DINGTALK_ROBOT_SEND_URL,
                json=body,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                result = await resp.json()
                if resp.status != 200:
                    logger.error("钉钉 API 发送失败 status={} result={}", resp.status, result)
                else:
                    logger.debug("钉钉 API 发送成功: {}", result)
        except Exception as exc:
            logger.error("钉钉 API 发送异常: {}", exc)
            raise

    def register_webhook(self, conversation_id: str, webhook_url: str) -> None:
        """注册一个会话的 webhook URL。"""
        if webhook_url:
            self._webhook_map[conversation_id] = webhook_url


# ---------------------------------------------------------------------------
# 签名校验（仅 Webhook 模式）
# ---------------------------------------------------------------------------


def verify_webhook_signature(
    timestamp: str, sign: str, webhook_token: str
) -> bool:
    """校验钉钉出站机器人 Webhook 签名。"""
    if not webhook_token:
        return True
    if not timestamp or not sign:
        return False

    expected = hmac.new(
        webhook_token.encode("utf-8"),
        f"{timestamp}\n{webhook_token}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, sign.lower())


# ---------------------------------------------------------------------------
# Webhook 消息解析
# ---------------------------------------------------------------------------


def parse_dingtalk_inbound(body: dict[str, Any]) -> InboundMessage:
    """将钉钉出站机器人的 POST 请求体解析为 InboundMessage。"""
    msg_type = body.get("msgtype", "text")
    content = ""

    if msg_type == "text":
        content = body.get("text", {}).get("content", "")
    elif msg_type == "markdown":
        content = body.get("markdown", {}).get("text", "")
    else:
        content = str(body.get(msg_type, {}))

    sender_id = body.get("senderId", "") or body.get("senderStaffId", "") or ""
    chat_id = body.get("conversationId", "") or sender_id

    metadata: dict[str, Any] = {
        "senderId": body.get("senderId", ""),
        "senderStaffId": body.get("senderStaffId", ""),
        "senderNick": body.get("senderNick", ""),
        "senderCorpId": body.get("senderCorpId", ""),
        "conversationType": body.get("conversationType", ""),
        "conversationId": body.get("conversationId", ""),
        "chatbotUserId": body.get("chatbotUserId", ""),
        "sessionWebhook": body.get("sessionWebhook", ""),
        "isAdmin": body.get("isAdmin", False),
        "createAt": body.get("createAt", 0),
    }

    return InboundMessage(
        channel="dingtalk",
        sender_id=sender_id,
        chat_id=chat_id,
        content=content,
        metadata=metadata,
    )


# ---------------------------------------------------------------------------
# Webhook HTTP 处理器
# ---------------------------------------------------------------------------


async def handle_dingtalk_webhook(
    request: "aiohttp.web.Request",
) -> "aiohttp.web.Response":
    """处理钉钉出站机器人的 Webhook POST 请求。"""
    from aiohttp import web

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"msg": "invalid json"}, status=400)

    timestamp = request.headers.get("timestamp", "")
    sign = request.headers.get("sign", "")
    channel: DingTalkChannel | None = request.app.get("dingtalk_channel")

    if channel is not None and not verify_webhook_signature(
        timestamp, sign, channel.dt_config.webhook_token
    ):
        logger.warning("钉钉 Webhook 签名校验失败")
        return web.json_response({"msg": "sign verification failed"}, status=403)

    msg = parse_dingtalk_inbound(body)
    logger.debug(
        "钉钉入站(webhook): sender={} chat={} type={} content={!r:.80}",
        msg.sender_id, msg.chat_id,
        body.get("conversationType", "?"),
        msg.content,
    )

    webhook_url = body.get("sessionWebhook", "")
    if channel and webhook_url:
        channel.register_webhook(msg.chat_id, webhook_url)

    gateway = request.app.get("inbound_gateway")
    if gateway is not None and channel is not None:
        result = await gateway.publish(channel, msg)
        if result.rejected:
            logger.info("钉钉消息被拒绝(webhook): {} (user_id={})", result.rejected, result.user_id)

    return web.json_response({"msg": "ok"})


# ---------------------------------------------------------------------------
# Stream 模式 — DingTalk Stream SDK 集成
# ---------------------------------------------------------------------------


class DingTalkStreamBotHandler:
    """钉钉 Stream 模式消息处理器。

    使用 ``dingtalk-stream`` SDK 建立 WebSocket 长连接，
    接收钉钉推送的消息并发布到内部消息总线。
    不需要公网 IP。

    使用方式：由 :class:`DingTalkStreamConsumer` 创建并注册到
    ``DingTalkStreamClient``。
    """

    def __init__(
        self,
        gw_publish: Any,  # callable: DingTalkChannel → InboundMessage → GatewayPublishResult
        channel: DingTalkChannel,
    ) -> None:
        self._gw_publish = gw_publish
        self._channel = channel

    async def process(self, message: Any) -> None:
        """处理钉钉 Stream 模式推送的消息。"""
        # 提取消息内容
        content = ""
        if hasattr(message, "text"):
            content = message.text.content if hasattr(message.text, "content") else str(message.text)

        # sender
        sender_staff_id = getattr(message, "sender_staff_id", "") or getattr(message, "sender_id", "")
        sender_corp_id = getattr(message, "sender_corp_id", "") or getattr(message, "chatbot_corp_id", "")
        sender_nick = getattr(message, "sender_nick", "")
        conversation_id = getattr(message, "conversation_id", "") or sender_staff_id
        conversation_type = getattr(message, "conversation_type", "")
        session_webhook = getattr(message, "session_webhook", "")
        robot_code = getattr(message, "robot_code", "")

        metadata: dict[str, Any] = {
            "senderId": getattr(message, "sender_id", ""),
            "senderStaffId": sender_staff_id,
            "senderNick": sender_nick,
            "senderCorpId": sender_corp_id,
            "conversationType": conversation_type,
            "conversationId": conversation_id,
            "sessionWebhook": session_webhook,
            "robotCode": robot_code,
            "messageId": getattr(message, "message_id", ""),
        }
        # 额外的扩展字段
        if hasattr(message, "extensions") and message.extensions:
            metadata["extensions"] = message.extensions

        # 注册 sessionWebhook
        if session_webhook:
            self._channel.register_webhook(conversation_id, session_webhook)

        inbound = InboundMessage(
            channel="dingtalk",
            sender_id=sender_staff_id or getattr(message, "sender_id", ""),
            chat_id=conversation_id,
            content=content,
            metadata=metadata,
        )

        logger.debug(
            "钉钉入站(stream): sender={} chat={} type={} content={!r:.80}",
            inbound.sender_id, inbound.chat_id, conversation_type, content,
        )

        # 发布到消息总线
        result = await self._gw_publish(self._channel, inbound)
        if result is not None and result.rejected:
            logger.info("钉钉消息被拒绝(stream): {} (user_id={})", result.rejected, result.user_id)


class DingTalkStreamConsumer:
    """钉钉 Stream 模式消费者。

    使用 ``dingtalk-stream`` SDK 建立 WebSocket 长连接，
    不需要公网 IP。在应用启动时作为后台任务运行。
    """

    def __init__(
        self,
        channel: DingTalkChannel,
        app_key: str,
        app_secret: str,
        robot_code: str,
        gw_publish: Any,
    ) -> None:
        self._channel = channel
        self._app_key = app_key
        self._app_secret = app_secret
        self._robot_code = robot_code
        self._gw_publish = gw_publish
        self._client: Any = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        """启动 Stream 模式后台消费者。"""
        try:
            from dingtalk_stream import AsyncChatbotHandler, Credential, DingTalkStreamClient
        except ImportError:
            logger.error(
                "缺少 dingtalk-stream 包。请执行: pip install dingtalk-stream"
            )
            return

        credential = Credential(self._app_key, self._app_secret)
        self._client = DingTalkStreamClient(credential)

        # 创建并注册消息处理器
        handler = DingTalkStreamBotHandler(self._gw_publish, self._channel)

        class _Handler(AsyncChatbotHandler):
            async def process(self, message: Any) -> None:
                await handler.process(message)

        self._client.register_all_event_handler(_Handler())

        # 后台运行
        self._task = asyncio.create_task(self._run(), name="dingtalk-stream")
        logger.info("钉钉 Stream 模式已启动（无需公网 IP）")

    async def stop(self) -> None:
        """停止 Stream 模式消费者。"""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._client = None
        logger.info("钉钉 Stream 模式已停止")

    async def _run(self) -> None:
        """运行 Stream 客户端。"""
        try:
            await self._client.start_forever()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("钉钉 Stream 客户端异常: {}", exc)
            raise


# ---------------------------------------------------------------------------
# 出站消息转发器（通用，两种模式共用）
# ---------------------------------------------------------------------------


class DingTalkOutboundForwarder:
    """从 ``bus:outbound:dingtalk`` 消费消息并通过 DingTalkChannel 发送。"""

    def __init__(self, channel: DingTalkChannel, bus: Any) -> None:
        self._channel = channel
        self._bus = bus
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        """启动后台消费任务。"""
        from sagentclaw.bus.redis_bus import group_outbound, stream_outbound

        from sagentclaw.bus.consumer import make_consumer_name

        stream = stream_outbound("dingtalk")
        group = group_outbound("dingtalk")
        consumer_name = make_consumer_name(prefix="dingtalk-out")

        await self._bus.ensure_group(stream, group)

        self._task = asyncio.create_task(
            self._run(stream, group, consumer_name),
            name="dingtalk-outbound",
        )
        logger.info("钉钉出站转发器已启动 stream={} group={}", stream, group)

    async def stop(self) -> None:
        """停止消费任务。"""
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        logger.info("钉钉出站转发器已停止")

    async def _run(self, stream: str, group: str, consumer_name: str) -> None:
        from sagentclaw.bus.redis_bus import DeliveredMessage

        await self._reclaim_pending(stream, group, consumer_name)

        while not self._stop_event.is_set():
            try:
                delivered = await self._bus.read(
                    stream, group, consumer_name,
                    count=8, block_ms=2000,
                )
            except Exception as exc:
                logger.error("钉钉出站读取异常: {}", exc)
                await asyncio.sleep(1)
                continue

            for msg in delivered:
                await self._dispatch(stream, group, consumer_name, msg)

    async def _reclaim_pending(self, stream: str, group: str, consumer_name: str) -> None:
        try:
            claimed = await self._bus.claim_pending(
                stream, group, consumer_name, min_idle_ms=0,
            )
            if claimed:
                logger.info("钉钉出站回收 {} 条待处理消息", len(claimed))
            for msg in claimed:
                await self._dispatch(stream, group, consumer_name, msg)
        except Exception:
            pass

    async def _dispatch(
        self, stream: str, group: str, consumer_name: str,
        msg: Any,  # DeliveredMessage
    ) -> None:
        envelope = msg.envelope
        text = envelope.payload.get("text", "")
        if not text:
            await self._bus.ack(stream, group, msg.stream_id)
            return

        out_msg = OutboundMessage(
            channel="dingtalk",
            chat_id=envelope.user_id,
            text=text,
            session_id=envelope.payload.get("session_id"),
            metadata=envelope.payload.get("metadata", {}),
        )
        try:
            await self._channel.send(out_msg)
            await self._bus.ack(stream, group, msg.stream_id)
        except Exception as exc:
            logger.error("钉钉出站发送失败 chat_id={} error={}", out_msg.chat_id, exc)
            raise
