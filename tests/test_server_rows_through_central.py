# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What belongs to no team on a server is the server's, however the person reading it arrives.

A database nobody recorded, a job that names no application (an update of the server) and a site Noust
never wrote are no team's: on the server itself a person of a team does not see them. Through
a central, the server is told what that person holds on it (``X-Noust-Actor-Instance-Permissions``) and
answers what it answers the person on its own console. A server from before
:data:`~noust.web.api.scope.INSTANCE_PERMISSIONS_SINCE` cannot tell, so the central holds back what may
reach those rows.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core.exceptions import ValidationError
from noust.core.store import JobRecord
from noust.web.api.databases import query
from noust.web.api.scope import INSTANCE_PERMISSIONS_SINCE
from noust.web.permissions.scopes import SCOPED, SERVER_ROWS, rule_for
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.server_parts_support import reached
from tests.support.teams_support import World, build_world

# ruff: noqa: F811

SHOP = "shop.acme.example"
SERVER_JOB = "5e" * 16
TEAM_JOB = "a1" * 16


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: Path, runner: Any) -> World:
    world = build_world(tmp_path, monkeypatch)
    world.store.create_job(
        JobRecord(id=SERVER_JOB, type="system_update", name="Update the system", status="completed")
    )
    world.store.create_job(
        JobRecord(id=TEAM_JOB, type="deploy", name="Deploy", status="completed", domain=SHOP)
    )
    return world


