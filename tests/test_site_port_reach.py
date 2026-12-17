# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which ports of this machine a site may be pointed at: those the caller's applications answer on.

The three doors (a prefix of a site, a new site and a name of an application) ask one question, and who
runs the server points a site wherever it wants.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import noust
from noust.core.exceptions import PermissionError as NoustPermissionError
from noust.core.runner import FakeRunner
from noust.core.store import App
from noust.core.teams import Scope
from noust.core.teams.scope import bind
from noust.deployers import access, bluegreen, domains
from noust.deployers.bluegreen import Listener
from noust.managers import port_claims, port_reach, site_topology
from noust.web.api import sites
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world, make_app, make_person

# ruff: noqa: F811

SHOP, API, STACK, BLOG = (
    "shop.acme.example",
    "api.acme.example",
    "stack.acme.example",
    "blog.globex.example",
)
SHOP_PORT, API_PORT, BLOG_PORT, STACK_PORT = 3101, 3102, 3201, 8200
DOCKER = 2375
REDIS = 6379


READ_CONTAINERS = site_topology.published_containers


class Machine:
    """What answers on each port: the processes the kernel names and the containers Docker does."""

    def __init__(self) -> None:
        self.listeners: dict[int, list[Listener] | None] = {
            DOCKER: [Listener(process="dockerd", pid=1, unit="docker.service")],
            REDIS: [Listener(process="redis-server", pid=2, unit="redis-server.service")],
        }
        self.containers: list[tuple[int, Any]] = []
        self.published: dict[str, list[int]] = {}

    def container(self, port: int, project: str) -> None:
        self.containers.append(
            (
                port,
                site_topology._Container(
                    name=f"{project}-web-1", project=project, service="web", working_dir=None
                ),
            )
        )
        self.listeners.setdefault(port, []).append(
            Listener(process="docker-proxy", pid=9, unit="docker.service")
        )


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch) -> Machine:
    machine = Machine()
    monkeypatch.setattr(
        bluegreen, "listeners_on", lambda port, **_: machine.listeners.get(port, [])
    )
    monkeypatch.setattr(site_topology, "published_containers", lambda _runner: machine.containers)
    monkeypatch.setattr(
        port_claims,
        "stack_published_ports",
        lambda app, _runner=None: [
            SimpleNamespace(host_port=port, host_ip=None, protocol="tcp")
            for port in machine.published.get(app.domain, [])
        ],
    )
    return machine


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any, machine: Machine) -> World:
    world = build_world(tmp_path, monkeypatch)
    for domain, port in ((SHOP, SHOP_PORT), (BLOG, BLOG_PORT)):
        row = world.store.get_app(domain)
        row.port = port
        world.store.update_app(row)
    acme = world.targets["acme"]
    for domain, kind, port in ((API, "nextjs", API_PORT), (STACK, "docker-compose", None)):
        make_app(world.store, domain, acme, tmp_path)
        row = world.store.get_app(domain)
        row.app_type, row.port = kind, port
        world.store.update_app(row)
    world.store.set_app_compose_project(STACK, "stack")
    return world


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The doors stop where the web server would be written."""
    seen: list[Any] = []

    def policy(domain: str, changes: dict[str, Any], **_: Any) -> Any:
        seen.append(changes["routes"])
        return access.describe(domain)

    monkeypatch.setattr(access, "set_policy", policy)
    manager = SimpleNamespace(
        list_templates=lambda: ["advanced", "fastcgi", "proxy", "static"],
        site_exists=lambda _d: False,
    )
    monkeypatch.setattr(sites, "_manager_for", lambda _w: ("nginx", manager))

    def create(domain: str, **options: Any) -> Any:
        seen.append((options["template"], options["port"]))
        return SimpleNamespace(
            load_error=None, ssl_requested=False, ssl_enabled=False, certificate_error=None
        )

    monkeypatch.setattr(sites, "create_secured_site", create)
    return seen


def route(world: World, who: dict[str, str], port: int, domain: str = SHOP) -> Any:
    return world.client.put(
        f"/api/apps/{domain}/policy",
        headers=who,
        json={"routes": [{"kind": "proxy", "path": "/x", "port": port}]},
    )


def site(world: World, who: dict[str, str], port: int | None, template: str = "proxy") -> Any:
    body = {"domain": "new.example", "template": template}
    return world.client.post(
        "/api/sites", headers=who, json=body if port is None else {**body, "port": port}
    )


DOORS = pytest.mark.parametrize("door", [route, site], ids=["route", "site"])


@DOORS
@pytest.mark.parametrize("port", [DOCKER, REDIS, BLOG_PORT, 22, 443, 8080, 9999])
def test_a_port_of_something_else_is_refused(world, applied, door, port):
    answer = door(world, world.as_("alice"), port)

    assert answer.status_code == 403, answer.text
    assert answer.json()["error"] == "instance_scope_required"
    assert answer.json()["coded"]["code"] == "scope.port_not_here"
    assert applied == []


@DOORS
def test_the_ports_of_the_applications_it_manages_are_published(world, applied, door):
    for port in (SHOP_PORT, API_PORT):
        assert door(world, world.as_("alice"), port).status_code == 200
    assert len(applied) == 2


@DOORS
def test_who_runs_the_server_publishes_any(world, applied, door):
    for who in (world.as_("admin"), world.master):
        assert door(world, who, DOCKER).status_code == 200


def test_a_site_that_points_at_no_port_asks_for_none(world, applied):
    for template in ("static", "fastcgi"):
        assert site(world, world.as_("alice"), None, template).status_code == 200
    assert site(world, world.as_("alice"), None).status_code == 403
    assert site(world, world.as_("alice"), DOCKER, "advanced").status_code == 403


def test_seeing_an_application_is_not_managing_it(world, applied):
    """carol manages applications in one team and only looks at the other's."""
    world.people["carol"] = make_person(
        world.teams, "carol", "viewer", team="acme", team_role="admin"
    )
    world.teams.add_member("globex", "carol", "viewer")
    carol = world.as_("carol")
    assert world.client.get(f"/api/apps/{BLOG}", headers=carol).status_code == 200

    answer = world.client.post(
        "/api/sites",
        headers=carol,
        json={"domain": "new.example", "template": "proxy", "port": BLOG_PORT, "team": "acme"},
    )

    assert answer.status_code == 403, answer.text


