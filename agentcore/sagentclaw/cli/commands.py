"""SAgentClaw CLI entry.

Provides two subcommands today:

- ``sagentclaw doctor`` — environment sanity check (Redis ping, workspace
  root writable). Meant to validate deployment before starting a worker.
- ``sagentclaw run`` — launch a worker. Currently a stub that prints the
  resolved settings; the real implementation is wired in Phase 6.
"""

from __future__ import annotations

from pathlib import Path

import typer
from redis import Redis
from redis.exceptions import RedisError
from rich.console import Console
from rich.table import Table

from sagentclaw import __version__
from sagentclaw.config import Settings, load_settings
from sagentclaw.utils.errors import ConfigError
from sagentclaw.utils.logging import configure_logging
from sagentclaw.utils.redact import redact_url

app = typer.Typer(
    add_completion=False,
    invoke_without_command=True,
    help="SAgentClaw — personal AI agent framework with workspace isolation.",
)
console = Console()


def _version_callback(value: bool) -> None:
    if value:
        console.print(f"sagentclaw {__version__}")
        raise typer.Exit()


def _resolve_config_path(config: Path | None) -> Path | None:
    """Prefer local development config files when no explicit config is passed."""
    if config is not None:
        return config
    for name in ("config.local.json", "config.dev.json"):
        candidate = Path.cwd() / name
        if candidate.exists():
            return candidate
    return None


