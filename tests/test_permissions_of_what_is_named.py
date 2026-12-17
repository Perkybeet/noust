# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a request names in its body, or keeps by a number, is changed by who may where it lives.

Two people hold more than one role: Dora belongs to every team there is, and Carol to two of the
three. Both administer Acme and only read Globex, and what they hold in the first answers for nothing
of the second, here and through a central.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core import deploy_freeze
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import (  # noqa: F401
    StoreManager,
    fleet,
    served,
)
from tests.support.teams_support import World, build_world, make_person

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811

SHOP = "shop.acme.example"
BLOG = "blog.globex.example"
BOTH = pytest.mark.parametrize("who", ["dora", "carol"])


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    world = build_world(tmp_path, monkeypatch)
    for name, others in (("dora", ("globex", "default")), ("carol", ("globex",))):
        world.people[name] = make_person(
            world.teams, name, "viewer", team="acme", team_role="admin"
        )
        for team in others:
            world.teams.add_member(team, name, "viewer")
    return world


@pytest.fixture
def bridge(world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    return build_bridge(world, monkeypatch)


def frozen(world: World, who: str, domain: str) -> int:
    body = {"reason": "audit", "domain": domain, "hours": 2}
    return world.client.post("/api/deploy-freezes", json=body, headers=world.as_(who)).status_code


class TestFreezingAnApplication:
    @BOTH
    def test_it_takes_deploying_where_the_application_lives(self, world: World, who: str) -> None:
        assert frozen(world, who, BLOG) == 403
        assert deploy_freeze.list_freezes() == []
        assert frozen(world, who, SHOP) == 201

    @BOTH
    def test_lifting_takes_it_too(self, world: World, who: str) -> None:
        held = {
            domain: deploy_freeze.create("audit", domain=domain, until_hours=2, by="root")
            for domain in (BLOG, SHOP)
        }

        def lift(domain: str) -> int:
            path = f"/api/deploy-freezes/{held[domain].id}"
            return world.client.delete(path, headers=world.as_(who)).status_code

        assert lift(BLOG) == 403
        assert [f.domain for f in deploy_freeze.list_freezes()] == [SHOP, BLOG]
        assert lift(SHOP) == 200

    def test_a_team_that_is_not_seen_stays_absent(self, world: World) -> None:
        freeze = deploy_freeze.create("audit", domain=BLOG, until_hours=2, by="root")
        assert frozen(world, "alice", BLOG) == 404
        path = f"/api/deploy-freezes/{freeze.id}"
        assert world.client.delete(path, headers=world.as_("alice")).status_code == 404

    def test_who_runs_the_server_freezes_and_lifts_any(self, world: World) -> None:
        for headers in (world.as_("admin"), world.master):
            for domain in (SHOP, BLOG):
                body = {"reason": "audit", "domain": domain, "hours": 2}
                made = world.client.post("/api/deploy-freezes", json=body, headers=headers)
                assert made.status_code == 201, made.text
                path = f"/api/deploy-freezes/{made.json()['id']}"
                assert world.client.delete(path, headers=headers).status_code == 200

    def test_a_server_holds_a_central_to_what_it_says(self, world: World, bridge: Bridge) -> None:
        body = {"reason": "audit", "domain": SHOP, "hours": 2}
        assert bridge("alice", "POST", "/api/deploy-freezes", json=body)[1].status_code == 201
        world.teams.add_member("acme", "dora", "viewer")
        assert bridge("dora", "POST", "/api/deploy-freezes", json=body)[1].status_code == 403
        assert bridge("admin", "POST", "/api/deploy-freezes", json=body)[1].status_code == 201
