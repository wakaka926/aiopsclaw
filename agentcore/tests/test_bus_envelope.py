"""Tests for Envelope serialization roundtrip."""

from __future__ import annotations

from sagentclaw.bus.envelope import Envelope


def test_roundtrip_preserves_all_fields() -> None:
    env = Envelope(
        session_key="web:u_1:s_1",
        channel="web",
        user_id="u_1",
        payload={"kind": "user_message", "text": "你好"},
    )
    fields = env.to_redis_fields()
    restored = Envelope.from_redis_fields(fields)
    assert restored.id == env.id
    assert restored.session_key == "web:u_1:s_1"
    assert restored.channel == "web"
    assert restored.user_id == "u_1"
    assert restored.payload == {"kind": "user_message", "text": "你好"}
    assert restored.ts == env.ts
    assert restored.retry_count == 0


def test_all_field_values_are_strings() -> None:
    """Redis Streams can only store strings. Guard against accidental
    ints or bytes creeping in."""
    env = Envelope(session_key="web:u_1:s_1", channel="web", user_id="u_1")
    for key, value in env.to_redis_fields().items():
        assert isinstance(value, str), f"{key}: {value!r} is not str"


def test_empty_payload_default() -> None:
    env = Envelope(session_key="web:u_1:s_1", channel="web", user_id="u_1")
    restored = Envelope.from_redis_fields(env.to_redis_fields())
    assert restored.payload == {}


def test_bumped_increments_retry_only() -> None:
    env = Envelope(session_key="web:u_1:s_1", channel="web", user_id="u_1", retry_count=2)
    next_env = env.bumped()
    assert next_env.id == env.id
    assert next_env.retry_count == 3
    assert next_env.ts == env.ts


def test_from_redis_missing_optional_fields_ok() -> None:
    """Publishers written before retry_count existed should still parse."""
    env = Envelope.from_redis_fields(
        {
            "id": "abc",
            "session_key": "web:u:s",
            "channel": "web",
            "user_id": "u",
            "payload": "{}",
            "ts": "12345",
        }
    )
    assert env.retry_count == 0


def test_payload_unicode_survives() -> None:
    env = Envelope(
        session_key="web:u_1:s_1",
        channel="web",
        user_id="u_1",
        payload={"text": "🎉 你好世界"},
    )
    restored = Envelope.from_redis_fields(env.to_redis_fields())
    assert restored.payload["text"] == "🎉 你好世界"
