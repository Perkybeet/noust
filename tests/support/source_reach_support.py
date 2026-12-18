# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Two teams, their applications and the git commands a test asked for, to judge a source by."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from noust.core.store import App
from noust.core.teams import Scope
from noust.managers import source_reach
from tests.conftest import FakeRunner
from tests.support.teams_support import World, build_world

SHOP, BLOG = "shop.acme.example", "blog.globex.example"
GITEA = "https://gitea.private.test/home/app.git"
PUBLIC = "https://git.example.net/acme/app.git"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> World:
    """Two teams served by the console, with no proxy of the machine running the tests."""
    for name in (*os.environ,):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    return build_world(tmp_path, monkeypatch)


def scope_of(world: World, team: str = "acme") -> Scope:
    """The scope of somebody with a role in one team and none on the server."""
    target = world.targets[team]
    return Scope(team_roles={target.team_id: "admin"}, account_id=7)


def set_source(world: World, domain: str, source: str) -> App:
    """Save an application's source as whoever is in scope saves it."""
    app = world.store.get_app(domain)
    assert app is not None
    app.source = source
    return world.store.update_app(app)


def remote_calls(runner: FakeRunner) -> list[tuple[list[str], dict[str, str]]]:
    """Every git command that asked a remote, with its environment."""
    return [
        (list(call), dict(env or {}))
        for call, env in zip(runner.calls, runner.envs, strict=True)
        if call[0] == "git" and source_reach.NETWORK_VERBS & set(call)
    ]


def reads(runner: FakeRunner, manager: object, source: str) -> None:
    """Ask a remote for its head through the manager, and see that git was run once."""
    runner.script(["git"], stdout=f"{'a' * 40}\trefs/heads/main\n")
    before = len(remote_calls(runner))
    assert manager.remote_head(source, "main").commit == "a" * 40  # type: ignore[attr-defined]
    assert len(remote_calls(runner)) == before + 1
