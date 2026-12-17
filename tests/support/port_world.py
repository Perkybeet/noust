# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A server with two teams, where the kernel and Docker say what answers on each port."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.deployers import bluegreen
from noust.deployers.bluegreen import Listener
from noust.managers import port_claims, site_topology
from tests.support.teams_support import World, build_world, make_app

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
