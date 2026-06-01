"""钉钉渠道测试。

测试 DingTalkChannel、消息解析、签名校验和网关集成。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakeredis import aioredis as fakeredis

from sagentclaw.bus.redis_bus import RedisBus, STREAM_INBOUND
from sagentclaw.channels.base import InboundMessage, OutboundMessage
from sagentclaw.channels.gateway import InboundGateway
from sagentclaw.channels.dingtalk import (
    AccessTokenManager,
    DingTalkChannel,
    DingTalkConfig,
    parse_dingtalk_inbound,
    verify_webhook_signature,
)
from sagentclaw.users.asyncio import AsyncIdentityResolver
from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRegistry


# -------------------------------------------------------------------- fixtures


@pytest.fixture
def channel() -> DingTalkChannel:
    ch = DingTalkChannel({
        "webhook_token": "test_token",
        "app_key": "test_key",
        "app_secret": "test_secret",
    })
    return ch


@pytest.fixture
async def bus():
    client = fakeredis.FakeRedis(decode_responses=True)
    yield RedisBus(client)
    await client.aclose()


@pytest.fixture
def user_stack(tmp_path: Path):
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry, auto_register=True)
    async_resolver = AsyncIdentityResolver(resolver)
    return registry, resolver, async_resolver


# -------------------------------------------------------------------- DingTalkChannel 基础


def test_channel_name(channel: DingTalkChannel) -> None:
    assert channel.name == "dingtalk"
    assert channel.display_name == "钉钉"


def test_channel_lifecycle(channel: DingTalkChannel) -> None:
    assert not channel.is_running
    ch = channel  # type: ignore[assignment]

    async def _run() -> None:
        await ch.start()
        assert ch.is_running
        await ch.stop()
        assert not ch.is_running

    import asyncio
    asyncio.run(_run())


def test_extract_identity_with_corp(channel: DingTalkChannel) -> None:
    """含企业 ID 时，身份应为 corpId:senderId。"""
    msg = InboundMessage(
        channel="dingtalk",
        sender_id="staff123",
        chat_id="cid123",
        content="你好",
        metadata={
            "senderCorpId": "corp456",
            "senderId": "staff123",
        },
    )
    ch, ext = channel.extract_identity(msg)
    assert ch == "dingtalk"
    assert ext == "corp456:staff123"


def test_extract_identity_without_corp(channel: DingTalkChannel) -> None:
    """无企业 ID 时，直接用 senderId 作为外部身份。"""
    msg = InboundMessage(
        channel="dingtalk",
        sender_id="staff789",
        chat_id="cid789",
        content="hi",
        metadata={"senderId": "staff789"},
    )
    ch, ext = channel.extract_identity(msg)
    assert ch == "dingtalk"
    assert ext == "staff789"


def test_extract_identity_empty(channel: DingTalkChannel) -> None:
    """极端情况：无 senderId 时退化为空字符串。"""
    msg = InboundMessage(
        channel="dingtalk",
        sender_id="",
        chat_id="cid",
        content="",
        metadata={},
    )
    ch, ext = channel.extract_identity(msg)
    assert ext == ""


def test_register_webhook(channel: DingTalkChannel) -> None:
    """注册 conversationId → sessionWebhook 映射。"""
    channel.register_webhook("cid001", "https://oapi.dingtalk.com/robot/send?access_token=xxx")
    assert channel._webhook_map.get("cid001") == "https://oapi.dingtalk.com/robot/send?access_token=xxx"

    # 空 URL 不应注册
    channel.register_webhook("cid002", "")
    assert "cid002" not in channel._webhook_map


def test_send_delta_noop(channel: DingTalkChannel) -> None:
    """send_delta 应该是无操作的（钉钉不支持流式）。"""
    msg = OutboundMessage(channel="dingtalk", chat_id="cid", text="delta")

    async def _test():
        result = await channel.send_delta(msg)
        assert result is None

    import asyncio
    asyncio.run(_test())


def test_dingtalk_config_defaults() -> None:
    """DingTalkConfig 应该有合理的默认值。"""
    cfg = DingTalkConfig()
    assert cfg.app_key == ""
    assert cfg.app_secret == ""
    assert cfg.webhook_token == ""
    assert cfg.robot_code == ""
    assert cfg.mode == "stream"


# -------------------------------------------------------------------- 消息解析


def test_parse_text_message() -> None:
    """解析钉钉文本消息。"""
    body = {
        "senderId": "staff001",
        "senderStaffId": "staff001",
        "senderNick": "张三",
        "senderCorpId": "corp001",
        "conversationType": "Single",
        "conversationId": "cid001",
        "chatbotUserId": "bot001",
        "msgtype": "text",
        "text": {"content": "你好"},
        "sessionWebhook": "https://oapi.dingtalk.com/robot/send?access_token=token123",
        "isAdmin": False,
        "createAt": 1700000000000,
    }
    msg = parse_dingtalk_inbound(body)
    assert msg.channel == "dingtalk"
    assert msg.sender_id == "staff001"
    assert msg.chat_id == "cid001"
    assert msg.content == "你好"
    assert msg.metadata["senderCorpId"] == "corp001"
    assert msg.metadata["sessionWebhook"] == "https://oapi.dingtalk.com/robot/send?access_token=token123"
    assert msg.metadata["conversationType"] == "Single"


def test_parse_markdown_message() -> None:
    """解析钉钉 Markdown 消息。"""
    body = {
        "senderId": "staff002",
        "conversationId": "cid002",
        "msgtype": "markdown",
        "markdown": {"text": "# 标题\n内容"},
        "sessionWebhook": "https://oapi.dingtalk.com/robot/send?access_token=token456",
    }
    msg = parse_dingtalk_inbound(body)
    assert msg.content == "# 标题\n内容"


def test_parse_unknown_msgtype() -> None:
    """未知消息类型应退化为字符串表示。"""
    body = {
        "senderId": "staff003",
        "conversationId": "cid003",
        "msgtype": "link",
        "link": {"title": "链接标题", "text": "链接内容"},
        "sessionWebhook": "",
    }
    msg = parse_dingtalk_inbound(body)
    # 非 text/markdown 类型取 body[msgtype] 的字符串
    assert isinstance(msg.content, str)


def test_parse_empty_sender() -> None:
    """极端情况：无 senderId 时 chat_id 退化为空。"""
    body = {
        "msgtype": "text",
        "text": {"content": "hi"},
    }
    msg = parse_dingtalk_inbound(body)
    assert msg.sender_id == ""
    assert msg.chat_id == ""


# -------------------------------------------------------------------- 签名校验


def test_verify_signature_valid() -> None:
    """有效签名应通过校验。"""
    import hashlib
    import hmac

    token = "test_token"
    timestamp = "1700000000000"
    # 按钉钉官方算法计算期望的签名
    expected_hmac = hmac.new(
        token.encode("utf-8"),
        f"{timestamp}\n{token}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    assert verify_webhook_signature(timestamp, expected_hmac, token) is True


def test_verify_signature_invalid() -> None:
    """无效签名不应通过校验。"""
    assert verify_webhook_signature("1700000000000", "invalidsignature", "test_token") is False


def test_verify_signature_no_token() -> None:
    """未配置令牌时应跳过校验。"""
    assert verify_webhook_signature("1700000000000", "anything", "") is True


def test_verify_signature_empty_params() -> None:
    """空时间戳或签名的请求应校验失败。"""
    assert verify_webhook_signature("", "abc", "token") is False
    assert verify_webhook_signature("123", "", "token") is False


# -------------------------------------------------------------------- 网关集成


async def test_gateway_integration(bus, user_stack, channel) -> None:
    """完整链路：InboundGateway → bus:inbound 发布与身份解析。"""
    _, _, async_resolver = user_stack
    gateway = InboundGateway(bus, async_resolver)

    msg = InboundMessage(
        channel="dingtalk",
        sender_id="staff001",
        chat_id="cid001",
        content="你好",
        metadata={
            "senderCorpId": "corp001",
            "senderId": "staff001",
            "sessionWebhook": "https://oapi.dingtalk.com/robot/send?access_token=xxx",
        },
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected is None
    assert result.user_id is not None
    assert result.stream_id is not None

    # 验证 Envelope 已发布到 bus:inbound
    entries = await bus._client.xrange(STREAM_INBOUND)
    assert len(entries) == 1
    _, fields = entries[0]
    assert fields["user_id"] == result.user_id
    payload = json.loads(fields["payload"])
    assert payload["text"] == "你好"
    assert payload["metadata"]["sessionWebhook"] == "https://oapi.dingtalk.com/robot/send?access_token=xxx"


async def test_gateway_extract_identity_with_corp(bus, user_stack) -> None:
    """含企业 ID 时，身份解析应使用 corpId:senderId 组合。"""
    _, resolver, async_resolver = user_stack
    gateway = InboundGateway(bus, async_resolver)
    ch = DingTalkChannel()  # auto_register 由 IdentityResolver 控制

    msg = InboundMessage(
        channel="dingtalk",
        sender_id="staff001",
        chat_id="cid001",
        content="test",
        metadata={
            "senderCorpId": "corp001",
            "senderId": "staff001",
        },
    )
    result = await gateway.publish(ch, msg)
    assert result.user_id is not None
    assert result.rejected is None

    # 验证身份已按 "dingtalk:corp001:staff001" 注册
    resolved_id = resolver.resolve("dingtalk", "corp001:staff001")
    assert resolved_id == result.user_id


async def test_gateway_rejects_disabled_user(bus, user_stack, channel) -> None:
    """被禁用的用户应被网关拒绝。"""
    registry, resolver, async_resolver = user_stack
    # 先创建用户，再禁用
    user_id = resolver.resolve("dingtalk", "corp001:staff001")
    registry.set_status(user_id, "disabled")

    gateway = InboundGateway(bus, async_resolver)
    msg = InboundMessage(
        channel="dingtalk",
        sender_id="staff001",
        chat_id="cid001",
        content="hi",
        metadata={"senderCorpId": "corp001", "senderId": "staff001"},
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected == "disabled"
    assert result.stream_id is None


async def test_gateway_rejects_unknown_when_auto_register_off(bus, tmp_path, channel) -> None:
    """关闭自动注册时，未知身份应被拒绝。"""
    engine = create_users_engine(tmp_path / "users.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry, auto_register=False)
    async_resolver = AsyncIdentityResolver(resolver)

    gateway = InboundGateway(bus, async_resolver)
    msg = InboundMessage(
        channel="dingtalk",
        sender_id="stranger",
        chat_id="cid_stranger",
        content="hi",
    )
    result = await gateway.publish(channel, msg)
    assert result.rejected == "unknown_identity"


# -------------------------------------------------------------------- AccessTokenManager


@pytest.mark.anyio
async def test_token_manager_requires_credentials() -> None:
    """未配置 appKey/appSecret 时获取 token 应失败。"""
    mgr = AccessTokenManager("", "")
    with pytest.raises(Exception):
        await mgr.get_token()


def test_token_manager_cache_key() -> None:
    """Token 管理器使用相同的 appKey/appSecret。"""
    mgr = AccessTokenManager("key123", "secret456")
    assert mgr._app_key == "key123"
    assert mgr._app_secret == "secret456"


# -------------------------------------------------------------------- DingTalkChannel send with API


@pytest.mark.anyio
async def test_send_without_credentials() -> None:
    """无凭证时应记录警告而不是异常。"""
    ch = DingTalkChannel()
    await ch.start()
    msg = OutboundMessage(channel="dingtalk", chat_id="cid", text="hello")
    # 不应抛异常
    await ch.send(msg)
    await ch.stop()


@pytest.mark.anyio
async def test_send_via_webhook_success() -> None:
    """sessionWebhook 发送成功路径。"""
    ch = DingTalkChannel()
    await ch.start()

    # 测试通过 webhook 映射发送
    ch.register_webhook("cid", "https://httpbin.org/post")
    msg = OutboundMessage(channel="dingtalk", chat_id="cid", text="test message")
    await ch.send(msg)
    await ch.stop()


# -------------------------------------------------------------------- 配置集成


def test_dingtalk_config_from_settings() -> None:
    """配置与 Settings 集成。"""
    from sagentclaw.config.schema import Settings, DingTalkChannelConfig

    s = Settings()
    assert isinstance(s.dingtalk, DingTalkChannelConfig)
    assert s.dingtalk.enabled is False
    assert s.dingtalk.mode == "stream"