@app.callback()
def _main(
    ctx: typer.Context,
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """SAgentClaw command-line interface."""
    if ctx.invoked_subcommand is None:
        _run_gateway(host="", port=0, config=None, log_level=None, no_redis=True)


def _load(config: Path | None, log_level: str | None) -> Settings:
    overrides: dict[str, str] = {}
    if log_level:
        overrides["log_level"] = log_level
    settings = load_settings(_resolve_config_path(config), overrides=overrides)
    configure_logging(level=settings.log_level, log_file=settings.log_file, enabled=settings.logger)
    return settings


@app.command()
def doctor(
    config: Path | None = typer.Option(  # noqa: B008
        None,
        "--config",
        "-c",
        help="Path to a JSON config file (defaults to ~/.sagentclaw/config.json).",
    ),
    log_level: str | None = typer.Option(None, "--log-level"),  # noqa: B008
) -> None:
    """Verify Redis connectivity and workspace-root writability."""
    try:
        settings = _load(config, log_level)
    except ConfigError as exc:
        console.print(f"[red]config error:[/red] {exc}")
        raise typer.Exit(code=2) from None

    table = Table(title="sagentclaw doctor", show_lines=False)
    table.add_column("check", style="bold")
    table.add_column("result")
    table.add_column("detail", overflow="fold")

    failures = 0

    # --- workspace root ---
    try:
        settings.workspace_root.mkdir(parents=True, exist_ok=True)
        probe = settings.workspace_root / ".sagentclaw_doctor_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        table.add_row("workspace_root", "[green]ok[/green]", str(settings.workspace_root))
    except OSError as exc:
        failures += 1
        table.add_row("workspace_root", "[red]fail[/red]", f"{settings.workspace_root}: {exc}")

    # --- redis (never print the raw URL; password is embedded) ---
    if settings.bus_backend != "redis" or not settings.redis_url:
        table.add_row("redis_ping", "[yellow]skipped[/yellow]", "bus_backend is not redis")
    else:
        safe_url = redact_url(settings.redis_url)
        try:
            client = Redis.from_url(settings.redis_url, socket_timeout=3)
            pong = client.ping()
            client.close()
        except (RedisError, OSError) as exc:
            failures += 1
            table.add_row("redis_ping", "[red]fail[/red]", f"{safe_url}: {exc}")
        else:
            if pong is True:
                table.add_row("redis_ping", "[green]ok[/green]", safe_url)
            else:
                failures += 1
                table.add_row(
                    "redis_ping",
                    "[red]fail[/red]",
                    f"{safe_url}: unexpected reply {pong!r}",
                )

    # --- sharding sanity ---
    if settings.instance_id < settings.instance_count:
        shard = f"{settings.instance_id}/{settings.instance_count}"
        table.add_row("sharding", "[green]ok[/green]", shard)
    else:
        failures += 1
        table.add_row(
            "sharding",
            "[red]fail[/red]",
            f"instance_id={settings.instance_id} >= instance_count={settings.instance_count}",
        )

    console.print(table)
    if failures:
        console.print(f"[red]{failures} check(s) failed[/red]")
        raise typer.Exit(code=1)
    console.print("[green]all checks passed[/green]")




session_app = typer.Typer(help="Session maintenance commands.")
app.add_typer(session_app, name="session")


def _run_gateway(
    *,
    host: str,
    port: int,
    config: Path | None,
    log_level: str | None,
    no_redis: bool,
) -> None:
    from aiohttp import web

    from sagentclaw.cli.gateway import build_gateway_deps, build_http_app
    from sagentclaw.providers.factory import make_provider

    try:
        settings = _load(config, log_level)
    except ConfigError as exc:
        console.print(f"[red]config error:[/red] {exc}")
        raise typer.Exit(code=2) from None

    try:
        provider = make_provider(settings)
    except Exception as exc:
        console.print(f"[red]provider error:[/red] {exc}")
        raise typer.Exit(code=2) from None

    with_bus = not no_redis and settings.bus_backend == "redis" and bool(settings.redis_url)
    try:
        deps = build_gateway_deps(settings, provider, with_bus=with_bus)
    except Exception as exc:
        console.print(f"[red]gateway init error:[/red] {exc}")
        raise typer.Exit(code=2) from None

    bind_host = host or settings.api.host
    bind_port = port or settings.api.port
    # Override api config host/port from CLI flags
    settings.api.host = bind_host
    settings.api.port = bind_port

    http_app = build_http_app(deps)

    mode = "HTTP + bus" if with_bus and deps.consumer is not None else "HTTP only"
    console.print(
        f"[green]sagentclaw gateway ({mode}) listening on "
        f"http://{bind_host}:{bind_port}[/green]"
    )
    web.run_app(http_app, host=bind_host, port=bind_port, print=None)


@app.command()
def gateway(
    host: str = typer.Option("", "--host", help="Bind host (empty uses config)."),  # noqa: B008
    port: int = typer.Option(0, "--port", help="Bind port (0 uses config)."),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
    log_level: str | None = typer.Option(None, "--log-level"),  # noqa: B008
    no_redis: bool = typer.Option(False, "--no-redis", help="Disable Redis consumer (HTTP only)."),  # noqa: B008
) -> None:
    """Launch the unified gateway: HTTP API + optional Redis worker.

    HTTP API is always started. Redis consumer is started automatically
    when Redis is configured, unless --no-redis is passed.
    """
    _run_gateway(host=host, port=port, config=config, log_level=log_level, no_redis=no_redis)





@session_app.command("rebuild-index")
def session_rebuild_index(
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
    log_level: str | None = typer.Option(None, "--log-level"),  # noqa: B008
) -> None:
    """Rescan workspace and rebuild the session_index table.

    Safe to run any time. Drops stale rows whose session files are gone
    and upserts rows for files that exist. session_index is a cache; the
    JSON files on disk are the source of truth.
    """
    from sagentclaw.session.store import rebuild_index
    from sagentclaw.users.db import create_users_engine, make_session_factory

    try:
        settings = _load(config, log_level)
    except ConfigError as exc:
        console.print(f"[red]config error:[/red] {exc}")
        raise typer.Exit(code=2) from None

    engine = create_users_engine(settings.users_db_path)
    factory = make_session_factory(engine)
    count = rebuild_index(settings.workspace_root, factory)
    console.print(f"[green]rebuilt session_index from {count} file(s).[/green]")


# ----------------------------------------------------------------------- admin


def _admin_bootstrap(config: Path | None, log_level: str | None):
    """Shared setup for admin subcommands: settings + engine + factory."""
    from sagentclaw.users.db import create_users_engine, make_session_factory

    try:
        settings = _load(config, log_level)
    except ConfigError as exc:
        console.print(f"[red]config error:[/red] {exc}")
        raise typer.Exit(code=2) from None
    engine = create_users_engine(settings.users_db_path)
    factory = make_session_factory(engine)
    return settings, factory


admin_app = typer.Typer(help="Admin operations: users, identities, permissions, sessions.")
app.add_typer(admin_app, name="admin")

admin_user_app = typer.Typer(help="User admin.")
admin_app.add_typer(admin_user_app, name="user")

admin_identity_app = typer.Typer(help="Identity admin.")
admin_app.add_typer(admin_identity_app, name="identity")

admin_session_app = typer.Typer(help="Session admin.")
admin_app.add_typer(admin_session_app, name="session")


@admin_user_app.command("create")
def admin_user_create(
    user_id: str,
    display_name: str | None = typer.Option(None, "--display-name"),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    """Create a user (or return the existing row)."""
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    record = UserRegistry(factory).get_or_create(user_id, display_name=display_name)
    console.print(
        f"[green]user ready:[/green] {record.user_id} "
        f"(status={record.status}, display_name={record.display_name!r})"
    )


@admin_user_app.command("list")
def admin_user_list(
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
    status: str | None = typer.Option(None, "--status"),  # noqa: B008
) -> None:
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    users = UserRegistry(factory).list_users(status=status)
    table = Table(title="users")
    table.add_column("user_id")
    table.add_column("display_name")
    table.add_column("status")
    table.add_column("created_at")
    for u in users:
        table.add_row(u.user_id, u.display_name or "", u.status, u.created_at.isoformat())
    console.print(table)


@admin_user_app.command("set-admin")
def admin_user_set_admin(
    user_id: str,
    is_admin: bool = typer.Argument(..., help="true or false"),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    """Grant or revoke admin privileges for a user."""
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    try:
        record = UserRegistry(factory).set_admin(user_id, is_admin)
    except KeyError:
        console.print(f"[red]user not found:[/red] {user_id}")
        raise typer.Exit(code=1) from None
    flag = "[green]granted[/green]" if record.is_admin else "[yellow]revoked[/yellow]"
    console.print(f"admin {flag} for {record.user_id}")


@admin_user_app.command("disable")
def admin_user_disable(
    user_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    UserRegistry(factory).set_status(user_id, "disabled")
    console.print(f"[yellow]disabled:[/yellow] {user_id}")


@admin_user_app.command("enable")
def admin_user_enable(
    user_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    UserRegistry(factory).set_status(user_id, "active")
    console.print(f"[green]enabled:[/green] {user_id}")


@admin_user_app.command("perm")
def admin_user_perm(
    action: str = typer.Argument(..., help="add | remove | list"),  # noqa: B008
    user_id: str = typer.Argument(...),  # noqa: B008
    tool: str | None = typer.Option(None, "--tool"),  # noqa: B008
    effect: str = typer.Option("deny", "--effect"),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    """Manage per-tool permissions for a user."""
    from sagentclaw.users import admin as admin_ops

    _settings, factory = _admin_bootstrap(config, None)
    if action == "add":
        if not tool:
            console.print("[red]--tool is required[/red]")
            raise typer.Exit(code=2)
        admin_ops.add_tool_permission(factory, user_id, tool, effect)
        console.print(f"[green]{effect}[/green] {tool} for {user_id}")
    elif action == "remove":
        if not tool:
            console.print("[red]--tool is required[/red]")
            raise typer.Exit(code=2)
        removed = admin_ops.remove_tool_permission(factory, user_id, tool)
        if removed:
            console.print(f"[green]removed[/green] {tool} for {user_id}")
        else:
            console.print(f"[yellow]no override found[/yellow] {tool} for {user_id}")
    elif action == "list":
        rows = admin_ops.list_tool_permissions(factory, user_id)
        table = Table(title=f"tool permissions: {user_id}")
        table.add_column("tool")
        table.add_column("effect")
        for r in rows:
            table.add_row(r.tool_name, r.effect)
        console.print(table)
    else:
        console.print(f"[red]unknown action: {action}[/red]")
        raise typer.Exit(code=2)


@admin_user_app.command("skill")
def admin_user_skill(
    action: str = typer.Argument(..., help="enable | disable | list"),  # noqa: B008
    user_id: str = typer.Argument(...),  # noqa: B008
    skill: str | None = typer.Option(None, "--skill"),  # noqa: B008
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users import admin as admin_ops

    _settings, factory = _admin_bootstrap(config, None)
    if action in {"enable", "disable"}:
        if not skill:
            console.print("[red]--skill is required[/red]")
            raise typer.Exit(code=2)
        enabled = action == "enable"
        admin_ops.set_skill_permission(factory, user_id, skill, enabled)
        console.print(f"[green]{action}d[/green] {skill} for {user_id}")
    elif action == "list":
        rows = admin_ops.list_skill_permissions(factory, user_id)
        table = Table(title=f"skill permissions: {user_id}")
        table.add_column("skill")
        table.add_column("enabled")
        for r in rows:
            table.add_row(r.skill_name, "yes" if r.enabled else "no")
        console.print(table)
    else:
        console.print(f"[red]unknown action: {action}[/red]")
        raise typer.Exit(code=2)


@admin_identity_app.command("bind")
def admin_identity_bind(
    user_id: str,
    channel: str,
    external_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users.identity import IdentityResolver
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    resolver = IdentityResolver(factory, UserRegistry(factory))
    resolver.bind(user_id, channel, external_id)
    console.print(f"[green]bound[/green] {channel}:{external_id} → {user_id}")


@admin_identity_app.command("unbind")
def admin_identity_unbind(
    channel: str,
    external_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users.identity import IdentityResolver
    from sagentclaw.users.registry import UserRegistry

    _settings, factory = _admin_bootstrap(config, None)
    resolver = IdentityResolver(factory, UserRegistry(factory))
    removed = resolver.unbind(channel, external_id)
    if removed:
        console.print(f"[green]unbound[/green] {channel}:{external_id}")
    else:
        console.print(f"[yellow]no binding[/yellow] {channel}:{external_id}")


@admin_identity_app.command("list")
def admin_identity_list(
    user_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users import admin as admin_ops

    _settings, factory = _admin_bootstrap(config, None)
    identities = admin_ops.list_identities(factory, user_id)
    table = Table(title=f"identities: {user_id}")
    table.add_column("channel")
    table.add_column("external_id")
    for ch, ext in identities:
        table.add_row(ch, ext)
    console.print(table)


@admin_session_app.command("list")
def admin_session_list(
    user_id: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users import admin as admin_ops

    _settings, factory = _admin_bootstrap(config, None)
    rows = admin_ops.list_sessions(factory, user_id)
    table = Table(title=f"sessions: {user_id}")
    table.add_column("session_key")
    table.add_column("channel")
    table.add_column("status")
    table.add_column("title")
    table.add_column("last_active")
    for r in rows:
        table.add_row(
            r["session_key"], r["channel"], r["status"],
            r["title"] or "", r["last_active"],
        )
    console.print(table)


@admin_session_app.command("close")
def admin_session_close(
    session_key: str,
    config: Path | None = typer.Option(None, "--config", "-c"),  # noqa: B008
) -> None:
    from sagentclaw.users import admin as admin_ops

    _settings, factory = _admin_bootstrap(config, None)
    if admin_ops.close_session(factory, session_key):
        console.print(f"[green]archived[/green] {session_key}")
    else:
        console.print(f"[yellow]no such session[/yellow] {session_key}")


if __name__ == "__main__":
    app()
