# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a person of a team may name on a server whose central is older than it.

A server is updated before its central. From 4.1 to 4.3 a central says what a person may do and not
whether it is over the server itself, so the ports, the names and the accounts a call brings are held
to the applications', as they are with a central that says it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from noust.core.permission_catalog import Permission
from noust.web.permissions.roles import permissions_for_scope
from noust.web.permissions.team_roles import TENANT_PERMISSIONS
from noust.web.server import get_token_manager
from tests.support.teams_support import World, build_world

SHOP = "shop.acme.example"

#: What each call names that is not an application's: a port of the machine, a name of somebody
#: else's, a directory of the server.
CALLS = (
    ("/api/sites", {"domain": "door.acme.example", "template": "proxy", "port": 2375}),
    (f"/api/certs/{SHOP}", {"domains": ["blog.globex.example"]}),
    (f"/api/certs/{SHOP}", {"webroot": "/etc"}),
)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    """A server with two teams, of which its central knows nothing."""
    return build_world(tmp_path, monkeypatch)


def _from_a_central(world: World, permissions: frozenset[str], path: str, body: Any) -> Any:
    """
    Call the server as a 4.3 central does, for somebody who confirmed who they are there.

    Args:
        world: The server.
        permissions: What the central says the person may do.
        path: The route.
        body: Its body.

    Returns:
        The answer.
    """
    token = get_token_manager().create_fleet_token("fleet-hub")["token"]
    return TestClient(world.client.app, client=("127.0.0.1", 50002)).post(
        path,
        json=body,
        headers={
            "Authorization": f"Bearer {token}",
            "X-Noust-Actor": "alice",
            "X-Noust-Actor-Scope": "admin",
            "X-Noust-Actor-Permissions": ",".join(sorted(permissions)),
            "X-Noust-Elevated": "1",
        },
    )


@pytest.mark.parametrize(("path", "body"), CALLS)
def test_what_is_not_the_applications_is_refused(
    world: World, path: str, body: dict[str, Any]
) -> None:
    answer = _from_a_central(world, TENANT_PERMISSIONS, path, body)

    assert answer.status_code == 403, answer.text
    assert answer.json()["coded"]["code"] in (
        "scope.port_not_here",
        "scope.name_not_of_app",
        "scope.server_role",
    )


@pytest.mark.parametrize(("path", "body"), CALLS)
def test_whoever_manages_servers_there_is_not_held_by_it(
    world: World, path: str, body: dict[str, Any]
) -> None:
    runs_servers = permissions_for_scope("admin")
    assert Permission.SERVER_MANAGE in runs_servers

    answer = _from_a_central(world, runs_servers, path, body)

    # The site gets as far as the web server, whose directory a test cannot write.
    assert answer.status_code == 202 or answer.json()["error"] == "nginxerror", answer.text
