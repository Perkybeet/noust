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
from noust.core.exceptions import NoustError, ValidationError
from noust.core.first_deploys import FirstDeploys
from noust.core.store import JobRecord
from noust.core.teams import ownership_target
from noust.core.teams.ownership import bound_target
from noust.web.api import app_promote, private_access
from noust.web.api.databases import databases
from noust.web.auth import FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER
from noust.web.jobs import CancelOutcome, Job, JobType, get_job_manager
from noust.web.server import get_token_manager
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import (  # noqa: F401
    StoreManager,
    fleet,
    served,
)
from tests.support.teams_support import World, build_world, make_operator, make_person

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


def everyone_who_runs_the_server(world: World, role: str) -> list[dict[str, str]]:
    """
    Args:
        world: The world.
        role: A role on the server besides the administrator's.

    Returns:
        The headers of an administrator, of that role, of the master token, of the owner and of a
        token issued to nobody, which the first administrator takes as its own.
    """
    people = [make_operator(world, name, name).headers for name in (role, "owner")]
    issued = get_token_manager().create_api_token("old", "admin", None)
    adopted = {"Authorization": f"Bearer {issued['token']}"}
    return [world.as_("admin"), world.master, *people, adopted]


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


class TestADatabaseForAnApplication:
    @pytest.fixture(autouse=True)
    def made(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str | None, tuple[int, int]]]:
        """Each database asked of the manager: the application it is for, and where it is born."""
        made: list[tuple[str | None, tuple[int, int]]] = []

        class Service:
            def create(self, engine: str, name: str, *, domain: str | None, **_kw: Any) -> str:
                bound = bound_target()
                assert bound is not None
                made.append((domain, bound))
                return name

            def record_detected_link(self, _engine: str, _name: str, domain: str) -> Any:
                made.append((domain, (0, 0)))
                raise NoustError("reached the manager")

        monkeypatch.setattr(databases, "service", lambda _session: Service())
        monkeypatch.setattr(databases, "new_database_engine", lambda _svc, engine: engine)
        monkeypatch.setattr(
            databases,
            "database_response",
            lambda name: {"name": name, "engine": "postgresql", "size": None, "owner": None},
        )
        return made

    def ask(self, world: World, headers: dict[str, str], **body: Any) -> int:
        document = {"name": "fresh_db", "engine": "postgresql", **body}
        return world.client.post(
            "/api/databases/databases", json=document, headers=headers
        ).status_code

    @BOTH
    def test_it_takes_writing_databases_where_the_application_lives(
        self, world: World, who: str, made: list[Any]
    ) -> None:
        headers = world.as_(who)
        assert self.ask(world, headers, app=BLOG, team="acme") == 403
        assert self.ask(world, headers, app=BLOG) == 403
        assert made == []

    @BOTH
    def test_it_is_born_where_the_application_lives(
        self, world: World, who: str, made: list[Any]
    ) -> None:
        home = world.targets["acme"]
        assert self.ask(world, world.as_(who), app=SHOP) == 200
        assert made == [(SHOP, (home.project_id, home.environment_id))]

    def test_who_runs_the_server_makes_one_for_any(self, world: World, made: list[Any]) -> None:
        home = world.targets["globex"]
        for headers in (world.as_("admin"), world.master):
            assert self.ask(world, headers, app=BLOG, team="acme") == 200
            assert made.pop() == (BLOG, (home.project_id, home.environment_id))
            assert self.ask(world, headers) == 200
            assert made.pop()[0] is None

    @BOTH
    def test_one_without_an_application_lives_where_it_is_said(
        self, world: World, who: str, made: list[Any]
    ) -> None:
        assert self.ask(world, world.as_(who), team="globex") == 403
        assert made == []
        assert self.ask(world, world.as_(who), team="acme") == 200

    def test_a_server_holds_a_central_to_what_it_says(
        self, world: World, bridge: Bridge, made: list[Any]
    ) -> None:
        body = {"name": "fresh_db", "engine": "postgresql", "app": SHOP}
        path = "/api/databases/databases"
        assert bridge("alice", "POST", path, json=body)[1].status_code == 200
        world.teams.add_member("acme", "dora", "viewer")
        assert bridge("dora", "POST", path, json=body)[1].status_code == 403
        assert bridge("admin", "POST", path, json=body)[1].status_code == 200

    @BOTH
    def test_a_use_found_in_an_application_is_recorded_by_who_may_on_both_sides(
        self, world: World, who: str, made: list[Any]
    ) -> None:
        path = "/api/databases/databases/postgresql/shop_db/links/detected"

        def record(person: str, app: str) -> int:
            headers = world.as_(person)
            return world.client.post(path, json={"app": app}, headers=headers).status_code

        assert record(who, BLOG) == 403
        assert record("alice", BLOG) == record("alice", "ghost.example.com") == 404
        assert made == []
        record(who, SHOP)
        record("admin", BLOG)
        assert [domain for domain, _ in made] == [SHOP, BLOG]