def test_two_that_say_they_have_a_port_are_told_apart_by_what_answers(
    world, machine, applied, monkeypatch
):
    machine.published[STACK] = [BLOG_PORT]
    alice = world.as_("alice")
    assert route(world, alice, BLOG_PORT).status_code == 403

    machine.listeners[BLOG_PORT] = [Listener(process="node", pid=7, unit="blog.service")]
    monkeypatch.setattr(
        "noust.managers.service_manager.ServiceManager.app_units", lambda _self, app: [app.domain]
    )
    assert route(world, alice, BLOG_PORT).status_code == 403

    machine.listeners.pop(BLOG_PORT)
    machine.container(BLOG_PORT, "stack")
    assert route(world, alice, BLOG_PORT).status_code == 200


class TestWhatAStackPublishes:
    """A repository's file says it publishes a port; what answers there says whose it is."""

    def test_declaring_a_port_that_something_else_holds_gives_nothing(
        self, world, machine, applied
    ):
        machine.published[STACK] = [DOCKER]

        assert route(world, world.as_("alice"), DOCKER).status_code == 403

    def test_its_container_on_it_is_enough(self, world, machine, applied):
        machine.published[STACK] = [STACK_PORT]
        machine.container(STACK_PORT, "stack")

        assert route(world, world.as_("alice"), STACK_PORT).status_code == 200

    def test_a_stack_noust_deployed_is_known_by_its_directory(
        self, world, machine, applied, monkeypatch
    ):
        """Only an adopted stack has its project recorded; Docker's own answer says the rest."""
        world.store.set_app_compose_project(STACK, None)
        root = world.store.get_app(STACK).app_path

        def ps(where: str) -> FakeRunner:
            labels = f"com.docker.compose.project=x,com.docker.compose.project.working_dir={where}"
            line = {
                "Names": "x-web-1",
                "Image": "web",
                "Ports": f"127.0.0.1:{STACK_PORT}->80/tcp",
                "Labels": labels,
            }
            return FakeRunner().script(["docker", "ps"], stdout=json.dumps(line))

        machine.listeners[STACK_PORT] = [
            Listener(process="docker-proxy", pid=9, unit="docker.service")
        ]
        stack = world.store.get_app(STACK)
        monkeypatch.setattr(site_topology, "published_containers", READ_CONTAINERS)
        for where, theirs in ((root, True), (f"{root}/releases/1", True), ("/opt/other", False)):
            assert port_reach.is_port_of(STACK_PORT, [stack], runner=ps(where)) is theirs, where

    def test_the_port_noust_chose_for_a_container_is_its_own(self, world, machine, applied):
        row = world.store.get_app(API)
        row.app_type = "container"
        world.store.update_app(row)

        assert route(world, world.as_("alice"), API_PORT).status_code == 200

    def test_a_stopped_stack_keeps_its_port(self, world, machine, applied):
        machine.published[STACK] = [STACK_PORT]

        assert route(world, world.as_("alice"), STACK_PORT).status_code == 200

    def test_another_address_of_the_port_does_not_give_the_port(self, world, machine, applied):
        """127.0.0.2 of a stack's is not 127.0.0.1 of the engine, and the site goes to that one."""
        machine.published[STACK] = [DOCKER, REDIS]
        machine.container(DOCKER, "stack")
        machine.container(REDIS, "stack")
        machine.container(REDIS, "other")
        machine.listeners[REDIS] = [Listener(process="docker-proxy", pid=9, unit="docker.service")]

        assert route(world, world.as_("alice"), DOCKER).status_code == 403
        assert route(world, world.as_("alice"), REDIS).status_code == 403

    def test_a_port_the_application_s_own_row_took_from_the_file_is_proven_too(
        self, world, machine, applied
    ):
        row = world.store.get_app(STACK)
        row.port = DOCKER
        world.store.update_app(row)

        assert route(world, world.as_("alice"), DOCKER).status_code == 403


