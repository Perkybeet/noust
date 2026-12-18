# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the server signs in to a code host with, by who chose the source.

Its GitHub App, the token its central leased and its GitLab connection are for the sources its
administrator chose: a team's person deploys with what the repository was given.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core import teams
from noust.core.exceptions import SourceError
from noust.core.store import GitHubAppRecord, GitHubInstallationRecord
from noust.core.teams import Scope, bind
from noust.deployers.helpers import preflight
from noust.managers.source_manager import SourceManager
from noust.web.auth import FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.source_reach_support import (  # noqa: F401
    SHOP,
    remote_calls,
    scope_of,
    set_source,
    world,
)
from tests.support.teams_support import World

# ruff: noqa: F811


@pytest.fixture
def github(world: World, monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """This server's App, installed on ``victim``; the installations it signed for."""
    from noust.integrations.github import app as github_app

    world.store.save_github_app(
        GitHubAppRecord(app_id=1, slug="noust", name="Noust", html_url="https://github.com/apps/n")
    )
    world.store.save_github_installation(
        GitHubInstallationRecord(installation_id=777, account="victim")
    )
    signed: list[int] = []

    def token(self: Any, installation_id: int) -> str:
        signed.append(installation_id)
        return f"TOKEN-{installation_id}"

    monkeypatch.setattr(github_app.GitHubApp, "installation_token", token)
    return signed


PAYROLL = "https://github.com/victim/payroll"


class TestTheAppOfTheServer:
    @pytest.mark.parametrize("named", [None, 777, 999])
    def test_it_does_not_sign_for_a_team(self, world, github, runner, named):
        answer = world.client.post(
            "/api/apps/inspect",
            headers=world.as_("alice"),
            json={"source": PAYROLL, "github_installation_id": named},
        )

        assert github == []
        assert answer.status_code >= 400 or remote_calls(runner)

    def test_it_signs_for_who_runs_the_server(self, world, github, runner):
        for who in (world.as_("admin"), world.master):
            world.client.post("/api/apps/inspect", headers=who, json={"source": PAYROLL})

        assert github and set(github) == {777}

    def test_it_signs_for_the_repository_of_an_application_the_team_was_given(
        self, world, github, runner
    ):
        set_source(world, SHOP, PAYROLL)
        world.store.set_github_installation(SHOP, 777)
        body = {"source": PAYROLL, "github_installation_id": 999}

        world.client.post("/api/apps/inspect", headers=world.as_("alice"), json=body)
        assert set(github) == {777}
        github.clear()
        world.client.post("/api/apps/inspect", headers=world.as_("bob"), json=body)
        assert github == []

    def test_an_update_of_what_a_team_chose_goes_without_it(self, world, github, runner):
        with bind(scope_of(world)):
            set_source(world, SHOP, PAYROLL)
        runner.script(["git"], stdout=f"{'a' * 40}\trefs/heads/main\n")

        SourceManager(domain=SHOP, github_installation_id=777).remote_head(PAYROLL, "main")

        assert github == []

    def test_what_is_written_back_is_not_signed_for_it_either(self, world, github):
        from noust.integrations.github import comments, pulls, statuses

        set_source(world, SHOP, PAYROLL)
        assert statuses.target_for(SHOP) is not None
        set_source(world, SHOP, "https://github.com/victim/other")
        with bind(scope_of(world)):
            set_source(world, SHOP, PAYROLL)
            with pytest.raises(Exception, match="no GitHub App that reaches"):
                pulls.list_open("victim/payroll", 777)

        assert statuses.target_for(SHOP) is None
        assert comments.upsert_pr_comment("victim/payroll", 1, "hello") is None
        assert github == []

    def test_the_installation_a_team_names_is_not_kept(self, world, monkeypatch):
        from unittest.mock import MagicMock

        from noust import deployers
        from noust.web import jobs

        deployer = MagicMock(last_deployment_id=None)
        deployer.deploy.return_value = True
        monkeypatch.setattr(deployers, "get_deployer", lambda kind, verbose=False: deployer)
        context: Any = MagicMock(job_id="1", cancelled=False)

        def deploy(scope: Scope | None) -> int | None:
            run = jobs.deploy_app_job
            if scope is not None:
                with bind(scope):
                    run = teams.as_asked(jobs.deploy_app_job)
            run(
                domain=SHOP,
                source=PAYROLL,
                app_type="nodejs",
                port=3999,
                github_installation_id=999,
                job_context=context,
            )
            return world.store.get_app(SHOP).github_installation_id

        assert deploy(scope_of(world)) is None
        assert deploy(None) == 999


class TestTheOtherAccessOfTheServer:
    def test_a_lease_of_the_central(self, world, runner):
        from noust.integrations.github.leases import SourceLeases

        SourceLeases().hold(
            central="nas",
            key="ghe",
            host="ghe.example.com",
            installation_id=5,
            repositories=["you/app"],
            token="ghs_leased",
            expires_in=3600,
        )
        source = "https://ghe.example.com/you/app.git"
        runner.script(["git"], stdout=f"{'a' * 40}\trefs/heads/main\n")

        SourceManager().remote_head(source, "main")
        assert "GIT_CONFIG_KEY_0" in remote_calls(runner)[-1][1]
        with bind(scope_of(world)):
            SourceManager().remote_head(source, "main")
        assert "GIT_CONFIG_KEY_0" not in remote_calls(runner)[-1][1]

    def test_the_connection_to_a_gitlab(self, world, runner, monkeypatch):
        from noust.integrations.gitlab.service import GitLabService
        from noust.managers.source_credentials import GitCredentialManager

        monkeypatch.setattr(GitCredentialManager, "any_stored", lambda self: True)
        monkeypatch.setattr(
            GitLabService, "credential_for_url", lambda self, url: ("oauth2", "glpat-server")
        )
        source = "https://gitlab.example.com/victim/app.git"
        runner.script(["git"], stdout=f"{'a' * 40}\trefs/heads/main\n")

        SourceManager().remote_head(source, "main")
        assert "GIT_CONFIG_KEY_0" in remote_calls(runner)[-1][1]
        with bind(scope_of(world)):
            SourceManager().remote_head(source, "main")
            set_source(world, SHOP, source)
        assert "GIT_CONFIG_KEY_0" not in remote_calls(runner)[-1][1]
        SourceManager(domain=SHOP).remote_head(source, "main")
        assert "GIT_CONFIG_KEY_0" not in remote_calls(runner)[-1][1]


class TestThroughTheCentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    def test_the_server_answers_as_it_does_here(self, world, bridge, github, runner):
        here = world.client.post(
            "/api/apps/inspect", headers=world.as_("alice"), json={"source": PAYROLL}
        )
        reached, there = bridge("alice", "POST", "/api/apps/inspect", json={"source": PAYROLL})
        assert (reached, there.status_code) == (True, here.status_code), there.text
        assert github == []

        bridge("admin", "POST", "/api/apps/inspect", json={"source": PAYROLL})
        assert set(github) == {777}

    def test_a_central_that_names_no_permission_over_the_server_is_heard_the_same(
        self, world, bridge, github, runner
    ):
        """A central of 4.1 to 4.3 names what the person may do, not what they may do to the server."""
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            bridge("alice", "POST", "/api/apps/inspect", json={"source": PAYROLL})
            assert github == []
            bridge("admin", "POST", "/api/apps/inspect", json={"source": PAYROLL})
        assert set(github) == {777}


class TestThePrivateRepositoryOfATeam:
    def test_it_says_whom_to_ask(self, world, runner):
        runner.script(
            ["git", "ls-remote"],
            exit_code=128,
            stderr="fatal: could not read Username for 'https://github.com': terminal prompts disabled",
        )
        with bind(scope_of(world)), pytest.raises(SourceError) as refused:
            preflight.repository_unreachable(runner, "https://github.com/victim/payroll")
        assert refused.value.coded.code == "source.repository_not_given"

        (issue, fix) = preflight.repository_unreachable(runner, "https://github.com/victim/payroll")
        assert "noust setup ssh" in fix


ROOT = Path(noust.__file__).parent


def test_the_access_of_the_server_reaches_git_in_one_place() -> None:
    signers = {"git_auth_environment", "leased_environment", "token_environment"}
    found = set()
    for path in sorted(ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", "") or getattr(node.func, "attr", "")
                if name in signers:
                    found.add(path.relative_to(ROOT).as_posix())
    assert found <= {"managers/source_reach.py", "integrations/github/app.py"}
