# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A central, its watcher over the fleet's settings, and three fake servers: what the tests of where a setting stands share.

The watcher reads the real status (:func:`noust.web.fleet_settings_actions.read_standing`, which
is what the console's route and the watcher both ask) and a job it queues runs the real engine
against the fake servers, so a test that says a server is a conflict or is brought up to date says
it of the code that runs.
"""

from __future__ import annotations

from typing import Any

from noust.fleet.aggregate import Asker
from noust.fleet.settings.desired import FleetSettings
from noust.web.fleet_settings_actions import REACH_EVERY, SettingsWatcher, read_standing
from tests.support.fleet_settings_actions_support import apply
from tests.support.fleet_settings_node import ManagedNode
from tests.support.fleet_views_support import Central

__all__ = ["LISTINGS", "READER", "Clock", "Rig"]

READER = Asker(actor="automatic", scope="read")

#: The routes a server lists what it holds on, which the status asks only where it must.
LISTINGS = (
    "/api/notifications/channels",
    "/api/alerts/rules",
    "/api/backup-destinations",
    "/api/registries",
    "/api/variables/server",
    "/api/notifications/console-url",
    "/api/config/policy",
)


class Clock:
    """A clock the test moves."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class Rig:
    """A watcher over the real status of three fake servers; a queued job runs the real engine."""

    def __init__(self, central: Central) -> None:
        self.central = central
        self.settings = FleetSettings(central.store, central.manager.secrets)
        self.clock = Clock()
        self.queued: list[list[str]] = []
        self.watcher = SettingsWatcher(
            queue=self.queue,
            clock=self.clock,
            settings=lambda: self.settings,
            read=self.read,
        )
        self.nodes = {name: ManagedNode(node) for name, node in central.nodes.items()}

    def read(self, settings: FleetSettings) -> dict[str, Any]:
        return read_standing(settings, asker=READER, manager=self.central.manager)

    def queue(self, nodes: list[str], **_kw: Any) -> None:
        self.queued.append(list(nodes))
        apply(self.central, *nodes)

    def view(self) -> dict[str, Any]:
        return self.read(self.settings)

    def entry(self, name: str = "ops") -> dict[str, Any]:
        return next(s for s in self.view()["settings"] if s["name"] == name)

    def cell(self, node: str, name: str = "ops") -> dict[str, Any]:
        return next(c for c in self.entry(name)["servers"] if c["node"] == node)

    def standing(self) -> dict[str, str]:
        return {c["node"]: c["sync"] for c in self.entry()["servers"]}

    def later(self, seconds: float = REACH_EVERY) -> list[str]:
        self.clock.now += seconds
        return self.watcher.look_behind()

    def listings_asked(self, node: str) -> int:
        return sum(
            1
            for request in self.central.nodes[node].requests
            if request.method == "GET" and request.url.path in LISTINGS
        )
