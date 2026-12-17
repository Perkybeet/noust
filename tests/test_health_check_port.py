# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which port a health check asks: one the application was given, or one it answers on.

The gate connects from the server itself, so who does not run it points the check at its own application.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core import app_health_store
from noust.core.app_health_store import HealthExtras
from noust.core.store import Service
from noust.deployers import lifecycle
from noust.deployers.bluegreen import Listener
from noust.managers.site_policy import SitePolicyManager, validated
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.port_world import (  # noqa: F401
    BLOG_PORT,
    DOCKER,
    REDIS,
    SHOP,
    SHOP_PORT,
    STACK,
    STACK_PORT,
    machine,
    world,
)
from tests.support.teams_support import World

# ruff: noqa: F811


@pytest.fixture(autouse=True)
def shop_runs(world: World) -> None:
    row = world.store.get_app(SHOP)
    row.app_type, row.is_static = "nextjs", False
    world.store.update_app(row)


def check(world: World, who: dict[str, str], port: int | None, domain: str = SHOP, **more: Any):
    return world.client.patch(
        f"/api/apps/{domain}/health", headers=who, json={"path": "/up", "port": port, **more}
    )


@pytest.mark.parametrize("port", [DOCKER, REDIS, BLOG_PORT, 22, 9999])
def test_a_port_of_something_else_is_refused_and_nothing_changes(world, port):
    world.store.set_app_health(SHOP, path="/before", expect=None, timeout=None)

    answer = check(world, world.as_("alice"), port, host="docker", scheme="https")

    assert answer.status_code == 403, answer.text
    assert answer.json()["coded"]["code"] == "scope.health_port_not_here"
    assert answer.json()["fields"] is not None
    assert world.store.get_app(SHOP).health_path == "/before"
    assert app_health_store.get_extras(SHOP, store=world.store) == HealthExtras()


def test_the_application_s_own_port_and_no_port_are_accepted(world):
    for port in (SHOP_PORT, None):
        assert check(world, world.as_("alice"), port).status_code == 200


def test_a_second_port_it_answers_on_is_its_own(world, machine, monkeypatch):
    monkeypatch.setattr(
        "noust.managers.service_manager.ServiceManager.app_units",
        lambda _self, _app: ["shop-acme-example"],
    )
    machine.listeners[4100] = [Listener(process="node", pid=5, unit="shop-acme-example.service")]

    assert check(world, world.as_("alice"), 4100).status_code == 200


def test_the_ports_it_was_given_are_its_own_while_it_is_stopped(world):
    alice = world.as_("alice")
    world.store.add_domain(SHOP, "admin.shop.example", "alias")
    world.store.set_domain_port(SHOP, "admin.shop.example", 4200)
    policies = SitePolicyManager(world.store)
    routes = [{"kind": "proxy", "path": "/metrics", "port": 4300}]
    policies.save(SHOP, validated(policies.get(SHOP), {"routes": routes}), actor="root")
    unit = Service(name="shop-acme-example-api", app_id=world.store.get_app(SHOP).id, port=4400)
    world.store.create_service(unit)

    for port in (4200, 4300, 4400):
        assert check(world, alice, port).status_code == 200, port
    assert check(world, alice, 4500).status_code == 403


def test_a_stack_checks_what_it_publishes_and_not_what_its_file_claims(world, machine):
    machine.published[STACK] = [STACK_PORT, DOCKER]
    row = world.store.get_app(STACK)
    row.port = DOCKER
    world.store.update_app(row)

    assert check(world, world.as_("alice"), STACK_PORT, STACK).status_code == 200
    assert check(world, world.as_("alice"), DOCKER, STACK).status_code == 403


def test_who_runs_the_server_names_any(world):
    for who in (world.as_("admin"), world.master):
        assert check(world, who, DOCKER).status_code == 200


def test_the_command_line_names_any(world):
    lifecycle.set_health_check(
        SHOP, path=None, expect=None, timeout=None, extras=HealthExtras(port=DOCKER)
    )

    assert app_health_store.get_extras(SHOP, store=world.store).port == DOCKER


@pytest.mark.parametrize(
    ("who", "port", "status"),
    [("alice", DOCKER, 403), ("alice", SHOP_PORT, 200), ("admin", DOCKER, 200)],
)
def test_through_a_central(world, fleet: StoreManager, monkeypatch, who, port, status):
    bridge: Bridge = build_bridge(world, monkeypatch)

    reached, answer = bridge(
        who, "PATCH", f"/api/apps/{SHOP}/health", json={"path": "/up", "port": port}
    )

    assert (reached, answer.status_code) == (True, status), answer.text


def test_the_settings_are_written_in_one_place_which_asks_first():
    """The next way in to a health check goes through the function that judges its port."""
    root = Path(noust.__file__).parent
    writers = {}
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "set_extras" not in text and "app_health" not in text:
            continue
        tree = ast.parse(text)
        names = {
            alias.asname or alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "noust.core.app_health_store"
            for alias in node.names
            if alias.name == "set_extras"
        } | {"app_health_store.set_extras"}
        for function in ast.walk(tree):
            if isinstance(function, ast.FunctionDef):
                found = [n for n in ast.walk(function) if isinstance(n, ast.Call)]
                calls = [ast.unparse(n.func) for n in sorted(found, key=lambda n: n.lineno)]
                if names & set(calls):
                    writers[f"{path.relative_to(root)}:{function.name}"] = calls

    assert list(writers) == ["deployers/lifecycle.py:set_health_check"]
    (calls,) = writers.values()
    assert calls.index("checked_extras") < calls.index("store.set_app_health")
