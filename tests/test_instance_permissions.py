# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a principal may do to the server itself: by its role on the server, never by one in a team.

Seeing every team and being able to change the server are two questions
(:meth:`noust.core.teams.scope.Scope.holds_on_server`). The second one is asked here of everybody who
can ask for something of the server's: a person of a team on a server with several, the same person
where that team is the only one, one who belongs to all of them with a different role in each, the
same people through a central, and those who have always been able to and still are.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core import deploy_freeze
from noust.core.app_tags import AppTags
from noust.core.exceptions import ValidationError
from noust.core.permission_catalog import ALL_PERMISSIONS, Permission
from noust.core.resource_tags import KIND_SERVICE, ResourceTags
from noust.core.teams import Scope, bind, current_scope
from noust.fleet import policy
from noust.web.api import app_tags, site_policy
from noust.web.api.databases import extensions, links
from noust.web.api.databases.common import JobAcceptedResponse
from noust.web.api.scope import INSTANCE_PERMISSIONS_SINCE
from noust.web.auth import (
    FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER,
    FLEET_ACTOR_PERMISSIONS_HEADER,
)
from noust.web.permissions.principal import scope_of
from noust.web.permissions.roles import ADMIN, LEGACY_SCOPES, OPERATOR, VIEWER
from noust.web.server import get_token_manager
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import (  # noqa: F401
    StoreManager,
    fleet,
    served,
)
from tests.support.teams_support import World, build_world, make_app, make_person, sign_in

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811

