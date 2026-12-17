# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Who may ask an installation to install what the server lacks, by each of the two ways in.

``install_requirements`` installs packages as root: it is the server's, whoever's application the
recipe is for. ``POST /api/recipes/{name}/install`` and ``POST /api/apps`` with a recipe queue the
same deployment, so they ask for the same things.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.web.api import apps as apps_api
from noust.web.jobs import JobStatus
from tests.support.teams_support import World, build_world, make_person, sign_in


class Jobs:
    """A job manager that only writes down what it was asked to queue."""

    def __init__(self) -> None:
        self.queued: list[dict[str, Any]] = []

    def create_job(self, **kwargs: Any) -> Any:
        self.queued.append(kwargs["kwargs"])

        class Job:
            id = "job-1"
            name = "Deploy"

            status = JobStatus.PENDING

            def to_dict(self) -> dict[str, Any]:
                return {"id": self.id}

        return Job()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def jobs(monkeypatch: pytest.MonkeyPatch) -> Jobs:
    recorder = Jobs()
    monkeypatch.setattr(apps_api, "get_job_manager", lambda: recorder)
    return recorder


def ask(way: str, domain: str, **extra: Any) -> tuple[str, dict[str, Any]]:
    """
    Args:
        way: ``apps`` or ``recipes``.
        domain: Where it would be installed.
        **extra: The rest of the body.

    Returns:
        The path and the body that install the same recipe by that way.
    """
    if way == "apps":
        return "/api/apps", {"domain": domain, "recipe": "wordpress", **extra}
    return "/api/recipes/wordpress/install", {"domain": domain, **extra}


WAYS = pytest.mark.parametrize("way", ["apps", "recipes"])


@WAYS
def test_a_member_of_a_team_cannot_install_packages_on_the_server(
    world: World, jobs: Jobs, way: str
) -> None:
    world.people["tess"] = make_person(
        world.teams, "tess", "viewer", team="acme", team_role="admin"
    )
    path, body = ask(way, "blog.example.com", install_requirements=True)
    response = world.client.post(path, json=body, headers=world.as_("tess"))
    assert response.status_code == 403, response.text
    assert response.json()["error"] == "instance_scope_required"
    assert jobs.queued == []


def test_the_same_member_installs_a_recipe_that_asks_nothing_of_the_server(
    world: World, jobs: Jobs
) -> None:
    # Through /api/apps only: the catalogue's own route is the server's, for anybody in a team.
    world.people["tess"] = make_person(
        world.teams, "tess", "viewer", team="acme", team_role="admin"
    )
    path, body = ask("apps", "blog.example.com")
    response = world.client.post(path, json=body, headers=world.as_("tess"))
    assert response.status_code == 202, response.text
    assert [job["install_requirements"] for job in jobs.queued] == [False]


@WAYS
def test_an_operator_without_the_servers_permission_is_refused(
    world: World, jobs: Jobs, way: str
) -> None:
    world.people["olga"] = make_person(
        world.teams, "olga", "admin", permissions=["apps.read", "apps.manage"]
    )
    path, body = ask(way, "blog.example.com", install_requirements=True)
    response = world.client.post(path, json=body, headers=world.as_("olga"))
    assert response.status_code == 403, response.text
    assert jobs.queued == []


@WAYS
def test_an_administrator_signed_in_is_asked_to_confirm(world: World, jobs: Jobs, way: str) -> None:
    make_person(world.teams, "ada", "admin")
    ada = sign_in(world, "ada")
    path, body = ask(way, "blog.example.com", install_requirements=True)
    response = ada.client.post(path, json=body, headers=ada.headers)
    assert response.status_code == 403, response.text
    assert response.json()["error"] == "elevation_required"
    assert jobs.queued == []


@WAYS
def test_the_master_token_installs_them(world: World, jobs: Jobs, way: str) -> None:
    path, body = ask(way, "blog.example.com", install_requirements=True)
    response = world.client.post(path, json=body, headers=world.master)
    assert response.status_code == 202, response.text
    assert [job["install_requirements"] for job in jobs.queued] == [True]
