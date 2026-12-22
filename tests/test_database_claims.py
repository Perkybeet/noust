# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which database an application is given when one is made for it: its own, whatever the engine.

A name that is taken is reused only when it is recorded as this application's, and by an application
of the team the database belongs to.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.exceptions import DatabaseError
from noust.core.secrets import SecretStore
from noust.core.store import App, NoustStore
from noust.core.teams import Scope, TeamStore, bind, ownership_target
from noust.deployers.helpers import databases as helper
from noust.managers.database.service import DatabaseService

SHOP, BLOG = "shop.acme.example", "blog.globex.example"


class Engine:
    """An engine whose accounts and databases are made by the service itself."""

    DISPLAY_NAME = "An engine"
    DEFAULT_PORT = 27017
    instance = None

    def __init__(self, name: str) -> None:
        self.ENGINE_NAME = self.engine_type = name
        self.databases: set[str] = set()
        self.users: set[str] = set()
        self.given: list[tuple[str, str]] = []

    def is_installed(self) -> bool:
        return True

    def validate_database_name(self, name: str) -> str:
        return name

    validate_user_name = validate_database_name

    def server_port(self) -> int:
        return self.DEFAULT_PORT

    def database_exists(self, name: str) -> bool:
        return name in self.databases

    def user_exists(self, name: str, **_: Any) -> bool:
        return name in self.users

    def create_database(self, name: str, **_: Any) -> Any:
        self.databases.add(name)
        return SimpleNamespace()

    def create_user(self, name: str, password: str | None = None, **_: Any) -> tuple[Any, str]:
        self.users.add(name)
        return SimpleNamespace(), password or f"secret-of-{name}"

    def apply_profile(self, user: str, database: str, *_: Any, **__: Any) -> None:
        self.given.append((user, database))

    def grant_privileges(self, username: str, database: str, **_: Any) -> None:
        self.given.append((username, database))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    yield instance
    instance.close()
    NoustStore.reset_instance()


@pytest.fixture
def targets(store: NoustStore) -> dict[str, Any]:
    teams = TeamStore(store)
    for slug in ("acme", "globex"):
        teams.create_team(slug.title(), slug=slug)
    return {
        slug: teams.resolve_target(Scope.everything(), team=slug) for slug in ("acme", "globex")
    }


@pytest.fixture(params=["mongodb", "clickhouse", "postgresql"])
def engine(request: pytest.FixtureRequest) -> Engine:
    return Engine(request.param)


@pytest.fixture
def service(store: NoustStore, tmp_path: Path) -> DatabaseService:
    return DatabaseService(store=store, secrets=SecretStore(root=tmp_path / "secrets"))


