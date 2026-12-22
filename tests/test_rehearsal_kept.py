# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A credential a rehearsal renews is renewed for real, and what the renewal answers is kept.

GitLab renews an OAuth sign-in by spending its refresh token: it answers with a new pair, and the
refresh token it was given stops working. A plan (read with the permission to read the application)
or ``--dry-run`` that has to renew a sign-in to ask a repository keeps the new pair, so the
connection signs in afterwards exactly as it did before; everything else the rehearsal does is still
rehearsed.
"""

# The fixtures are imported rather than replicated, so there stays one definition of the machine.
# ruff: noqa: F811

from __future__ import annotations

import ast
import dataclasses
import io
import itertools
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError

import pytest

from noust.core.config import Config
from noust.core.fs import DryRunFileSystem, is_rehearsal, set_fs
from noust.core.runner import DryRunRunner, FakeRunner, set_runner
from noust.deployers import lifecycle
from noust.integrations.gitlab import service as gitlab_service
from noust.managers.source_credentials import GitCredentialManager
from noust.managers.source_manager import SourceManager
from noust.web.auth import CSRF_HEADER_NAME, SecurityConfig
from noust.web.server import create_app
from tests.support.gitlab_connections import CLIENT_SECRET, HOST, FakeGitLab
from tests.support.permission_routes import signed_in
from tests.support.plans_machine import (  # noqa: F401  (fixtures, found by name)
    DOMAIN,
    git,
    machine,
    root,
    served,
    store,
    two_releases,
    unit_dirs,
)

URL = f"https://{HOST}/acme/shop.git"
HEAD = "0123456789abcdef0123456789abcdef01234567"
SOURCE = Path(__file__).resolve().parents[1] / "src" / "noust"


class Renewals:
    """GitLab's token endpoint as GitLab keeps it: each refresh token renews once."""

    def __init__(self, gitlab: FakeGitLab, clock: list[float]) -> None:
        self.issued = itertools.count(1)
        self.spent: list[str] = []
        self.refused: list[str] = []
        self.clock = clock
        gitlab.route("POST", "/oauth/token", self.answer)

    def answer(self, request: Any) -> dict[str, Any]:
        form = dict(urllib.parse.parse_qsl(request.data.decode()))
        if form.get("grant_type") == "refresh_token":
            if form["refresh_token"] in self.spent:
                self.refused.append(form["refresh_token"])
                raise HTTPError(request.full_url, 400, "invalid_grant", {}, io.BytesIO(b"{}"))
            self.spent.append(form["refresh_token"])
        number = next(self.issued)
        return {
            "access_token": f"access-{number}",
            "refresh_token": f"refresh-{number}",
            "expires_in": 7200,
            "created_at": int(self.clock[0]),
        }


@pytest.fixture
def connected(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[FakeGitLab, Renewals]]:
    """
    The server's OAuth connection to a GitLab, whose access token has expired.

    Every GitLabService the code builds asks the fake.
    """
    clock = [1_000_000.0]
    gitlab = FakeGitLab()
    gitlab.route("GET", "/api/v4/user", {"id": 7, "username": "ana"})
    renewals = Renewals(gitlab, clock)
    real = gitlab_service.GitLabService

    class Asking(real):  # type: ignore[misc, valid-type]
        def __init__(self, store: Any = None, secrets: Any = None, **_options: Any) -> None:
            super().__init__(store, secrets, opener=gitlab, clock=lambda: clock[0])

    monkeypatch.setattr(gitlab_service, "GitLabService", Asking)
    Config().set("web.public_url", "https://console.example.com")
    service = Asking()
    service.save_oauth_application(HOST, "app-id", CLIENT_SECRET, actor="admin")
    service.oauth_finish("code", service.oauth_start("admin", HOST)["state"])
    clock[0] += 7200 + 60
    gitlab.requests.clear()
    yield gitlab, renewals
    Config.reset_instance()


def signs_in() -> bool:
    """
    Returns:
        Whether the connection gives git a credential for the repository now.
    """
    return bool(GitCredentialManager().auth_for(URL))


