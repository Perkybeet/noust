# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A stream is held to what it is about, as a route is.

The server's own streams (a container's log, a unit's journal, the feed of Noust's units) are for who
holds them on the server; an application's are for its team. The same people get the same answers here
and through a central, whichever release the server runs.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from noust.web.auth import FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER
from noust.web.jobs import Job, JobType, get_job_manager
from noust.web.permissions.scopes import INSTANCE, RESOURCE, SCOPED
from noust.web.permissions.websockets import STREAM_SCOPING, WEBSOCKETS, stream_template
from noust.web.websockets import docker as docker_stream
from noust.web.websockets.router import _accept
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import (  # noqa: F401
    StoreManager,
    fleet,
    served,
)
from tests.support.teams_support import World, build_world, make_app, make_operator, make_person

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811

SHOP = "shop.acme.example"
BLOG = "blog.globex.example"
DOCKER = "docker/logs/adminer"
JOURNAL = "logs/noust-web"
INSTANCE_HEADER = FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    """Dora administers one team, only reads the others, and belongs to every one there is."""
    world = build_world(tmp_path, monkeypatch)
    world.people["dora"] = make_person(
        world.teams, "dora", "viewer", team="acme", team_role="admin"
    )
    for team in ("globex", "default"):
        world.teams.add_member(team, "dora", "viewer")
    return world