def app_of(store: NoustStore, domain: str, target: Any, tmp_path: Path) -> App:
    return store.create_app(
        App(
            domain=domain,
            app_path=str(tmp_path / domain),
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )


def test_another_application_s_database_is_not_given_by_naming_it(
    service, store, targets, engine, tmp_path
):
    blog = app_of(store, BLOG, targets["globex"], tmp_path)
    service._provision(BLOG, engine, "orders", app=blog)
    engine.given.clear()

    with pytest.raises(DatabaseError, match="belongs to"):
        service._provision(
            SHOP, engine, "orders", app=app_of(store, SHOP, targets["acme"], tmp_path)
        )

    assert engine.given == []
    assert "shop_acme_example_user" not in engine.users


def test_one_noust_did_not_make_is_not_given_either(service, store, targets, engine, tmp_path):
    engine.databases.add("by_hand")

    with pytest.raises(DatabaseError, match="already exists"):
        service._provision(
            SHOP, engine, "by_hand", app=app_of(store, SHOP, targets["acme"], tmp_path)
        )

    assert engine.given == []


def test_a_first_deploy_that_failed_finds_its_database_again(service, store, targets, engine):
    acme = targets["acme"]
    for _ in range(2):
        with ownership_target(acme.project_id, acme.environment_id):
            name, user, _created = service._provision(SHOP, engine, None, app=None)

    row = store.get_database(name, engine.ENGINE_NAME)
    assert (row.username, row.project_id) == (user, acme.project_id)
    assert len(engine.databases) == 1


def test_what_a_deleted_application_left_stays_its_team_s(
    service, store, targets, engine, tmp_path
):
    """The domain is free again; the database is not."""
    blog = app_of(store, BLOG, targets["globex"], tmp_path)
    service._provision(BLOG, engine, None, app=blog)
    store.delete_app(BLOG)
    with team_person(targets["acme"]), pytest.raises(DatabaseError):
        service._provision(BLOG, engine, None, app=None)

    with team_person(targets["globex"]):
        _name, _user, created = service._provision(BLOG, engine, None, app=None)
    assert created is False


def test_the_command_line_takes_back_what_an_application_left(
    service, store, targets, engine, tmp_path
):
    blog = app_of(store, BLOG, targets["globex"], tmp_path)
    service._provision(BLOG, engine, None, app=blog)
    store.delete_app(BLOG)

    _name, _user, created = service._provision(BLOG, engine, None, app=None)

    assert created is False


@contextmanager
def team_person(target: Any) -> Iterator[None]:
    """Somebody of a team, who runs nothing on the server, makes an application in it."""
    with (
        bind(Scope(team_roles={target.team_id: "admin"}, account_id=7)),
        ownership_target(target.project_id, target.environment_id),
    ):
        yield


@pytest.mark.parametrize("database_kept", [True, False])
def test_the_account_a_deleted_application_left_is_not_another_team_s(
    service, store, targets, engine, tmp_path, monkeypatch, database_kept
):
    """Its password opens what it left, so a database of another name does not reuse it."""
    monkeypatch.setattr(service, "running", lambda *_a, **_k: engine)
    engine.drop_database = lambda name, **_: engine.databases.discard(name)
    engine.drop_read_only_account = lambda name: None
    _name, user, _ = service._provision(
        BLOG, engine, "orders", app=app_of(store, BLOG, targets["globex"], tmp_path)
    )
    if not database_kept:
        service.drop(engine.ENGINE_NAME, "orders", keep_backup=False, unlink=True)
    store.delete_app(BLOG)
    engine.given.clear()

    with team_person(targets["acme"]), pytest.raises(DatabaseError) as refused:
        service._provision(BLOG, engine, "other", app=None)

    assert refused.value.coded.code == "databases.account_unavailable"
    assert "other" not in engine.databases
    assert engine.given == []
    with team_person(targets["globex"]):
        assert service._provision(BLOG, engine, "other", app=None)[1] == user


def test_an_account_nobody_can_say_the_team_of_is_only_the_server_s_to_give(
    service, store, targets, engine, tmp_path
):
    """What a version that did not write the team down left."""
    app = app_of(store, BLOG, targets["globex"], tmp_path)
    name, user, _ = service._provision(BLOG, engine, None, app=app)
    store.delete_database(name, engine.ENGINE_NAME)
    service.secrets.delete(helper._team_secret(engine.ENGINE_NAME, user))
    store.delete_app(BLOG)

    with team_person(targets["globex"]), pytest.raises(DatabaseError):
        service._provision(BLOG, engine, "other", app=None)

    assert service._provision(BLOG, engine, "other", app=None)[1] == user


@pytest.mark.parametrize("database_kept", [True, False])
def test_who_runs_the_server_gives_it_to_the_team_they_make_the_application_in(
    service, store, targets, engine, tmp_path, database_kept
):
    app = app_of(store, BLOG, targets["globex"], tmp_path)
    name, user, _ = service._provision(BLOG, engine, "orders", app=app)
    if not database_kept:
        helper.forget_database(store, service.secrets, engine.ENGINE_NAME, name)
    store.delete_app(BLOG)
    acme = targets["acme"]

    with bind(Scope.everything()), ownership_target(acme.project_id, acme.environment_id):
        assert service._provision(BLOG, engine, "other", app=None)[1] == user


@pytest.mark.parametrize("before", ["made by an older version", "moved from another team"])
def test_dropping_a_database_writes_down_whose_its_account_is_then(
    service, store, targets, engine, tmp_path, monkeypatch, before
):
    """The account stays, and its team is the last its database had."""
    monkeypatch.setattr(service, "running", lambda *_a, **_k: engine)
    engine.drop_database = lambda name, **_: engine.databases.discard(name)
    engine.drop_read_only_account = lambda name: None
    team = "globex" if "older" in before else "acme"
    app = app_of(store, BLOG, targets[team], tmp_path)
    name, user, _ = service._provision(BLOG, engine, None, app=app)
    store.link_database_to_app(name, engine.ENGINE_NAME, BLOG)
    if team == "globex":
        service.secrets.delete(helper._team_secret(engine.ENGINE_NAME, user))
    else:
        TeamStore(store).move_app_to(Scope.everything(), BLOG, team="globex")

    service.drop(engine.ENGINE_NAME, name, keep_backup=False, unlink=True)
    store.delete_app(BLOG)

    with team_person(targets["acme"]), pytest.raises(DatabaseError):
        service._provision(BLOG, engine, None, app=None)
    with team_person(targets["globex"]):
        assert service._provision(BLOG, engine, None, app=None)[1] == user


def test_an_application_that_moved_keeps_its_account(service, store, targets, engine, tmp_path):
    app = app_of(store, BLOG, targets["globex"], tmp_path)
    name, user, _ = service._provision(BLOG, engine, None, app=app)
    store.link_database_to_app(name, engine.ENGINE_NAME, BLOG)
    TeamStore(store).move_app_to(Scope.everything(), BLOG, team="acme")

    with team_person(targets["acme"]):
        assert service._provision(BLOG, engine, "second", app=store.get_app(BLOG))[1] == user


def test_a_database_s_owner_is_named_only_to_who_sees_it(service, store, targets, engine, tmp_path):
    service._provision(BLOG, engine, "orders", app=app_of(store, BLOG, targets["globex"], tmp_path))
    store.link_database_to_app("orders", engine.ENGINE_NAME, BLOG)

    with team_person(targets["acme"]), pytest.raises(DatabaseError) as refused:
        service._provision(SHOP, engine, "orders", app=None)

    assert refused.value.coded.code == "databases.database_unavailable"
    assert BLOG not in f"{refused.value} {refused.value.details}"


def test_every_engine_s_database_is_claimed_before_it_is_touched(store, tmp_path, monkeypatch):
    """One door: an engine Noust provisions another way asks the same question."""
    asked: list[str] = []
    real = helper._check_database
    monkeypatch.setattr(
        helper, "_check_database", lambda *a, **k: asked.append(a[2]) or real(*a, **k)
    )
    service = DatabaseService(store=store, secrets=SecretStore(root=tmp_path / "secrets"))

    for name in ("postgresql", "mysql", "mongodb", "clickhouse"):
        service._provision("new.example.com", Engine(name), None, app=None)

    assert asked == ["postgresql", "mysql", "mongodb", "clickhouse"]
