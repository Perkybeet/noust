# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a handler asks of the caller is answered for the resource the call is about.

A route declares one permission and some handlers ask for another one, for a part of what they do: a
statement that writes, a value in clear, the console's own journal. Whoever holds a role in a team and
another one in the next is answered by the one where the resource lives, whichever of the ways of
asking the handler uses.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from noust.core.exceptions import ValidationError
from noust.core.permission_catalog import Permission
from noust.web.api import nodes as nodes_api
from noust.web.api import services
from noust.web.api.databases import query
from noust.web.api.fleet import asker_for
from noust.web.permissions.roles import VIEWER
from noust.web.permissions.team_roles import permissions_at, settle_at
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


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    """Carol administers one team and only reads another; dora does too, and belongs to every team."""
    world = build_world(tmp_path, monkeypatch)
    for name in ("carol", "dora"):
        world.people[name] = make_person(
            world.teams, name, "viewer", team="acme", team_role="admin"
        )
        world.teams.add_member("globex", name, "viewer")
    world.teams.add_member("default", "dora", "viewer")
    return world


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The statements that got as far as the engine."""
    noted: list[str] = []

    class Console:
        def run(self, *args: Any, **kw: Any) -> Any:
            noted.append(str(kw.get("mode") or args))
            raise ValidationError("noted")

        explain = run

    monkeypatch.setattr(query, "console", lambda _session: Console())
    return noted


#: Reads that need more than the route's own permission, of one application.
CLEAR = (
    "env?unmask=true",
    "env/file?unmask=true",
    "previews/variables?unmask=true",
    "export",
    "declaration",
)


@pytest.mark.parametrize("who", ["carol", "dora"])
class TestAnAccountWithTwoRoles:
    @pytest.mark.parametrize("path", CLEAR)
    def test_what_needs_more_than_reading_needs_it_where_the_application_lives(
        self, world: World, who: str, path: str
    ) -> None:
        headers = world.as_(who)
        theirs = world.client.get(f"/api/apps/{BLOG}/{path}", headers=headers)
        mine = world.client.get(f"/api/apps/{SHOP}/{path}", headers=headers)

        assert theirs.status_code == 403, theirs.text
        assert mine.status_code == 200, mine.text

    def test_what_she_may_read_there_she_reads(self, world: World, who: str) -> None:
        for path in ("env", "previews/variables", ""):
            answer = world.client.get(
                f"/api/apps/{BLOG}/{path}".rstrip("/"), headers=world.as_(who)
            )
            assert answer.status_code == 200, answer.text

    def test_a_statement_that_writes_needs_it_where_the_database_lives(
        self, world: World, ran: list[str], who: str
    ) -> None:
        def write(database: str) -> Any:
            return world.client.post(
                "/api/databases/query",
                json={
                    "database": database,
                    "engine": "postgresql",
                    "query": "DELETE FROM t",
                    "mode": "write",
                },
                headers=world.as_(who),
            )

        theirs = write("blog_db")
        assert theirs.status_code == 403, theirs.text
        assert theirs.json()["error"] == "permission_denied"
        assert ran == []
        assert write("shop_db").status_code == 400
        assert len(ran) == 1

    def test_a_teams_variables_in_clear_need_it_in_that_team(self, world: World, who: str) -> None:
        def read(team: str) -> int:
            path = f"/api/teams/{team}/variables?unmask=true"
            return int(world.client.get(path, headers=world.as_(who)).status_code)

        assert read("globex") == 403
        assert read("acme") == 200


class TestTheServersOwnReads:
    """A person who belongs to every team reads the server, and what it keeps in clear needs its role."""

    @pytest.fixture(autouse=True)
    def units(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(services, "_resolve_unit", lambda name: (name, Path("/nonexistent")))

    @pytest.mark.parametrize(
        "path",
        [
            "/api/variables/server?unmask=true",
            "/api/services/noust-web/logs",
            "/api/services/nightly/config",
        ],
    )
    def test_what_the_server_keeps_in_clear_is_for_who_runs_it(
        self, world: World, path: str
    ) -> None:
        assert world.client.get(path, headers=world.as_("dora")).status_code == 403
        assert world.client.get(path, headers=world.as_("admin")).status_code in (200, 404)

    def test_the_rest_of_it_she_reads(self, world: World) -> None:
        answer = world.client.get("/api/variables/server", headers=world.as_("dora"))
        assert answer.status_code == 200, answer.text


class TestThroughACentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    @pytest.mark.parametrize("who", ["carol", "dora"])
    def test_the_server_is_told_what_is_held_in_its_team(
        self, bridge: Bridge, ran: list[str], who: str
    ) -> None:
        arrived, answer = bridge(who, "GET", f"/api/apps/{BLOG}/env?unmask=true", node="globex-1")
        assert arrived and answer.status_code == 403, answer.text
        sent = bridge.seen[-1][2]
        assert sent["x-noust-actor-scope"] == "read"
        assert set(sent["x-noust-actor-permissions"].split(",")) <= set(VIEWER)

        _, mine = bridge(who, "GET", f"/api/apps/{SHOP}/env?unmask=true")
        assert mine.status_code == 200, mine.text
        assert bridge.seen[-1][2]["x-noust-actor-scope"] == "admin"

    def test_the_servers_own_reads_are_asked_with_the_role_on_the_central(
        self, world: World, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Dora administers the team the server was given to; what is the server's is not the team's.
        monkeypatch.setattr(services, "_resolve_unit", lambda name: (name, Path("/nonexistent")))
        for path in ("/api/variables/server?unmask=true", "/api/services/noust-web/logs"):
            arrived, answer = bridge("dora", "GET", path)
            assert arrived and answer.status_code == 403, answer.text
            assert bridge.seen[-1][2]["x-noust-actor-scope"] == "read"
            assert bridge("admin", "GET", path)[1].status_code == 200

    def test_what_is_asked_of_one_server_goes_with_its_teams_permissions(
        self, world: World, bridge: Bridge, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        from noust.managers.database.uploads import UploadStore
        from noust.web.api import backup_returns
        from noust.web.server import get_token_manager

        arriving = UploadStore(tmp_path / "returns", profile=backup_returns.RETURNS)
        monkeypatch.setattr(backup_returns, "_returns", lambda: arriving)

        payload = get_token_manager().verify_api_token(world.people["dora"].token, "127.0.0.1")
        assert payload is not None
        there, anywhere = asker_for(payload, "acme-1"), asker_for(payload)
        assert Permission.BACKUPS_MANAGE in (there.permissions or [])
        assert (there.scope, anywhere.scope) == ("admin", "read")
        assert set(anywhere.permissions or []) == VIEWER
        # What a copy is given back with is admitted by the server, and by no one who only reads.
        server = TestClient(bridge.world.client.app, client=("127.0.0.1", 50004))
        client = nodes_api.node_client(world.store.get_node("acme-1"))
        body = {"size": 10, "sha256": "a" * 64, "file_name": "x.tar.gz"}
        answers = []
        for asker in (there, anywhere):
            told = asker.headers()
            told.pop("heartbeat")
            headers = {**client.auth_headers(**told), "Authorization": f"Bearer {bridge.token}"}
            path = "/api/backup-collection/returns"
            answers.append(server.post(path, json=body, headers=headers).status_code)
        assert answers == [201, 403]

    def test_a_central_that_does_not_say_it_reads_no_more(
        self, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(services, "_resolve_unit", lambda name: (name, Path("/nonexistent")))
        headers = {
            "X-Noust-Actor": "dora",
            "X-Noust-Actor-Permissions": ",".join(sorted(VIEWER | {Permission.APPS_MANAGE})),
            "Authorization": f"Bearer {bridge.token}",
        }
        server = TestClient(bridge.world.client.app, client=("127.0.0.1", 50002))
        assert server.get("/api/services/noust-web/logs", headers=headers).status_code == 403


class TestWhoHoldsItEverywhere:
    @pytest.mark.parametrize("who", ["admin", "master"])
    def test_nothing_changes(self, world: World, ran: list[str], who: str) -> None:
        headers = world.master if who == "master" else world.as_(who)
        for path in CLEAR:
            answer = world.client.get(f"/api/apps/{BLOG}/{path}", headers=headers)
            assert answer.status_code == 200, answer.text
        assert world.client.get("/api/auth/session", headers=headers).json()["scope"] == "admin"

    def test_a_second_place_is_still_asked_about_by_itself(self, world: World) -> None:
        # Moving an application asks for the permission where it goes as well: what the caller holds
        # there is not lost for having been asked about the application first.
        world.teams.add_member("globex", "carol", "admin")
        moved = world.client.post(
            f"/api/apps/{SHOP}/move", json={"team": "globex"}, headers=world.as_("carol")
        )
        assert moved.status_code == 200, moved.text

    def test_the_session_still_says_everything_the_person_holds(self, world: World) -> None:
        # What the console shows a person is what they hold anywhere.
        said = world.client.get("/api/auth/session", headers=world.as_("carol")).json()
        assert said["scope"] == "admin"
        assert Permission.APPS_MANAGE in said["permissions"]


def test_settling_twice_keeps_what_is_held_anywhere() -> None:
    payload: dict[str, Any] = {
        "team_roles": {1: "admin", 2: "viewer"},
        "instance_permissions": VIEWER,
        "permissions": VIEWER | {Permission.APPS_MANAGE},
    }
    settle_at(payload, permissions_at(payload, 2))
    assert Permission.APPS_MANAGE not in payload["permissions"] and payload["scope"] == "read"
    settle_at(payload, permissions_at(payload, 1))
    assert Permission.APPS_MANAGE in payload["permissions"] and payload["scope"] == "admin"
