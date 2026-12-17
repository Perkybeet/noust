# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Who reads a request the approval policy made: whoever holds what its call needs where it lands.

A request about an application is judged where the application lives. One about the server itself, or
about a domain the caller finds no application for, is judged by what the caller may do to the server
as a whole, which a role in a team never gives, here and through a central.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from noust.core.accounts.approvals import (
    ORIGIN_POLICY,
    POLICY_RULE,
    ApprovalActor,
    ApprovalManager,
    snapshot,
)
from noust.web.auth import FLEET_ACTOR_HEADER, FLEET_ACTOR_PERMISSIONS_HEADER
from noust.web.auth.constants import FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER
from noust.web.permissions import Permission
from noust.web.permissions.roles import VIEWER
from noust.web.server import get_token_manager
from tests.support.teams_support import World, build_world, make_person

SHOP = "shop.acme.example"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    """Dora administers one team and reads every other, so no team is hidden from her."""
    world = build_world(tmp_path, monkeypatch)
    world.people["dora"] = make_person(
        world.teams, "dora", "viewer", team="acme", team_role="admin"
    )
    for team in ("globex", "default"):
        world.teams.add_member(team, "dora", "viewer")
    return world


def asked(world: World, domain: str | None) -> int:
    """A request a token of somebody else made, for a call that needs ``apps.manage``."""
    path = "/api/cron" if domain is None else f"/api/apps/{domain}/limits"
    digest, parameters = snapshot("POST", path, [], b"{}")
    request, _ = ApprovalManager(world.store).request(
        POLICY_RULE,
        method="POST",
        path=path,
        parameters=parameters,
        fingerprint=digest,
        reason=None,
        requester=ApprovalActor(kind="token", id="ci", name="token:ci", role="admin"),
        origin=ORIGIN_POLICY,
        caller="token",
        environment="production",
        domain=domain,
        needs=(Permission.APPS_MANAGE,),
    )
    return int(request.id)


def reads(client: TestClient, number: int, headers: dict[str, str]) -> bool:
    answer = client.get(f"/api/approvals/{number}", headers=headers)
    assert answer.status_code in (200, 404), answer.text
    return answer.status_code == 200


@pytest.mark.parametrize("domain", [None, "gone.example"])
def test_one_about_the_server_is_read_by_who_runs_it(world: World, domain: str | None) -> None:
    number = asked(world, domain)

    assert reads(world.client, number, world.as_("admin"))
    for who in ("dora", "alice", "omar"):
        assert not reads(world.client, number, world.as_(who)), who


def test_one_about_an_application_is_read_by_who_holds_it_there(world: World) -> None:
    number = asked(world, SHOP)

    for who in ("admin", "dora", "alice"):
        assert reads(world.client, number, world.as_(who)), who
    assert not reads(world.client, number, world.as_("bob"))


@pytest.mark.parametrize("domain", [None, "gone.example"])
def test_through_a_central_it_is_what_the_central_says_of_the_person(
    world: World, domain: str | None
) -> None:
    number = asked(world, domain)
    token = get_token_manager().create_fleet_token("fleet-office")["token"]
    server = TestClient(
        world.client.app, base_url="http://127.0.0.1:8080", client=("127.0.0.1", 50002)
    )

    def said(on_the_server: frozenset[str] | None) -> dict[str, str]:
        held = VIEWER | {Permission.APPS_MANAGE}
        headers = {
            "Authorization": f"Bearer {token}",
            FLEET_ACTOR_HEADER: "dora",
            FLEET_ACTOR_PERMISSIONS_HEADER: ",".join(sorted(held)),
        }
        if on_the_server is not None:
            headers[FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER] = ",".join(sorted(on_the_server))
        return headers

    assert reads(server, number, said(VIEWER | {Permission.APPS_MANAGE}))
    assert not reads(server, number, said(VIEWER))
    # A central that does not tell one thing from the other speaks for somebody of a team.
    assert not reads(server, number, said(None))


@pytest.mark.parametrize("domain", [None, "gone.example"])
def test_a_token_nobody_owns_reads_what_it_holds_and_no_more(
    world: World, domain: str | None
) -> None:
    number = asked(world, domain)
    issue = get_token_manager().create_api_token

    def said(name: str, scope: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {issue(name, scope)['token']}"}

    assert reads(world.client, number, said("wide", "admin"))
    assert not reads(world.client, number, said("narrow", "read"))