class TestAFailedFirstDeployment:
    @pytest.fixture
    def failed(self, world: World) -> dict[str, str]:
        """A first deployment that failed in each team, by its team."""
        attempts = FirstDeploys(world.store)
        found = {}
        for number, team in enumerate(("acme", "globex")):
            job_id, domain = f"abc{number}", f"new.{team}.example"
            world.store.create_job(
                JobRecord(id=job_id, type="deploy", name="Deploy", domain=domain, status="failed")
            )
            target = world.targets[team]
            with ownership_target(target.project_id, target.environment_id):
                attempts.record(job_id, domain, origin="source")
            found[team] = job_id
        return found

    def dismiss(self, world: World, headers: dict[str, str], job_id: str) -> int:
        path = f"/api/first-deploys/{job_id}/dismiss"
        return world.client.post(path, headers=headers).status_code

    @BOTH
    def test_it_is_put_away_by_who_manages_applications_there(
        self, world: World, who: str, failed: dict[str, str]
    ) -> None:
        assert self.dismiss(world, world.as_(who), failed["globex"]) == 403
        listed = world.client.get("/api/first-deploys", headers=world.as_(who)).json()["items"]
        assert {item["job_id"] for item in listed} == set(failed.values())
        assert self.dismiss(world, world.as_(who), failed["acme"]) == 204

    def test_another_teams_stays_absent(self, world: World, failed: dict[str, str]) -> None:
        assert self.dismiss(world, world.as_("alice"), failed["globex"]) == 404
        assert self.dismiss(world, world.as_("alice"), "fff") == 404

    def test_who_runs_the_server_puts_any_away(self, world: World, failed: dict[str, str]) -> None:
        assert self.dismiss(world, world.as_("admin"), failed["globex"]) == 204
        with world.store._transaction() as cursor:
            cursor.execute("UPDATE first_deploys SET project_id = NULL, environment_id = NULL")
        # What is left of a project that is gone is still the server's to put away.
        assert self.dismiss(world, world.master, failed["acme"]) == 204
        assert self.dismiss(world, world.master, failed["acme"]) == 404