def test_a_plan_a_viewer_reads_leaves_the_connection_signed_in(
    served: Any,
    connected: tuple[FakeGitLab, Renewals],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gitlab, renewals = connected
    served.store.update_app(dataclasses.replace(served.store.get_app(DOMAIN), source=URL))
    remote = FakeRunner()
    remote.script(["git"], stdout=f"{HEAD}\trefs/heads/main\n")
    repository = lifecycle.SourceManager

    class AskingTheRemote:
        """The machine's repository, but the remote is asked by the real source manager."""

        def __init__(self, **kwargs: Any) -> None:
            self._kept = repository(**kwargs)
            self._real = SourceManager(domain=kwargs.get("domain"), runner=remote)

        def remote_head(self, *args: Any, **kwargs: Any) -> Any:
            return self._real.remote_head(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._kept, name)

    monkeypatch.setattr(lifecycle, "SourceManager", AskingTheRemote)
    viewer, csrf = signed_in(
        create_app(SecurityConfig(state_dir=tmp_path / "state", rate_limit_requests=5000)), "viewer"
    )

    plan = viewer.post(f"/api/apps/{DOMAIN}/update/plan", json={}, headers={CSRF_HEADER_NAME: csrf})

    assert plan.status_code == 200, plan.text
    assert renewals.spent == ["refresh-1"]
    assert served.runner.changes == []
    assert signs_in()
    assert renewals.refused == []


def test_a_dry_run_leaves_the_connection_signed_in(
    store: Any, connected: tuple[FakeGitLab, Renewals]
) -> None:
    _gitlab, renewals = connected
    set_runner(DryRunRunner(FakeRunner()))
    set_fs(DryRunFileSystem())
    try:
        assert is_rehearsal()
        assert GitCredentialManager().auth_for(URL)
    finally:
        set_fs(None)
        set_runner(None)

    assert signs_in()
    assert renewals.spent == ["refresh-1"] and renewals.refused == []


def test_a_rehearsal_is_still_one_after_the_renewal(
    store: Any, connected: tuple[FakeGitLab, Renewals]
) -> None:
    from noust.core.plans import engine

    seen: list[bool] = []

    def operation() -> None:
        GitCredentialManager().auth_for(URL)
        seen.append(is_rehearsal())

    attempt = engine.rehearse(operation, scrub=lambda text: text)

    assert attempt.error is None
    assert seen == [True]


def _kept_blocks(tree: ast.AST) -> list[ast.With]:
    """
    Args:
        tree: A module.

    Returns:
        Its ``with ... kept(...)`` blocks.
    """
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.With)
        and any(
            isinstance(item.context_expr, ast.Call)
            and ast.unparse(item.context_expr.func).split(".")[-1] == "kept"
            for item in node.items
        )
    ]


def _spends_a_refresh_token(node: ast.AST) -> bool:
    """
    Args:
        node: A node of a module.

    Returns:
        Whether it is a dictionary that asks a token endpoint to renew with a refresh token.
    """
    if not isinstance(node, ast.Dict):
        return False
    pairs = zip(node.keys, node.values, strict=True)
    return any(
        isinstance(key, ast.Constant)
        and key.value == "grant_type"
        and isinstance(value, ast.Constant)
        and value.value == "refresh_token"
        for key, value in pairs
    )


def test_every_renewal_that_spends_a_refresh_token_is_kept() -> None:
    """The next client that renews a sign-in by spending its refresh token renews it inside kept()."""
    loose: list[str] = []
    for path in sorted(SOURCE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        inside = {id(node) for block in _kept_blocks(tree) for node in ast.walk(block)}
        loose.extend(
            f"{path.relative_to(SOURCE)}:{node.lineno}"
            for node in ast.walk(tree)
            if _spends_a_refresh_token(node) and id(node) not in inside
        )
    assert loose == [], (
        "A renewal that spends a refresh token must run inside beyond_rehearsal.kept(...), or a "
        f"rehearsal throws away the pair that replaces it: {loose}"
    )


def test_each_step_kept_is_listed_with_its_reason_and_used() -> None:
    from noust.core.beyond_rehearsal import KEPT

    used: set[str] = set()
    for path in sorted(SOURCE.rglob("*.py")):
        for block in _kept_blocks(ast.parse(path.read_text(encoding="utf-8"))):
            for item in block.items:
                call = item.context_expr
                assert isinstance(call, ast.Call) and isinstance(call.args[0], ast.Constant), (
                    f"{path}: kept() names its step with a literal"
                )
                used.add(call.args[0].value)
    assert used == set(KEPT)
    assert all(len(reason) > 40 for reason in KEPT.values())


def test_a_step_not_listed_is_refused() -> None:
    from noust.core.beyond_rehearsal import kept

    with pytest.raises(ValueError, match="not a step"), kept("anything.else"):
        pass


def test_outside_a_rehearsal_kept_changes_nothing() -> None:
    from noust.core.beyond_rehearsal import kept
    from noust.core.fs import get_fs
    from noust.core.runner import get_runner

    runner, filesystem = get_runner(), get_fs()
    with kept("gitlab.oauth_renewal"):
        assert get_runner() is runner and get_fs() is filesystem
        assert not is_rehearsal()


def test_inside_kept_a_plan_runs_for_real_and_rehearses_again_after() -> None:
    from noust.core import rehearsal_scope
    from noust.core.beyond_rehearsal import kept
    from noust.core.fs import RealFileSystem, get_fs
    from noust.core.plans.recorder import PlanFileSystem, PlanRunner
    from noust.core.runner import get_runner

    real = FakeRunner()
    set_runner(real)
    plan_runner = PlanRunner(real, scrub=lambda text: text)
    plan_fs = PlanFileSystem(scrub=lambda text: text)
    try:
        with rehearsal_scope.scoped(runner=plan_runner, fs=plan_fs):
            with kept("gitlab.oauth_renewal"):
                assert not is_rehearsal()
                assert get_runner() is real
                assert isinstance(get_fs(), RealFileSystem)
            assert is_rehearsal() and get_runner() is plan_runner and get_fs() is plan_fs
    finally:
        set_runner(None)
