# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A server with two teams in it, for the tests of teams and of the scope filter.

``acme`` and ``globex`` each own an application with a site, a database and a
backup schedule, a deployment and a job, and each has people in it. Everything
is in the store the console serves, so what a test asks over HTTP is what a
real principal would be answered.

The people are accounts with API tokens (``Authorization: Bearer``): a token is
the credential a script holds, carries its owner's teams, and needs no second
factor to be created, which keeps the tests about scope and not about sign-in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from noust.core.accounts import AuthPolicy, passwords
from noust.core.store import (
    App,
    BackupScheduleRecord,
    Database,
    JobRecord,
    NoustStore,
    Site,
)
from noust.core.teams import Scope, Target, TeamStore
from noust.web.auth import CSRF_HEADER_NAME, SecurityConfig
from noust.web.server import create_app, get_token_manager

PASSWORD = "correct horse battery staple"


@dataclass
class Person:
    """
    One account and the credential it holds.

    Attributes:
        username: The account.
        token: Its API token, in clear.
        headers: What a request carries to act as it.
    """

    username: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        """The Authorization header."""
        return {"Authorization": f"Bearer {self.token}"}


@dataclass
class World:
    """
    Everything a two-team test needs.

    Attributes:
        client: The console, as it is served.
        store: Its store.
        teams: The team store over it.
        people: Accounts by name, with their tokens.
        targets: Where each team's default project is, by team slug.
        master: The master token's header.
    """

    client: TestClient
    store: NoustStore
    teams: TeamStore
    people: dict[str, Person] = field(default_factory=dict)
    targets: dict[str, Target] = field(default_factory=dict)
    master: dict[str, str] = field(default_factory=dict)
    deployments: dict[str, int] = field(default_factory=dict)

    def as_(self, name: str) -> dict[str, str]:
        """
        Args:
            name: One of the people.

        Returns:
            The headers that act as it.
        """
        return self.people[name].headers


class SignedIn:
    """
    An account signed in to the console in a browser of its own: a person, which an API token is not.

    Attributes:
        client: The browser, holding the session's cookies.
        csrf: What a change made with the cookie carries as the CSRF header.
    """

    def __init__(self, app: Any, username: str) -> None:
        """
        Args:
            app: The console.
            username: An account made with :func:`make_person` (its password is the shared one).
        """
        self.client = TestClient(app, client=("testclient", 50000))
        response = self.client.post(
            "/api/auth/login", json={"username": username, "password": PASSWORD}
        )
        assert response.status_code == 200, response.text
        self.csrf = response.json()["csrf_token"]

    @property
    def headers(self) -> dict[str, str]:
        """What a change made with the session carries."""
        return {CSRF_HEADER_NAME: self.csrf}


def sign_in(world: World, username: str) -> SignedIn:
    """
    Sign an account in, as a person: the call of a person is not an API token's, and what is for
    people only (the built-in assistant, the approval policy) refuses a token.

    Args:
        world: The world the account is in.
        username: The account.

    Returns:
        The browser it signed in with.
    """
    return SignedIn(world.client.app, username)


def make_operator(world: World, username: str, role: str = "operator") -> Person:
    """
    Create an account with a role on the server that belongs to every team, where it only reads.

    Args:
        world: The world.
        username: The account's name.
        role: Its role on the server.

    Returns:
        The person, kept among the world's.
    """
    person = make_person(world.teams, username, role)
    for team in world.teams.list_teams():
        if team.slug != "default":
            world.teams.add_member(team.slug, username, "viewer")
    world.people[username] = person
    return person


def make_person(
    world_teams: TeamStore,
    username: str,
    role: str,
    *,
    team: str | None = None,
    team_role: str | None = None,
    permissions: list[str] | None = None,
) -> Person:
    """
    Create an account, put it in one team, and give it a token.

    Args:
        world_teams: The team store.
        username: The account's name.
        role: Its instance role.
        team: The team it belongs to, instead of the default one.
        team_role: Its role there.
        permissions: What its token holds; everything its owner holds when omitted.

    Returns:
        The person.
    """
    manager = get_token_manager().accounts
    account = manager.create(username, role, password=PASSWORD, join_default_team=team is None)
    if team is not None:
        world_teams.add_member(team, username, team_role or "viewer")
    issued = get_token_manager().create_api_token(
        f"{username}-token",
        "admin",
        None,
        owner=account,
        allow_elevated=True,
        permissions=permissions,
    )
    return Person(username, issued["token"])


