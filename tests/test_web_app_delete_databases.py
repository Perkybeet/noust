# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Deleting an application with its databases: whose they are, and who may drop them.

Only what is the application's own goes with it, and whoever asks holds ``databases.manage`` there, which
is what dropping one of them alone needs.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.store import Database
from noust.deployers.lifecycle import deletion_databases
from noust.managers.database.records import DatabaseLink, DatabaseRecords
from noust.web.api import apps
from tests.support.teams_support import World, build_world, make_person

SHOP, BLOG = "shop.acme.example", "blog.globex.example"
PG = "postgresql"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    world = build_world(tmp_path, monkeypatch)
    world.people["paula"] = make_person(
        world.teams,
        "paula",
        "viewer",
        team="acme",
        team_role="admin",
        permissions=["self", "apps.read", "apps.manage"],
    )
    return world


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []

    def create_job(**job: Any) -> Any:
        jobs.append(job["kwargs"])
        return SimpleNamespace(
            id="job-1", status=SimpleNamespace(value="pending"), to_dict=lambda: {"id": "job-1"}
        )

    monkeypatch.setattr(apps, "get_job_manager", lambda: SimpleNamespace(create_job=create_job))
    return jobs


def delete(world: World, who: str, query: str = "?remove_databases=true") -> Any:
    return world.client.delete(f"/api/apps/{SHOP}{query}", headers=world.as_(who))


def test_who_may_not_drop_a_database_does_not_drop_it_with_its_application(world, queued):
    answer = delete(world, "paula")

    assert answer.status_code == 403, answer.text
    assert queued == []


@pytest.mark.parametrize("who", ["alice", "admin"])
def test_who_may_does(world, queued, who):
    assert delete(world, who).status_code == 202
    assert queued[0]["remove_databases"] is True


def test_the_application_alone_asks_for_nothing_more(world, queued):
    assert delete(world, "paula", "").status_code == 202


def test_an_application_with_no_database_of_its_own_asks_for_nothing_more(world, queued):
    row = world.store.get_database("shop_db", PG)
    row.app_id = None
    world.store.update_database(row)

    assert delete(world, "paula").status_code == 202


def test_what_another_application_uses_or_owns_is_not_dropped(world):
    shop, blog = world.store.get_app(SHOP), world.store.get_app(BLOG)
    records = DatabaseRecords(world.store)
    records.save_link(DatabaseLink(app_id=shop.id, engine=PG, db_name="blog_db", username="u"))
    records.save_link(DatabaseLink(app_id=blog.id, engine=PG, db_name="shop_db", username="u"))

    assert [(d.name, d.will_drop) for d in deletion_databases(SHOP)] == [
        ("shop_db", False),
        ("blog_db", False),
    ]


def test_a_team_s_person_cannot_make_another_team_s_database_the_application_s(world):
    globex = world.targets["globex"]
    world.store.create_database(
        Database(
            name="left_behind",
            engine=PG,
            project_id=globex.project_id,
            environment_id=globex.environment_id,
        )
    )

    answer = world.client.post(
        f"/api/apps/{SHOP}/databases/link",
        headers=world.as_("alice"),
        json={"engine": PG, "database": "left_behind"},
    )

    assert answer.status_code == 404, answer.text
    assert world.store.get_database("left_behind", PG).app_id is None
