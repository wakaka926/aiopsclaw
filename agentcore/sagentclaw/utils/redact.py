"""Miscellaneous URL/secret helpers shared across the CLI + workers."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


def redact_url(url: str) -> str:
    """Mask the password portion of a URL so it is safe to log / display.

    Examples:
        >>> redact_url("redis://:hunter2@host:6379/0")
        'redis://:***@host:6379/0'
        >>> redact_url("redis://user:hunter2@host:6379/0")
        'redis://user:***@host:6379/0'
        >>> redact_url("redis://host:6379/0")
        'redis://host:6379/0'
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.password is None:
        return url

    userinfo = f"{parts.username or ''}:***"
    host = parts.hostname or ""
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    netloc = f"{userinfo}@{host}" if host else userinfo
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
