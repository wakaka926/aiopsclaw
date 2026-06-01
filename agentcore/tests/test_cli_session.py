"""Smoke test for `sagentclaw session rebuild-index`."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from sagentclaw.cli.commands import app
from sagentclaw.users.db import create_users_engine, make_session_factory, session_scope
from sagentclaw.users.models import SessionIndex, User

runner = CliRunner()


def _write_config(tmp_path: Path, workspace_root: Path, db_path: Path) -> Path:
    config = tmp_path / "config.json"
    config.write_text(
        json.dumps({
            "workspace_root": str(workspace_root),
            "users_db_path": str(db_path),
        }),
        encoding="utf-8",
    )
    return config


def _seed_session(workspace_root: Path, user_id: str, session_id: str) -> None:
    sessions_dir = workspace_root / "web" / user_id / "workspace" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    (sessions_dir / f"{session_id}.json").write_text(
        json.dumps(
            {
                "session_id": session_id,
                "user_id": user_id,
                "channel": "web",
                "messages": [],
                "metadata": {},
                "title": None,
                "status": "active",
                "created_at": "2026-01-01T00:00:00+00:00",
                "last_active": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )


def test_rebuild_index_cli_discovers_files(tmp_path: Path) -> None:
    workspace_root = tmp_path / "workspaces"
    db_path = tmp_path / "_users" / "registry.db"

    # User must exist for FK on session_index
    engine = create_users_engine(db_path)
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        s.add(User(user_id="u_1"))

    _seed_session(workspace_root, "u_1", "s_a")
    _seed_session(workspace_root, "u_1", "s_b")

    config = _write_config(tmp_path, workspace_root, db_path)
    result = runner.invoke(app, ["session", "rebuild-index", "-c", str(config)])
    assert result.exit_code == 0, result.stdout
    assert "from 2 file(s)" in result.stdout

    with session_scope(factory) as s:
        keys = {row.session_key for row in s.query(SessionIndex).all()}
    assert keys == {"web:u_1:s_a", "web:u_1:s_b"}