@pytest.fixture
def bridge(world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    return build_bridge(world, monkeypatch)


@pytest.fixture(autouse=True)
def machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """A server with a container of nobody's, and the units Noust runs as."""
    owner = SimpleNamespace(to_dict=lambda: {"kind": "nobody"})
    monkeypatch.setattr(
        docker_stream,
        "_resolve",
        lambda _gate, ref: SimpleNamespace(id="abc", name=ref, owner=owner),
    )
    monkeypatch.setattr(docker_stream.DockerGate, "follow_container_logs", lambda *_a, **_k: None)

    def units(target: str) -> tuple[list[Any], str | None]:
        if target == "noust-web":
            return [SimpleNamespace(unit="noust-web")], None
        return [], f"reached {target}"

    monkeypatch.setattr(sys.modules[_accept.__module__], "_resolve_log_units", units)


def first(client: TestClient, path: str, headers: dict[str, str]) -> dict[str, Any]:
    with client.websocket_connect(path, headers=headers) as socket:
        return dict(socket.receive_json())


class TestTheTable:
    def test_every_stream_says_what_it_is_about(self) -> None:
        assert set(STREAM_SCOPING) == set(WEBSOCKETS)
        assert set(STREAM_SCOPING.values()) <= {INSTANCE, RESOURCE, SCOPED}

    @pytest.mark.parametrize(
        ("path", "template"),
        [
            ("/ws/jobs", "/ws/jobs"),
            ("/ws/jobs/a1", "/ws/jobs/{job_id}"),
            ("/ws/docker/logs/x", "/ws/docker/logs/{ref}"),
            ("/ws/docker/logs/x/y", None),
            ("/ws/events\n", None),
        ],
    )
    def test_a_path_is_one_stream_whole(self, path: str, template: str | None) -> None:
        assert stream_template(path) == template


class TestHere:
    @pytest.mark.parametrize("stream", [DOCKER, JOURNAL, "events", "logs/nightly"])
    def test_the_servers_streams_are_not_a_teams(self, world: World, stream: str) -> None:
        said = first(world.client, f"/ws/{stream}", world.as_("alice"))
        assert said["type"] == "error"

    def test_the_consoles_journal_is_for_who_runs_the_server(self, world: World) -> None:
        said = first(world.client, f"/ws/{JOURNAL}", world.as_("dora"))
        assert said["type"] == "error" and "admin credential" in said["message"]

    def test_whoever_reads_the_server_follows_its_units(self, world: World) -> None:
        assert first(world.client, "/ws/logs/nightly", world.as_("dora"))["message"] == (
            "reached nightly"
        )
        assert first(world.client, f"/ws/{DOCKER}", world.as_("dora"))["type"] == "connected"

    def test_an_administrator_and_the_master_token_follow_them_all(self, world: World) -> None:
        for headers in (world.as_("admin"), world.master):
            assert first(world.client, f"/ws/{DOCKER}", headers)["type"] == "connected"
            said = first(world.client, f"/ws/{JOURNAL}", headers)
            assert "admin credential" not in str(said.get("message"))
            assert first(world.client, "/ws/logs/nightly", headers)["message"] == "reached nightly"

    def test_a_job_is_cancelled_by_who_may_where_its_application_lives(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manager = get_job_manager()
        cancelled: list[str] = []
        monkeypatch.setattr(manager, "cancel_job", lambda job: cancelled.append(job) or True)
        for job_id, domain in (("mine", SHOP), ("theirs", BLOG), ("server", None)):
            manager._jobs[job_id] = Job(
                id=job_id,
                type=JobType.DEPLOY,
                name="Deploy",
                description="",
                metadata={"domain": domain} if domain else {},
            )

        def cancel(who: str, job_id: str) -> str:
            with world.client.websocket_connect(
                f"/ws/jobs/{job_id}", headers=world.as_(who)
            ) as socket:
                assert socket.receive_json()["type"] == "connected"
                socket.send_json({"type": "cancel"})
                return str(socket.receive_json()["type"])

        assert cancel("dora", "theirs") == "error"
        assert cancel("dora", "server") == "error"
        assert cancelled == []
        assert cancel("dora", "mine") == "cancelled"
        assert cancel("admin", "server") == "cancelled"
        assert cancelled == ["mine", "server"]


class TestThroughACentral:
    @pytest.mark.parametrize("stream", [DOCKER, "events"])
    @pytest.mark.parametrize("version", ["4.4.0", "4.3.0", None])
    def test_the_servers_streams_stay_with_who_runs_servers(
        self, bridge: Bridge, stream: str, version: str | None
    ) -> None:
        bridge.runs(version)
        sent, reason = bridge.follow("alice", stream)
        assert sent is None
        assert "whole server" in reason
        assert bridge.follow("admin", stream)[0] is not None
        assert bridge.follow(bridge.world.master, stream)[0] is not None

    @pytest.mark.parametrize(
        "name", ["noust-web", "noust-monitor", "noust.web", "nightly", "noust-web.service"]
    )
    def test_a_name_that_is_no_application_of_the_servers_is_a_units(
        self, bridge: Bridge, name: str
    ) -> None:
        sent, reason = bridge.follow("alice", f"logs/{name}")
        assert sent is None
        assert reason == f"Application not found: {name}"

    @pytest.mark.parametrize("name", ["noust.web", "noust.monitor", "noust.cron.nightly"])
    def test_an_application_does_not_take_a_units_name(
        self, world: World, bridge: Bridge, tmp_path: Path, name: str
    ) -> None:
        make_app(world.store, name, world.targets["acme"], tmp_path)
        assert world.client.get(f"/api/apps/{name}", headers=world.as_("alice")).is_success
        for version in ("4.4.0", "4.3.0"):
            bridge.runs(version)
            assert bridge.follow("alice", f"logs/{name}")[0] is None
        said = first(world.client, f"/ws/logs/{name}", world.as_("alice"))
        assert said["message"] == f"Application not found: {name}"
        assert first(world.client, f"/ws/logs/{name}", world.as_("admin"))["message"] == (
            f"reached {name}"
        )

    def test_her_applications_journal_is_followed(self, bridge: Bridge) -> None:
        for version in ("4.4.0", "4.3.0"):
            bridge.runs(version)
            assert bridge.follow("alice", f"logs/{SHOP}")[0] is not None
            assert bridge.follow("alice", "jobs")[0] is not None

    def test_the_servers_streams_are_asked_with_the_role_on_the_central(
        self, bridge: Bridge
    ) -> None:
        # Dora reads every server, and administers the team this one was given to.
        sent, _ = bridge.follow("dora", JOURNAL)
        assert sent is not None and sent["X-Noust-Actor-Scope"] == "read"
        server, headers = bridge.as_server(sent)
        assert "admin credential" in first(server, f"/ws/{JOURNAL}", headers)["message"]
        sent, _ = bridge.follow("dora", f"logs/{SHOP}")
        assert sent is not None and sent["X-Noust-Actor-Scope"] == "admin"

    def test_the_server_answers_a_persons_team_by_itself(self, bridge: Bridge) -> None:
        # What the central would not send is refused at the server as well.
        sent, _ = bridge.follow("alice", f"logs/{SHOP}")
        assert sent is not None
        server, headers = bridge.as_server(sent)
        # A container is told as not there, as the server's own console tells a person of a team.
        assert "No container" in first(server, f"/ws/{DOCKER}", headers)["message"]
        assert "whole server" in first(server, "/ws/events", headers)["message"]
        assert "not found" in first(server, f"/ws/{JOURNAL}", headers)["message"]
        assert first(server, f"/ws/logs/{SHOP}", headers)["message"] == f"reached {SHOP}"

    def test_a_job_of_the_servers_is_not_cancelled_by_its_team(
        self, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        manager = get_job_manager()
        cancelled: list[str] = []
        monkeypatch.setattr(manager, "cancel_job", lambda job: cancelled.append(job) or True)
        for job_id, domain in (("app", SHOP), ("new", "new.example.com"), ("server", None)):
            metadata = {"domain": domain} if domain else {}
            manager._jobs[job_id] = Job(
                id=job_id, type=JobType.DEPLOY, name="Job", description="", metadata=metadata
            )
        for who, job_id in (("alice", "app"), ("alice", "new"), ("admin", "server")):
            sent, _ = bridge.follow(who, f"jobs/{job_id}")
            assert sent is not None
            server, headers = bridge.as_server(sent)
            with server.websocket_connect(f"/ws/jobs/{job_id}", headers=headers) as socket:
                assert socket.receive_json()["type"] == "connected"
                socket.send_json({"type": "cancel"})
                socket.receive_json()
        # The server's own is not there for a person of a team, as on the server's own console.
        sent, _ = bridge.follow("alice", "jobs/server")
        assert sent is not None
        server, headers = bridge.as_server(sent)
        assert first(server, "/ws/jobs/server", headers)["message"] == "Job server not found"
        assert cancelled == ["app", "new", "server"]

    def test_what_a_central_that_does_not_say_it_still_opens(self, bridge: Bridge) -> None:
        # Olivia operates every server: the central of before says it of no one but who manages them.
        world = bridge.world
        make_operator(world, "olivia")
        streams = {
            "/ws/events": "events",
            "/ws/logs/nightly": "logs/nightly",
            f"/ws/{DOCKER}": DOCKER,
        }
        for path, stream in streams.items():
            with bridge.central_without(INSTANCE_HEADER):
                sent = {
                    who: {k.lower(): v for k, v in (bridge.follow(who, stream)[0] or {}).items()}
                    for who in ("admin", "olivia")
                }
                server, headers = bridge.as_server(sent["admin"])
                refused = ("whole server", "not found", "permission")
                assert not any(
                    w in str(first(server, path, headers).get("message")) for w in refused
                )
                server, headers = bridge.as_server(sent["olivia"])
                assert first(server, path, headers)["type"] == "error"
            said, _ = bridge.follow("olivia", stream)
            assert said is not None
            server, headers = bridge.as_server(said)
            assert not any(w in str(first(server, path, headers).get("message")) for w in refused)

    def test_a_central_that_does_not_say_it(self, bridge: Bridge) -> None:
        with bridge.central_without(INSTANCE_HEADER):
            team, _ = bridge.follow("alice", f"logs/{SHOP}")
            boss, _ = bridge.follow("admin", DOCKER)
            assert team is not None and boss is not None
            server, headers = bridge.as_server({k.lower(): v for k, v in team.items()})
            assert first(server, f"/ws/{DOCKER}", headers)["type"] == "error"
            server, headers = bridge.as_server({k.lower(): v for k, v in boss.items()})
            assert first(server, f"/ws/{DOCKER}", headers)["type"] == "connected"
