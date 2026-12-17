# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a certificate may be ordered for: the names of the application it is for, proven in Noust's webroot.

certbot proves any name this server answers for and writes where it is told, as root. Both are for who
runs the server; a team's person orders for its own names.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import noust
from noust.managers.cert_manager import DEFAULT_WEBROOT
from noust.web.api import certs, jobs
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world, make_app

# ruff: noqa: F811

SHOP, BLOG = "shop.acme.example", "blog.globex.example"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def ordered(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    queue: list[dict[str, Any]] = []

    def create_job(**job: Any) -> Any:
        queue.append(job["kwargs"])
        return SimpleNamespace(
            id="job-1", status=SimpleNamespace(value="pending"), to_dict=lambda: {"id": "job-1"}
        )

    for module in (certs, jobs):
        monkeypatch.setattr(
            module, "get_job_manager", lambda: SimpleNamespace(create_job=create_job)
        )
    return queue


def order(world: World, who: dict[str, str], domain: str = SHOP, **body: Any) -> Any:
    return world.client.post(f"/api/certs/{domain}", headers=who, json=body)


@pytest.mark.parametrize(
    "name", [BLOG, BLOG.upper(), "api." + BLOG, "acme.example", "free.example"]
)
def test_a_name_of_something_else_is_refused(world, ordered, name):
    answer = order(world, world.as_("alice"), domains=["www." + SHOP, name])

    assert answer.status_code == 403, answer.text
    assert answer.json()["coded"]["code"] == "scope.name_not_of_app"
    assert ordered == []


@pytest.mark.parametrize("method", ["webroot", None])
def test_a_directory_of_the_caller_s_is_refused(world, ordered, method):
    answer = order(world, world.as_("alice"), method=method, webroot="/etc/nginx")

    assert answer.status_code == 403, answer.text
    assert ordered == []


def test_the_www_of_a_bare_name_that_another_application_has_is_refused(world, ordered, tmp_path):
    make_app(world.store, "acme.example", world.targets["acme"], tmp_path)
    make_app(world.store, "www.acme.example", world.targets["globex"], tmp_path)

    answer = order(world, world.as_("alice"), "acme.example", include_www=True)
    by_job = world.client.post(
        "/api/jobs/cert",
        headers=world.as_("alice"),
        json={"domain": "acme.example", "include_www": True},
    )

    assert (answer.status_code, by_job.status_code) == (403, 403), by_job.text
    assert ordered == []


def test_its_own_names_are_ordered(world, ordered):
    world.store.add_domain(SHOP, "shop.example.org", "alias")

    for body in (
        {},
        {"domains": ["www." + SHOP, "shop.example.org"], "include_www": True},
        {"method": "webroot"},
        {"method": "webroot", "webroot": str(DEFAULT_WEBROOT)},
    ):
        assert order(world, world.as_("alice"), **body).status_code == 202
    assert order(world, world.as_("alice"), "shop.example.org", domains=[SHOP]).status_code == 202
    assert len(ordered) == 5


def test_who_runs_the_server_orders_any(world, ordered):
    for who in (world.as_("admin"), world.master):
        answer = order(world, who, domains=[BLOG, "free.example"], webroot="/srv/www")
        assert answer.status_code == 202, answer.text


class TestThroughACentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    @pytest.mark.parametrize(
        ("who", "body", "status"),
        [
            ("alice", {"domains": [BLOG]}, 403),
            ("alice", {"webroot": "/etc/nginx"}, 403),
            ("alice", {"domains": ["www." + SHOP]}, 202),
            ("admin", {"domains": [BLOG], "webroot": "/srv/www"}, 202),
        ],
    )
    def test_the_server_answers_as_it_does_here(self, ordered, bridge, who, body, status):
        reached, answer = bridge(who, "POST", f"/api/certs/{SHOP}", json=body)

        assert (reached, answer.status_code) == (True, status), answer.text


def test_every_route_that_orders_one_judges_the_order() -> None:
    root = Path(noust.__file__).parent / "web" / "api"
    unjudged, judged = [], []
    for path in sorted(root.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            names = {node.id for node in ast.walk(function) if isinstance(node, ast.Name)}
            if "cert_create_job" in names:
                (judged if "require_own_order" in names else unjudged).append(function.name)

    assert unjudged == []
    assert sorted(judged) == ["create_cert_job", "create_certificate"]
