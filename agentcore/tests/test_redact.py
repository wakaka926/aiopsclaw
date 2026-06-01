"""Tests for URL password redaction."""

from __future__ import annotations

from sagentclaw.utils.redact import redact_url


def test_redacts_password_with_empty_user() -> None:
    assert redact_url("redis://:hunter2@host:6379/0") == "redis://:***@host:6379/0"


def test_redacts_password_with_user() -> None:
    assert redact_url("redis://user:hunter2@host:6379/0") == "redis://user:***@host:6379/0"


def test_passthrough_when_no_password() -> None:
    assert redact_url("redis://host:6379/0") == "redis://host:6379/0"


def test_passthrough_when_only_user() -> None:
    # user but no password → nothing to mask
    assert redact_url("redis://user@host:6379/0") == "redis://user@host:6379/0"


def test_preserves_path_and_query() -> None:
    url = "https://alice:s3cret@example.com/api/v1?x=1#frag"
    assert redact_url(url) == "https://alice:***@example.com/api/v1?x=1#frag"
