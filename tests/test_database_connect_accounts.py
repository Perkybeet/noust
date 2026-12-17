# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What ``connect`` says of an account: whether Noust keeps its password, of those that open the database.

Any other account is answered like one the engine does not have. Who reads the databases of the server
by their role there is answered about every account, as the list of accounts already does.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.managers.database.records import DatabaseLink, DatabaseRecords
from noust.managers.database.service import DatabaseService, _password_secret
from tests.support.node_bridge import build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world

# ruff: noqa: F811

PG = "postgresql"
CONNECT = f"/api/databases/databases/{PG}/shop_db/connect"


class Engine:
    """The part of an engine the tab asks."""

    ENGINE_NAME = PG
    DISPLAY_NAME = "PostgreSQL"
    DEFAULT_PORT = 5432
    instance = None
    tls_only_port = False

    def validate_database_name(self, name: str) -> str:
        return name

    def server_port(self) -> int:
        return 5432

    def listen_addresses(self) -> None:
        return None


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    world = build_world(tmp_path, monkeypatch)
    secrets = DatabaseService().secrets
    for name in ("shop_user", "shop_jobs", "blog_user", "reporting"):
        secrets.write(_password_secret(PG, name), f"secret-of-{name}")
    records = DatabaseRecords(world.store)
    for domain, database, owner, user in (
        ("shop.acme.example", "shop_db", "shop_user", "shop_jobs"),
        ("blog.globex.example", "blog_db", "blog_user", "blog_user"),
    ):
        row, app = world.store.get_database(database, PG), world.store.get_app(domain)
        assert row is not None and app is not None and app.id is not None
        row.username = owner
        world.store.update_database(row)
        records.save_link(DatabaseLink(app_id=app.id, engine=PG, db_name=database, username=user))
    monkeypatch.setattr(DatabaseService, "running", lambda self, _engine: Engine())
    monkeypatch.setattr(DatabaseService, "engine_exposure", lambda self, _manager: [])
    return world


def known(answer: Any) -> bool:
    assert answer.status_code == 200, answer.text
    assert "secret-of" not in answer.text
    return bool(answer.json()["password_known"])


@pytest.mark.parametrize("who", ["alice", "dana", "omar"])
def test_a_team_s_person_is_told_of_the_accounts_of_the_database(world: World, who: str) -> None:
    def ask(**query: str) -> bool:
        return known(world.client.get(CONNECT, headers=world.as_(who), params=query))

    assert ask()
    assert ask(username="shop_user") and ask(username="shop_jobs")
    for other in ("blog_user", "reporting", "nobody", "noust_ro_blog_db"):
        assert not ask(username=other), other


def test_an_account_given_a_profile_by_hand_is_not_thereby_the_database_s(world: World) -> None:
    """The profile is given by who manages the database, to any name they write."""
    DatabaseRecords(world.store).save_account(PG, "blog_user", db_name="shop_db", profile="owner")

    answer = world.client.get(CONNECT, headers=world.as_("alice"), params={"username": "blog_user"})

    assert not known(answer)


def test_who_reads_the_server_s_databases_is_told_of_every_account(world: World) -> None:
    for headers in (world.master, world.as_("admin")):
        for name in ("shop_user", "blog_user", "reporting"):
            assert known(world.client.get(CONNECT, headers=headers, params={"username": name}))


def test_the_command_line_is_told_of_every_account(world: World) -> None:
    assert DatabaseService().connection_info(PG, "shop_db", username="reporting")["password_known"]


def test_through_a_central_it_is_the_same(
    world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = build_bridge(world, monkeypatch)

    def ask(who: str, name: str) -> bool:
        reached, answer = bridge(who, "GET", CONNECT, params={"username": name})
        assert reached
        return known(answer)

    assert ask("alice", "shop_user")
    assert not ask("alice", "reporting")
    assert ask("admin", "reporting")