P = Permission
SHOP = "shop.acme.example"
BLOG = "blog.globex.example"
FREEZE = {"reason": "stock count", "hours": 5}


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def one_team(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    """A server nobody organised: the default team, one application, and a person who runs the team."""
    world = build_world(tmp_path, monkeypatch, teams=())
    make_app(world.store, SHOP, world.teams.default_target(), tmp_path)
    world.people["eva"] = make_person(
        world.teams, "eva", "viewer", team="default", team_role="admin"
    )
    world.people["olivia"] = make_person(world.teams, "olivia", "operator")
    return world


@pytest.fixture
def bridge(world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    return build_bridge(world, monkeypatch)


@pytest.fixture
def reached(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """What got as far as the code that acts: the managers below the routes are noted, not run."""
    noted: list[str] = []

    class Databases:
        def resolve_engine_choice(self, engine: str, **_: Any) -> Any:
            return SimpleNamespace(action="install", engine=engine, display_name="MongoDB")

        def manager(self, engine: str) -> Any:
            return SimpleNamespace(ENGINE_NAME=engine)

    class Extensions:
        def get(self, *_: Any) -> Any:
            return SimpleNamespace(trusted=False)

        def add(self, *args: Any, **_: Any) -> Any:
            noted.append(f"extension {args[2]}")
            raise ValidationError("noted")

    def queue(_session: Any, **job: Any) -> JobAcceptedResponse:
        noted.append(f"install {job['kwargs']['install']}")
        return JobAcceptedResponse(job_id="j", status="pending", message="queued")

    def set_policy(*_: Any, **__: Any) -> Any:
        noted.append("policy")
        raise ValidationError("noted")

    monkeypatch.setattr(links, "service", lambda _session: Databases())
    monkeypatch.setattr(links, "queue", queue)
    monkeypatch.setattr(extensions, "_extensions", lambda _session: Extensions())
    monkeypatch.setattr(site_policy.access, "set_policy", set_policy)
    yield noted


#: Calls of a team's route whose body asks for something of the server's.
SERVER_CALLS = (
    ("POST", "/api/deploy-freezes", FREEZE),
    ("POST", f"/api/apps/{SHOP}/databases", {"engine": "mongodb", "name": "x", "install": True}),
    ("POST", "/api/databases/databases/postgresql/shop_db/extensions", {"name": "plpython3u"}),
    (
        "PUT",
        f"/api/apps/{SHOP}/policy",
        {"routes": [{"kind": "proxy", "path": "/x", "port": 2375}]},
    ),
    (
        "PUT",
        f"/api/apps/{SHOP}/policy",
        {"forward_auth": {"url": "http://169.254.169.254/latest"}},
    ),
)


def refused(answer: Any, error: str = "instance_scope_required") -> None:
    assert answer.status_code == 403, answer.text
    assert answer.json()["error"] == error, answer.text


def accepted(answer: Any) -> None:
    # 400 is the noted manager's: the route let the call through to the code that acts.
    assert answer.status_code in (200, 201, 202, 400), answer.text
    if answer.status_code == 400:
        assert answer.json()["detail"] == "noted"


class TestWhatAScopeSaysOfTheServer:
    def test_nothing_is_held_unless_it_is_said(self) -> None:
        assert not Scope(sees_all=True).holds_on_server(P.APPS_READ)
        assert not Scope(team_roles={1: "owner"}).holds_on_server(P.APPS_READ)

    def test_nothing_is_held_while_a_team_is_hidden(self) -> None:
        scope = Scope(team_roles={1: "admin"}, instance_permissions=ALL_PERMISSIONS)
        assert not scope.holds_on_server(P.APPS_READ)

    def test_the_instance_holds_everything(self) -> None:
        assert all(Scope.everything().holds_on_server(p) for p in ALL_PERMISSIONS)

    def test_an_account_holds_what_its_role_on_the_server_does(self) -> None:
        payload = {
            "account_id": 7,
            "team_roles": {1: "admin"},
            "sees_all_teams": True,
            "instance_permissions": VIEWER,
            "permissions": VIEWER | {P.APPS_MANAGE},
        }
        assert scope_of(payload).instance_permissions == VIEWER
        assert scope_of({**payload, "sees_all_teams": False}).instance_permissions == frozenset()

    def test_a_token_holds_no_more_than_it_was_given(self) -> None:
        scope = scope_of(
            {
                "owner_account_id": 7,
                "team_roles": {},
                "sees_all_teams": True,
                "instance_permissions": ADMIN,
                "permissions": {P.APPS_READ, P.APPS_MANAGE},
            }
        )
        assert scope.instance_permissions == {P.APPS_READ, P.APPS_MANAGE}

    @pytest.mark.parametrize("given", ["read", "deploy", "admin"])
    def test_a_token_nobody_owns_holds_what_it_was_given(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any, given: str
    ) -> None:
        # A server without accounts: its first administrator would take the token as its own.
        build_world(tmp_path, monkeypatch, teams=(), people=False)
        tokens = get_token_manager()
        issued = tokens.create_api_token(given, given, None)["token"]
        payload = tokens.verify_api_token(issued)
        assert payload is not None and payload["owner_account_id"] is None
        held = scope_of(payload)
        assert held.sees_all
        assert held.instance_permissions == payload["permissions"] <= LEGACY_SCOPES[given]
        assert held.holds_on_server(P.SERVER_READ)
        assert held.holds_on_server(P.APPS_DEPLOY) is (given != "read")
        assert held.holds_on_server(P.APPS_MANAGE) is (given == "admin")

    def test_the_master_token_holds_everything(self) -> None:
        assert scope_of({"type": "master", "scope": "admin"}).instance_permissions == (
            ALL_PERMISSIONS
        )


class TestAServerWithOneTeam:
    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    def test_running_the_only_team_is_not_running_the_server(
        self, one_team: World, reached: list[str], method: str, path: str, body: Any
    ) -> None:
        answer = one_team.client.request(method, path, json=body, headers=one_team.as_("eva"))

        refused(answer)
        # A port is refused by its number: some of them are the caller's own.
        about_a_port = "routes" in body
        assert answer.json()["coded"]["code"] == (
            "scope.port_not_here" if about_a_port else "scope.server_role"
        )
        assert reached == []

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("POST", "/api/databases/engines/mongodb/install", {}),
            ("DELETE", "/api/databases/users/postgresql/somebody", None),
            ("POST", "/api/databases/instances", {"engine": "postgresql", "name": "x"}),
            ("DELETE", "/api/cron/nightly", None),
            ("POST", "/api/deploy", {"all": True}),
        ],
    )
    def test_a_route_of_the_server_asks_the_role_on_the_server(
        self, one_team: World, method: str, path: str, body: Any
    ) -> None:
        answer = one_team.client.request(method, path, json=body, headers=one_team.as_("eva"))
        refused(answer)

    def test_she_runs_her_team_as_before(self, one_team: World) -> None:
        eva = one_team.as_("eva")
        assert one_team.client.get("/api/teams/mine", headers=eva).json()["sees_all"] is True
        assert one_team.client.get("/api/apps", headers=eva).json()["apps"]
        answer = one_team.client.put(f"/api/apps/{SHOP}/tags", json={"tags": ["web"]}, headers=eva)
        assert answer.status_code == 200, answer.text
        freeze = one_team.client.post(
            "/api/deploy-freezes", json={**FREEZE, "domain": SHOP}, headers=eva
        )
        assert freeze.status_code == 201, freeze.text

    def test_a_tag_restarts_the_servers_units_for_who_runs_the_server(
        self, one_team: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        AppTags(one_team.store).set(SHOP, ["web"])
        ResourceTags(one_team.store).set(KIND_SERVICE, "nightly.service", ["web"])
        restarted: list[str] = []
        monkeypatch.setattr(app_tags, "restart_refusal", lambda _unit: None)
        monkeypatch.setattr(app_tags, "restart_unit", restarted.append)
        monkeypatch.setattr(
            app_tags,
            "_restart_application",
            lambda app, _session, _dry: app_tags.TagRestartOut(
                kind="application", name=app.domain, outcome="restarted"
            ),
        )

        def restart(who: str) -> list[str]:
            answer = one_team.client.post("/api/tags/web/restart", headers=one_team.as_(who))
            assert answer.status_code == 200, answer.text
            return [row["name"] for row in answer.json()["results"]]

        assert restart("eva") == [SHOP]
        assert restarted == []
        assert restart("olivia") == [SHOP, "nightly.service"]
        assert restarted == ["nightly.service"]

    def test_what_belongs_to_no_team_is_the_servers(self, one_team: World) -> None:
        # A site file nobody recorded: she sees it, and changing it is not her team's business.
        eva = one_team.as_("eva")
        answer = one_team.client.delete("/api/sites/byhand.example", headers=eva)
        refused(answer, "permission_denied")

    def test_whoever_reads_the_server_reads_it_as_before(self, one_team: World) -> None:
        for path in ("/api/cron", "/api/databases/users/postgresql", "/api/backups"):
            answer = one_team.client.get(path, headers=one_team.as_("eva"))
            assert answer.status_code != 403, (path, answer.text)

    def test_an_operator_of_the_server_freezes_it_as_before(self, one_team: World) -> None:
        # ``apps.deploy`` is what the route asks, and an operator holds it on the server.
        answer = one_team.client.post(
            "/api/deploy-freezes", json=FREEZE, headers=one_team.as_("olivia")
        )
        assert answer.status_code == 201, answer.text


class TestBelongingToEveryTeam:
    @pytest.fixture
    def carol(self, world: World) -> dict[str, str]:
        person = make_person(world.teams, "carol", "viewer", team="acme", team_role="admin")
        world.teams.add_member("globex", "carol", "viewer")
        world.teams.add_member("default", "carol", "viewer")
        return person.headers

    def test_each_team_is_held_to_the_role_held_in_it(
        self, world: World, carol: dict[str, str]
    ) -> None:
        tags = {"tags": ["web"]}
        mine = world.client.put(f"/api/apps/{SHOP}/tags", json=tags, headers=carol)
        theirs = world.client.put(f"/api/apps/{BLOG}/tags", json=tags, headers=carol)

        assert mine.status_code == 200, mine.text
        refused(theirs, "permission_denied")
        assert world.client.get(f"/api/apps/{BLOG}", headers=carol).status_code == 200

    def test_a_server_of_the_fleet_is_held_to_the_role_in_its_team(
        self, world: World, carol: dict[str, str], bridge: Bridge
    ) -> None:
        tags = {"tags": ["web"]}
        path = f"/api/apps/{SHOP}/tags"
        mine, _ = bridge(carol, "PUT", path, json=tags)
        theirs, answer = bridge(carol, "PUT", path, node="globex-1", json=tags)
        nobodys, other = bridge(carol, "PUT", path, node="spare", json=tags)

        assert mine and not theirs and not nobodys
        refused(answer, "permission_denied")
        refused(other, "permission_denied")
        read, listed = bridge(carol, "GET", "/api/apps", node="spare")
        assert read and listed.status_code == 200
        said = bridge.seen[-1][2][FLEET_ACTOR_PERMISSIONS_HEADER.lower()].split(",")
        assert P.APPS_MANAGE not in said


class TestWhoeverRunsTheServer:
    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    @pytest.mark.parametrize("who", ["administrator", "session", "master", "ownerless"])
    def test_nothing_changes(
        self, world: World, reached: list[str], who: str, method: str, path: str, body: Any
    ) -> None:
        client = world.client
        if who == "session":
            signed = sign_in(world, "root-admin")
            client, headers = signed.client, signed.headers
        elif who == "ownerless":
            # A token of before accounts, on a server that has no administrator to adopt it.
            with world.store._transaction() as cursor:
                cursor.execute("DELETE FROM account_roles")
                cursor.execute("UPDATE accounts SET role = 'viewer'")
            issued = get_token_manager().create_api_token("old", "admin", None)
            headers = {"Authorization": f"Bearer {issued['token']}"}
        else:
            headers = world.master if who == "master" else world.as_("admin")

        answer = client.request(method, path, json=body, headers=headers)

        if who == "session" and answer.status_code == 403:
            assert answer.json()["error"] == "elevation_required", answer.text
            return
        accepted(answer)

    def test_the_owner_of_a_server_with_one_account_notices_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reached: list[str]
    ) -> None:
        world = build_world(tmp_path, monkeypatch, teams=(), people=False)
        make_app(world.store, SHOP, world.teams.default_target(), tmp_path)
        headers = make_person(world.teams, "yago", "owner").headers
        for method, path, body in SERVER_CALLS:
            accepted(world.client.request(method, path, json=body, headers=headers))
        assert len(reached) == 4

    def test_what_runs_as_the_instance_holds_everything(self) -> None:
        seen: list[Scope] = []

        def work() -> None:
            seen.append(current_scope())

        # A job's worker is a thread of its own, started from a request or not.
        with bind(Scope(team_roles={1: "admin"})):
            thread = threading.Thread(target=work)
            thread.start()
            thread.join()
        assert seen[0].holds_on_server(P.ROOT_EQUIVALENT)
        assert current_scope().holds_on_server(P.ROOT_EQUIVALENT)  # the command line


class TestThroughACentral:
    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    def test_a_person_of_the_servers_team_is_answered_as_on_the_server(
        self, world: World, bridge: Bridge, reached: list[str], method: str, path: str, body: Any
    ) -> None:
        direct = world.client.request(method, path, json=body, headers=world.as_("alice"))
        arrived, answer = bridge("alice", method, path, json=body)

        refused(direct)
        assert arrived
        refused(answer)
        assert reached == []

    def test_lifting_the_servers_freeze_is_the_servers(self, world: World, bridge: Bridge) -> None:
        freeze = deploy_freeze.create("audit", until_hours=5, by="root-admin")
        arrived, answer = bridge("alice", "DELETE", f"/api/deploy-freezes/{freeze.id}")
        assert arrived
        refused(answer)

    def test_her_teams_part_of_the_same_routes_is_hers(
        self, world: World, bridge: Bridge, reached: list[str]
    ) -> None:
        _, freeze = bridge("alice", "POST", "/api/deploy-freezes", json={**FREEZE, "domain": SHOP})
        assert freeze.status_code == 201, freeze.text
        _, policy_ = bridge(
            "alice", "PUT", f"/api/apps/{SHOP}/policy", json={"allow": ["203.0.113.7"]}
        )
        accepted(policy_)
        assert reached == ["policy"]

    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    @pytest.mark.parametrize("version", [INSTANCE_PERMISSIONS_SINCE, "4.3.0", None])
    def test_an_administrator_of_the_central_does_it_on_a_server_of_any_release(
        self,
        bridge: Bridge,
        reached: list[str],
        version: str | None,
        method: str,
        path: str,
        body: Any,
    ) -> None:
        bridge.runs(version)
        arrived, answer = bridge("admin", method, path, json=body)
        assert arrived
        accepted(answer)

    def test_the_master_token_of_the_central_does_too(
        self, world: World, bridge: Bridge, reached: list[str]
    ) -> None:
        bridge.runs("4.3.0")
        for method, path, body in SERVER_CALLS:
            accepted(bridge(world.master, method, path, json=body)[1])

    def test_a_ceiling_cuts_it_like_the_rest(
        self, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            policy, "permits", lambda _access, permission: permission != P.APPS_DEPLOY
        )
        _, answer = bridge("admin", "POST", "/api/deploy-freezes", json=FREEZE)
        refused(answer, "permission_denied")


class TestACentralThatDoesNotSayIt:
    """A server is updated before its central: 4.1 to 4.3 say what a person may do, and not where."""

    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    def test_a_person_of_a_team_is_not_taken_for_the_server(
        self, bridge: Bridge, reached: list[str], method: str, path: str, body: Any
    ) -> None:
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            arrived, answer = bridge("alice", method, path, json=body)
        assert arrived
        refused(answer)
        assert reached == []

    def test_whoever_manages_servers_there_still_does(
        self, bridge: Bridge, reached: list[str]
    ) -> None:
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            for method, path, body in SERVER_CALLS:
                accepted(bridge("admin", method, path, json=body)[1])

    def test_a_reader_of_the_whole_server_still_reads_it(self, bridge: Bridge) -> None:
        # The route of the server is the central's to hold, and it did: the person sees every team.
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            arrived, answer = bridge("aud", "GET", "/api/cron")
        assert arrived and answer.status_code == 200, answer.text

    def test_a_central_of_before_teams_had_servers_speaks_for_itself(
        self, bridge: Bridge, reached: list[str]
    ) -> None:
        # 3.x and 4.0 send neither list.
        with bridge.central_without(
            FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower(), FLEET_ACTOR_PERMISSIONS_HEADER.lower()
        ):
            accepted(bridge("admin", "POST", "/api/deploy-freezes", json=FREEZE)[1])


class TestAServerThatDoesNotReadIt:
    @pytest.mark.parametrize(("method", "path", "body"), SERVER_CALLS)
    @pytest.mark.parametrize("version", ["4.3.0", "4.2.1", "3.3.1"])
    def test_the_central_holds_the_call_and_says_what_to_update(
        self, bridge: Bridge, version: str, method: str, path: str, body: Any
    ) -> None:
        bridge.runs(version)
        arrived, answer = bridge("alice", method, path, json=body)

        assert not arrived
        refused(answer, "node_too_old")
        assert answer.json()["coded"]["params"]["version"] == version
        assert INSTANCE_PERMISSIONS_SINCE in answer.json()["hint"]

    def test_a_version_nobody_knows_is_an_old_one(self, bridge: Bridge) -> None:
        for version in (None, "main"):
            bridge.runs(version)
            arrived, answer = bridge("alice", "POST", "/api/deploy-freezes", json=FREEZE)
            assert not arrived
            refused(answer, "node_too_old")
        bridge.runs(None)
        _, answer = bridge("alice", "POST", "/api/deploy-freezes", json=FREEZE)
        assert "noust node test acme-1" in answer.json()["hint"]

    def test_the_spelling_of_the_address_changes_nothing(self, bridge: Bridge) -> None:
        bridge.runs("4.3.0")
        arrived, answer = bridge("alice", "POST", "/api/v1/deploy-freezes", json=FREEZE)
        assert not arrived
        refused(answer, "node_too_old")

    def test_the_rest_of_the_teams_work_goes_on(self, bridge: Bridge) -> None:
        bridge.runs("4.3.0")
        arrived, answer = bridge("alice", "PUT", f"/api/apps/{SHOP}/tags", json={"tags": ["web"]})
        assert arrived and answer.status_code == 200, answer.text

    def test_a_server_where_the_only_team_is_hers_is_no_exception(
        self,
        one_team: World,
        fleet_of_one: Bridge,
    ) -> None:
        # She sees every team there is, so nothing is hidden from her, and it is the same answer.
        fleet_of_one.runs("4.3.0")
        arrived, answer = fleet_of_one("eva", "POST", "/api/deploy-freezes", json=FREEZE)
        assert not arrived
        refused(answer, "node_too_old")
        arrived, answer = fleet_of_one("eva", "POST", "/api/databases/engines/mongodb/install")
        assert not arrived
        refused(answer)

    @pytest.fixture
    def fleet_of_one(self, one_team: World, served: Any, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        from tests.support.node_teams_api import build_fleet

        build_fleet(one_team, served, monkeypatch, {"acme-1": "default"})
        return build_bridge(one_team, monkeypatch)


def test_the_operator_role_holds_what_freezing_the_server_asks() -> None:
    # Freezing is asked with the permission of the route: an operator would lose it otherwise.
    assert P.APPS_DEPLOY in OPERATOR and P.APPS_MANAGE not in OPERATOR