def unowned_token(*permissions: str) -> dict[str, str]:
    """
    Issue a token that belongs to no account.

    Args:
        permissions: What it holds.

    Returns:
        The headers of a request that presents it.
    """
    issued = get_token_manager().create_api_token(
        f"unowned-{len(permissions)}",
        "admin",
        None,
        permissions=list(permissions),
        allow_elevated=True,
    )
    return {"Authorization": f"Bearer {issued['token']}"}


def make_app(
    store: NoustStore,
    domain: str,
    target: Target,
    tmp_path: Path,
    *,
    with_schedule: bool = True,
    deployments: dict[str, int] | None = None,
) -> App:
    """
    Record an application and what belongs to it, in a project.

    Args:
        store: The store.
        domain: The application's domain.
        target: The project and environment it lives in.
        tmp_path: A directory to name as its home.
        with_schedule: Also record a backup schedule for it.

    Returns:
        The application.
    """
    app = store.create_app(
        App(
            domain=domain,
            app_type="nodejs",
            app_path=str(tmp_path / domain),
            port=3000,
            status="running",
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )
    store.create_site(
        Site(app_id=app.id, domain=domain, config_path=f"/etc/nginx/sites-available/{domain}")
    )
    store.create_database(
        Database(app_id=app.id, name=domain.split(".")[0] + "_db", engine="postgresql")
    )
    if with_schedule:
        store.save_backup_schedule(BackupScheduleRecord(app_domain=domain, schedule="daily"))
    deployment = store.record_deployment_start(domain, "panel", git_commit="abc1234")
    if deployments is not None:
        deployments[domain] = deployment
    store.create_job(
        JobRecord(
            id=f"job-{domain.split('.')[0]}",
            type="deploy",
            name=f"Deploy {domain}",
            status="completed",
            domain=domain,
        )
    )
    return app


def build_world(
    tmp_path: Path,
    monkeypatch: Any,
    *,
    teams: tuple[str, ...] = ("acme", "globex"),
    people: bool = True,
) -> World:
    """
    Build the console with two teams, their resources and their people.

    Args:
        tmp_path: Per-test directory.
        monkeypatch: Patching helper, to keep scrypt cheap.
        teams: The teams besides the default one. Without them the server is one nobody organised,
            with an administrator and nothing in it.
        people: Make the accounts; without them the server has none.

    Returns:
        The world.
    """
    monkeypatch.setattr(passwords, "COST", (2**4, 8, 1))
    monkeypatch.setattr(passwords, "_dummy_hash", None)
    NoustStore.reset_instance()
    store = NoustStore(tmp_path / "noust.db")
    team_store = TeamStore(store)
    config = SecurityConfig(
        state_dir=tmp_path / "state", rate_limit_requests=100_000, auth_policy=AuthPolicy()
    )
    client = TestClient(create_app(config), client=("testclient", 50000))
    world = World(client=client, store=store, teams=team_store)
    world.master = {"Authorization": f"Bearer {get_token_manager().generate_master_token()}"}

    for slug in teams:
        team_store.create_team(slug.title(), slug=slug)
        world.targets[slug] = team_store.resolve_target(Scope.everything(), team=slug)
    if people:
        world.people["admin"] = make_person(team_store, "root-admin", "admin")
    if not teams:
        return world

    make_app(
        store, "shop.acme.example", world.targets["acme"], tmp_path, deployments=world.deployments
    )
    make_app(
        store,
        "blog.globex.example",
        world.targets["globex"],
        tmp_path,
        deployments=world.deployments,
    )

    world.people["alice"] = make_person(
        team_store, "alice", "viewer", team="acme", team_role="admin"
    )
    world.people["bob"] = make_person(team_store, "bob", "viewer", team="globex", team_role="admin")
    world.people["dana"] = make_person(
        team_store, "dana", "viewer", team="acme", team_role="viewer"
    )
    world.people["omar"] = make_person(
        team_store, "omar", "operator", team="acme", team_role="operator"
    )
    world.people["sec"] = make_person(
        teams, "sofia", "security", permissions=["accounts.manage", "accounts.read", "apps.read"]
    )
    world.people["aud"] = make_person(team_store, "aurora", "auditor")
    return world