class TestWhatACallTakesFromTheServerThroughACentral:
    def test_the_scheduled_tasks_of_a_clone_are_the_servers(
        self, world: World, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        told: list[bool] = []

        def plan(*_: Any, server_parts: bool, **__: Any) -> Any:
            told.append(server_parts)
            raise ValidationError("noted")

        monkeypatch.setattr(app_promote, "plan_clone", plan)
        path, body = f"/api/apps/{SHOP}/clone", {"domain": "copy.acme.example"}

        world.client.post(path, json=body, headers=world.as_("alice"))
        bridge("alice", "POST", path, json=body)
        assert told == [False, False]
        bridge("admin", "POST", path, json=body)
        assert told == [False, False, True]
        bridge.runs("4.3.0")
        arrived, answer = bridge("alice", "POST", path, json=body)
        assert not arrived and answer.json()["error"] == "node_too_old"
        assert bridge("admin", "POST", path, json=body)[0]

    def test_the_certificate_of_its_private_name_is_the_servers(
        self, world: World, bridge: Bridge, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        asked: list[str] = []

        def certificate(domain: str) -> Any:
            asked.append(domain)
            raise ValidationError("noted")

        monkeypatch.setattr(private_access.private_access, "tailnet_certificate", certificate)
        path = f"/api/apps/{SHOP}/private/certificate"

        assert bridge("alice", "POST", path)[1].status_code == 403
        assert asked == []
        bridge("admin", "POST", path)
        assert asked == [SHOP]

    def test_what_a_server_names_to_a_team_is_what_the_team_lists_there(
        self, bridge: Bridge
    ) -> None:
        # A server given to a team is that team's whole: the names a refusal of it may say (who holds
        # a port, whose a deploy key is) are of applications the same person already lists.
        listed = bridge("alice", "GET", "/api/apps")[1].json()["apps"]
        assert {SHOP, BLOG} <= {app["domain"] for app in listed}


class TestCancellingAJob:
    @pytest.fixture(autouse=True)
    def waiting(self, world: World, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """Jobs that wait: one of each team's application, one of a new one, and the server's."""
        manager = get_job_manager()
        for job_id, domain in (("a1", SHOP), ("a2", BLOG), ("a3", "new.example.com"), ("a4", None)):
            metadata = {"domain": domain} if domain else {}
            manager._jobs[job_id] = Job(
                id=job_id, type=JobType.DEPLOY, name="Job", description="", metadata=metadata
            )
            world.store.create_job(
                JobRecord(id=job_id, type="deploy", name="Job", domain=domain, status="pending")
            )
        cancelled: list[str] = []

        def cancel(job_id: str, **_: Any) -> CancelOutcome:
            cancelled.append(job_id)
            return CancelOutcome(job_id, "cancelled")

        monkeypatch.setattr(manager, "cancel", cancel)
        return cancelled

    def test_one_of_the_servers_is_cancelled_by_who_acts_on_it(
        self, world: World, bridge: Bridge, waiting: list[str]
    ) -> None:
        path = "/api/jobs/a4/cancel"
        assert world.client.post(path, headers=world.as_("alice")).status_code == 404
        assert world.client.post(path, headers=world.as_("dora")).status_code == 403
        # A person of a team is answered as on the server's own console: there is no such job.
        assert bridge("alice", "POST", path)[1].status_code == 404
        assert bridge("dora", "POST", path)[1].status_code == 403
        assert waiting == []
        assert bridge("admin", "POST", path)[1].status_code == 200
        for headers in everyone_who_runs_the_server(world, "operator"):
            assert world.client.post(path, headers=headers).status_code == 200
        assert waiting == ["a4"] * 6

    def test_one_account_alone_cancels_any(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, waiting: list[str]
    ) -> None:
        world = build_world(tmp_path / "alone", monkeypatch, teams=(), people=False)
        headers = make_person(world.teams, "olga", "owner").headers
        for job_id in ("a3", "a4"):
            world.store.create_job(
                JobRecord(id=job_id, type="deploy", name="Job", domain=None, status="pending")
            )
            path = f"/api/jobs/{job_id}/cancel"
            assert world.client.post(path, headers=headers).status_code == 200
        assert waiting == ["a3", "a4"]

    def test_a_central_that_does_not_say_what_is_held_over_the_server(
        self, world: World, bridge: Bridge, waiting: list[str]
    ) -> None:
        make_operator(world, "olivia")
        path = "/api/jobs/a4/cancel"
        with bridge.central_without(FLEET_ACTOR_INSTANCE_PERMISSIONS_HEADER.lower()):
            assert bridge("admin", "POST", path)[1].status_code == 200
            # Told apart from a person of a team by nothing, she is answered as one: no such job.
            assert bridge("olivia", "POST", path)[1].status_code == 404
            assert bridge("olivia", "POST", "/api/jobs/a1/cancel")[1].status_code == 200
        assert bridge("olivia", "POST", path)[1].status_code == 200

    def test_one_of_an_application_is_its_teams(
        self, world: World, bridge: Bridge, waiting: list[str]
    ) -> None:
        assert world.client.post("/api/jobs/a1/cancel", headers=world.as_("dora")).is_success
        assert world.client.post("/api/jobs/a2/cancel", headers=world.as_("dora")).is_error
        # On a server given to its team, the first deployment of an application too.
        for job_id in ("a1", "a3"):
            assert bridge("alice", "POST", f"/api/jobs/{job_id}/cancel")[1].is_success
        assert waiting == ["a1", "a1", "a3"]