@pytest.fixture
def bridge(world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    return build_bridge(world, monkeypatch)


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The databases a statement got as far as the engine of."""
    noted: list[str] = []

    class Console:
        def run(self, *args: Any, **kw: Any) -> Any:
            noted.append(str(args[1] if len(args) > 1 else kw.get("database")))
            raise ValidationError("reached the engine")

        explain = run

    monkeypatch.setattr(query, "console", lambda _session: Console())
    return noted


def statement(database: str) -> dict[str, str]:
    return {"engine": "postgresql", "database": database, "query": "SELECT 1"}


class TestAPersonOfATeam:
    def test_reads_the_databases_of_the_team_and_not_the_servers(
        self, world: World, bridge: Bridge, ran: list[str]
    ) -> None:
        here = world.client.post(
            "/api/databases/query", json=statement("unrecorded"), headers=world.as_("alice")
        )
        reached_node, through = bridge(
            "alice", "POST", "/api/databases/query", json=statement("unrecorded")
        )

        assert reached_node
        assert through.status_code == here.status_code == 404, through.text
        assert through.json()["detail"] == here.json()["detail"]
        _, own = bridge("alice", "POST", "/api/databases/query", json=statement("shop_db"))
        assert own.status_code == 400 and ran == ["shop_db"], own.text

    def test_lists_the_jobs_of_the_team_and_not_the_servers(
        self, world: World, bridge: Bridge
    ) -> None:
        _, listed = bridge("alice", "GET", "/api/jobs")
        _, one = bridge("alice", "GET", f"/api/jobs/{SERVER_JOB}")
        _, own = bridge("alice", "GET", f"/api/jobs/{TEAM_JOB}")

        assert listed.status_code == 200, listed.text
        assert SERVER_JOB not in listed.text and TEAM_JOB in listed.text
        assert one.status_code == 404, one.text
        assert own.status_code == 200, own.text

    def test_reads_what_names_an_application_of_the_server_recorded_or_not(
        self, world: World, bridge: Bridge
    ) -> None:
        # The server is the team's: the first deployment of an application, or the history of one
        # removed, names it, and is not the server's own.
        gone = world.store.record_deployment_start("gone.acme.example", "panel", git_commit="abc")
        _, answer = bridge("alice", "GET", f"/api/deployments/{gone}")

        assert answer.status_code == 200, answer.text

    def test_does_not_reach_a_site_nobody_recorded(self, bridge: Bridge) -> None:
        _, answer = bridge("alice", "GET", "/api/sites/legacy.example.org/config")

        assert answer.status_code == 404, answer.text
        assert answer.json()["detail"] == "Not found: legacy.example.org"


class TestEveryOtherWayToTheSameRows:
    """The same rows asked another way: a filter, a search, the live stream of every job."""

    def test_a_filter_by_status_or_by_nothing_does_not_widen_the_list(self, bridge: Bridge) -> None:
        for path in ("/api/jobs?status=completed", "/api/jobs?limit=100", "/api/jobs/queue"):
            reached_node, answer = bridge("alice", "GET", path)

            assert reached_node and answer.status_code == 200, (path, answer.text)
            assert SERVER_JOB not in answer.text, path

    def test_a_search_does_not_find_them(self, bridge: Bridge) -> None:
        reached_node, answer = bridge("alice", "GET", f"/api/views/search?q={SERVER_JOB[:8]}")

        assert reached_node and answer.status_code == 200, answer.text
        assert SERVER_JOB not in answer.text

    def test_the_stream_of_every_job_leaves_them_out(self, bridge: Bridge) -> None:
        from noust.web.jobs import Job, JobType, get_job_manager

        manager = get_job_manager()
        manager._jobs["server"] = Job(
            id="server", type=JobType.DEPLOY, name="Job", description="", metadata={}
        )
        sent, _ = bridge.follow("alice", "jobs")
        assert sent is not None
        server, headers = bridge.as_server(sent)
        with server.websocket_connect("/ws/jobs", headers=headers) as socket:
            first = socket.receive_json()

        assert first["type"] == "connected"
        assert "server" not in {job["id"] for job in first["jobs"]}


class TestWhoseRoleOnTheServerHoldsIt:
    def test_an_administrator_of_the_central_reads_them(
        self, world: World, bridge: Bridge, ran: list[str]
    ) -> None:
        _, listed = bridge("admin", "GET", "/api/jobs")
        _, query_answer = bridge(
            "admin", "POST", "/api/databases/query", json=statement("unrecorded")
        )

        assert SERVER_JOB in listed.text
        assert ran == ["unrecorded"], query_answer.text

    def test_on_the_server_itself_nothing_changes(self, world: World) -> None:
        mine = world.client.get("/api/jobs", headers=world.as_("alice"))
        everything = world.client.get("/api/jobs", headers=world.as_("admin"))

        assert TEAM_JOB in mine.text and SERVER_JOB not in mine.text
        assert SERVER_JOB in everything.text


class TestAServerThatCannotTell:
    @pytest.mark.parametrize("version", ["4.3.0", None])
    def test_the_central_holds_back_what_may_reach_them(
        self, bridge: Bridge, version: str | None
    ) -> None:
        bridge.runs(version)
        for method, path, body in (
            ("GET", "/api/jobs", None),
            ("GET", f"/api/jobs/{SERVER_JOB}", None),
            ("POST", "/api/databases/query", statement("unrecorded")),
            ("GET", "/api/sites/legacy.example.org/config", None),
        ):
            reached_node, answer = bridge("alice", method, path, json=body)
            assert not reached_node, (method, path)
            assert answer.status_code == 403, (method, path, answer.text)
            assert answer.json()["error"] == "node_too_old", answer.text

    def test_what_is_the_teams_alone_still_goes(self, bridge: Bridge) -> None:
        bridge.runs("4.3.0")
        reached_node, answer = bridge("alice", "GET", "/api/apps")
        assert reached_node and answer.status_code == 200 and SHOP in answer.text, answer.text
        reached_node, answer = bridge("admin", "GET", "/api/jobs")
        assert reached_node and answer.status_code == 200, answer.text

    def test_a_server_that_can_tell_is_asked(self, bridge: Bridge) -> None:
        bridge.runs(INSTANCE_PERMISSIONS_SINCE)
        reached_node, _ = bridge("alice", "GET", "/api/jobs")
        assert reached_node


#: What may reach a row of no team, read from the handlers.
ROW_READERS = frozenset(
    {
        "list_jobs",
        "get_job",
        "list_deployments",
        "visible_database_keys",
        "sees_database",
        "require_database",
        "sees_domain",
        "visible_domains",
        "filter_domains",
        "restricted",
        "sees_all",
    }
)


def _reads_rows_of_no_team(place: tuple[str, str]) -> bool:
    import ast
    import importlib
    import inspect
    import textwrap

    for module_name, name in reached(place):
        function = getattr(importlib.import_module(module_name), name, None)
        if function is None:
            continue
        tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
        if any(
            isinstance(node, ast.Attribute) and node.attr in ROW_READERS for node in ast.walk(tree)
        ):
            return True
    return False


def test_every_list_that_may_show_the_servers_rows_is_named(world: World) -> None:
    from noust.web.api.openapi import api_routes

    found = set()
    for route in api_routes(world.client.app.routes):
        if "GET" not in (route.methods or ()):
            continue
        template = str(route.path_format)
        rule = rule_for("GET", template)
        if rule is None or rule.scoping != SCOPED:
            continue
        if _reads_rows_of_no_team((route.endpoint.__module__, route.endpoint.__name__)):
            found.add(("GET", template))

    assert found == SERVER_ROWS, (
        "noust.web.permissions.scopes.SERVER_ROWS names each list whose handler may show what "
        "belongs to no team: a central holds them back from a person of a team on a server that "
        "cannot tell. Missing: "
        f"{sorted(found - SERVER_ROWS)}; no longer: {sorted(SERVER_ROWS - found)}"
    )