class TestANameOfAnApplication:
    @pytest.fixture
    def shop(self, world: World) -> App:
        row = world.store.get_app(SHOP)
        row.app_type = "nextjs"
        return row

    @pytest.fixture
    def alice(self, world: World):
        with bind(Scope(account_id=1, instance_permissions=frozenset(), team_roles={1: "admin"})):
            yield

    @pytest.mark.parametrize("port", [DOCKER, BLOG_PORT, API_PORT, 9999])
    def test_it_goes_to_a_port_the_application_answers_on(self, world, alice, shop, port):
        with pytest.raises(NoustPermissionError) as refused:
            domains._check_port(shop, "alias", port)
        assert refused.value.field == "port"

    def test_its_own_second_port_is_one(self, world, machine, alice, shop, monkeypatch):
        monkeypatch.setattr(
            "noust.managers.service_manager.ServiceManager.app_units",
            lambda _self, _app: ["shop-acme-example"],
        )
        machine.listeners[4100] = [
            Listener(process="node", pid=5, unit="shop-acme-example.service")
        ]
        domains._check_port(shop, "alias", 4100)
        domains._check_port(shop, "alias", SHOP_PORT)

        machine.listeners[4100].append(Listener(process="redis-server", pid=6, unit=None))
        with pytest.raises(NoustPermissionError):
            domains._check_port(shop, "alias", 4100)

    def test_what_cannot_be_told_is_refused(self, world, machine, alice, shop):
        machine.listeners[4100] = None

        with pytest.raises(NoustPermissionError):
            domains._check_port(shop, "alias", 4100)

    def test_a_stack_declares_it_and_holds_it(self, world, machine, alice):
        stack = world.store.get_app(STACK)
        machine.published[STACK] = [STACK_PORT, DOCKER]
        domains._check_port(stack, "alias", STACK_PORT, published={STACK_PORT, DOCKER})

        with pytest.raises(NoustPermissionError):
            domains._check_port(stack, "alias", DOCKER, published={STACK_PORT, DOCKER})

    def test_the_command_line_names_any(self, world, shop):
        domains._check_port(shop, "alias", DOCKER)

    def test_the_port_of_its_idle_copy_is_one_while_nothing_else_has_it(
        self, world, machine, alice, shop
    ):
        world.store.delete_app(API)
        world.store.set_zero_downtime(SHOP, True)
        domains._check_port(shop, "alias", SHOP_PORT + 1)

    def test_the_port_after_its_own_may_be_something_else_s(self, world, machine, alice, shop):
        world.store.delete_app(API)
        world.store.set_zero_downtime(SHOP, True)
        machine.listeners[SHOP_PORT + 1] = machine.listeners[REDIS]

        with pytest.raises(NoustPermissionError):
            domains._check_port(shop, "alias", SHOP_PORT + 1)

    def test_through_the_api(self, world, monkeypatch):
        row = world.store.get_app(SHOP)
        row.app_type = "nextjs"
        world.store.update_app(row)
        world.store.add_domain(SHOP, "www.shop.example", "alias")
        monkeypatch.setattr(domains, "_site_deployer", lambda *_a, **_k: SimpleNamespace())

        answer = world.client.put(
            f"/api/apps/{SHOP}/domains/www.shop.example/port",
            headers=world.as_("alice"),
            json={"port": DOCKER},
        )

        assert answer.status_code == 403, answer.text
        assert answer.json()["coded"]["code"] == "scope.port_not_here"


class TestThroughACentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    @pytest.mark.parametrize(
        ("who", "port", "status"),
        [("alice", DOCKER, 403), ("alice", SHOP_PORT, 200), ("admin", DOCKER, 200)],
    )
    def test_the_server_answers_as_it_does_here(self, applied, bridge, who, port, status):
        reached, answer = bridge(
            who,
            "POST",
            "/api/sites",
            json={"domain": "new.example", "template": "proxy", "port": port},
        )
        assert (reached, answer.status_code) == (True, status), answer.text

        reached, answer = bridge(
            who,
            "PUT",
            f"/api/apps/{SHOP}/policy",
            json={"routes": [{"kind": "proxy", "path": "/x", "port": port}]},
        )
        assert answer.status_code == status, answer.text


def test_an_application_is_not_created_on_a_port_something_answers_on(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Why an application's own port needs no proof: it was free when it was given."""
    monkeypatch.setattr(
        port_claims,
        "listening_sockets",
        lambda _runner, _protocol: [
            SimpleNamespace(port=DOCKER, address="127.0.0.1", processes=("dockerd",))
        ],
    )

    answer = world.client.post(
        "/api/apps",
        headers=world.as_("alice"),
        json={
            "domain": "new.acme.example",
            "source": "https://git.example.com/acme/new.git",
            "app_type": "nextjs",
            "port": DOCKER,
        },
    )

    assert answer.status_code in (400, 409), answer.text
    assert "2375" in answer.text


def test_a_caller_with_no_application_publishes_none(world: World) -> None:
    assert port_reach.is_port_of(BLOG_PORT, []) is False


def test_every_door_that_takes_a_port_for_a_site_asks() -> None:
    """A model of the site and domain routes with a port in it is read by a handler that asks."""
    root = Path(noust.__file__).parent
    # It says which part of a site would answer a request; it points nothing anywhere.
    reads_only = {"sites.route_site_request"}
    asks = ("require_ports", "_check_port", "set_domain_port", "add_domain")
    unasked: list[str] = []
    for name in ("site_policy", "sites", "domains"):
        tree = ast.parse((root / "web" / "api" / f"{name}.py").read_text(encoding="utf-8"))
        models = {
            node.name: {
                item.target.id: ast.unparse(item.annotation)
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
            for node in tree.body
            if isinstance(node, ast.ClassDef)
        }
        ported = {model for model, fields in models.items() if "port" in fields}
        ported |= {
            model
            for model, fields in models.items()
            if any(inner in annotation for annotation in fields.values() for inner in ported)
        }
        for function in tree.body:
            if not isinstance(function, ast.FunctionDef):
                continue
            takes = {
                ast.unparse(argument.annotation)
                for argument in function.args.args
                if argument.annotation is not None
            }
            names = {node.id for node in ast.walk(function) if isinstance(node, ast.Name)}
            routed = any("router" in ast.unparse(d) for d in function.decorator_list)
            if routed and takes & ported and not names & set(asks):
                unasked.append(f"{name}.{function.name}")

    assert set(unasked) == reads_only
