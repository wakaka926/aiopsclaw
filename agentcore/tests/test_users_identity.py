"""Tests for IdentityResolver: resolve / bind / unbind / concurrency / disabled."""

from __future__ import annotations

import itertools
import threading
from pathlib import Path

import pytest

from sagentclaw.users.db import create_users_engine, make_session_factory
from sagentclaw.users.errors import UnknownIdentity, UserDisabled
from sagentclaw.users.identity import IdentityResolver
from sagentclaw.users.registry import UserRegistry


def _build(tmp_path: Path, *, auto_register: bool = True) -> tuple[IdentityResolver, UserRegistry]:
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    resolver = IdentityResolver(factory, registry, auto_register=auto_register)
    return resolver, registry


def test_resolve_auto_registers(tmp_path: Path) -> None:
    resolver, registry = _build(tmp_path)
    user_id = resolver.resolve("web", "alice", display_name="Alice")
    assert user_id.startswith("u_")
    stored = registry.get(user_id)
    assert stored is not None
    assert stored.display_name == "Alice"
    assert stored.status == "active"


def test_resolve_is_stable_for_same_identity(tmp_path: Path) -> None:
    resolver, _ = _build(tmp_path)
    a = resolver.resolve("web", "alice")
    b = resolver.resolve("web", "alice")
    assert a == b


def test_resolve_without_auto_register_raises(tmp_path: Path) -> None:
    resolver, _ = _build(tmp_path, auto_register=False)
    with pytest.raises(UnknownIdentity):
        resolver.resolve("web", "ghost")


def test_disabled_user_is_rejected(tmp_path: Path) -> None:
    resolver, registry = _build(tmp_path)
    user_id = resolver.resolve("web", "alice")
    registry.set_status(user_id, "disabled")
    with pytest.raises(UserDisabled):
        resolver.resolve("web", "alice")


def test_bind_and_unbind(tmp_path: Path) -> None:
    resolver, registry = _build(tmp_path, auto_register=False)
    registry.get_or_create("u_manual")
    resolver.bind("u_manual", "dingtalk", "ding_42")
    assert resolver.resolve("dingtalk", "ding_42") == "u_manual"
    assert resolver.unbind("dingtalk", "ding_42") is True
    with pytest.raises(UnknownIdentity):
        resolver.resolve("dingtalk", "ding_42")


def test_bind_replaces_existing_binding(tmp_path: Path) -> None:
    resolver, registry = _build(tmp_path, auto_register=False)
    registry.get_or_create("u_a")
    registry.get_or_create("u_b")
    resolver.bind("u_a", "web", "shared")
    resolver.bind("u_b", "web", "shared")  # rebind
    assert resolver.resolve("web", "shared") == "u_b"


def test_bind_to_missing_user_raises(tmp_path: Path) -> None:
    resolver, _ = _build(tmp_path, auto_register=False)
    with pytest.raises(KeyError):
        resolver.bind("u_missing", "web", "x")


def test_list_for_user_multi_channel(tmp_path: Path) -> None:
    resolver, registry = _build(tmp_path, auto_register=False)
    registry.get_or_create("u_1")
    resolver.bind("u_1", "web", "alice@example.com")
    resolver.bind("u_1", "dingtalk", "ding_1")
    bindings = set(resolver.list_for_user("u_1"))
    assert bindings == {("web", "alice@example.com"), ("dingtalk", "ding_1")}


def test_concurrent_auto_register_converges(tmp_path: Path) -> None:
    """100 threads racing on the same (channel, external_id) must land on ONE user_id."""
    resolver, _ = _build(tmp_path)
    results: list[str] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            uid = resolver.resolve("web", "shared_alice")
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)
        else:
            with lock:
                results.append(uid)

    threads = [threading.Thread(target=worker) for _ in range(100)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, f"resolve failed under contention: {errors[0]!r}"
    assert len(set(results)) == 1, f"expected 1 user_id, got {len(set(results))}"


def test_user_id_factory_is_honoured(tmp_path: Path) -> None:
    engine = create_users_engine(tmp_path / "registry.db")
    factory = make_session_factory(engine)
    registry = UserRegistry(factory)
    counter = itertools.count()
    resolver = IdentityResolver(
        factory,
        registry,
        user_id_factory=lambda: f"custom_{next(counter)}",
    )
    assert resolver.resolve("web", "a") == "custom_0"
    assert resolver.resolve("web", "b") == "custom_1"
