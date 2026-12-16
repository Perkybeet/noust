# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The version a central shows for a server is the one the server last said, whoever asked.

A server updated by hand, by its own package manager or by its own console, tells the central its
new version in the next answer to anything the central asks it. The central used to learn it
only from ``noust node test`` (item 225): the reachability probe moved "last seen" and left the
version where an update through the fleet had put it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core.store import NoustStore
from noust.fleet import aggregate
from noust.fleet.aggregate import Asker, gather, set_aggregator
from noust.fleet.probe import PROBE_ACTOR
from tests.support.fleet_views_support import build_central


@pytest.fixture(autouse=True)
def _central_named_nas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("noust.fleet.nodes.central_name", lambda: "nas")


@pytest.fixture
def central(tmp_path: Path):
    built = build_central(tmp_path, web_2="4.2.1", web_3="4.2.1")
    yield built
    set_aggregator(None)
    NoustStore.reset_instance()


def _probe_round(central: Any, **kwargs: Any) -> Any:
    """Ask what the monitor's probe asks every round, through the one aggregator."""
    return gather(
        "servers",
        asker=Asker(actor=PROBE_ACTOR, scope="read", heartbeat=30),
        manager=central.manager,
        refresh=True,
        deadline=None,
        **kwargs,
    )


def _recorded(central: Any, name: str) -> str | None:
    record = central.store.get_node(name)
    return record.version if record else None


def _version_requests(central: Any, name: str) -> int:
    return sum(1 for r in central.nodes[name].requests if r.url.path == aggregate.VERSION_PATH)


class TestAServerUpdatedOutsideTheFleet:
    def test_the_probes_round_records_the_version_the_server_now_reports(self, central):
        assert _recorded(central, "web-2") == "4.2.1"
        central.nodes["web-2"].version = "4.3.0"

        _probe_round(central)

        assert _recorded(central, "web-2") == "4.3.0"
        assert _recorded(central, "web-3") == "4.2.1"

    def test_the_version_moves_even_when_the_last_seen_was_written_a_moment_ago(self, central):
        _probe_round(central)
        central.nodes["web-2"].version = "4.3.0"
        seen = central.store.get_node("web-2").last_seen
        assert seen is not None

        _probe_round(central)

        assert _recorded(central, "web-2") == "4.3.0"

    def test_a_look_at_another_view_records_it_too(self, central):
        central.nodes["web-2"].version = "4.3.0"

        gather("apps", manager=central.manager, refresh=True, deadline=None)

        assert _recorded(central, "web-2") == "4.3.0"

    def test_a_round_asks_each_server_for_nothing_it_did_not_ask_before(self, central):
        _probe_round(central)
        before = {name: len(node.requests) for name, node in central.nodes.items()}
        central.nodes["web-2"].version = "4.3.0"

        _probe_round(central)

        asked = {name: len(node.requests) - before[name] for name, node in central.nodes.items()}
        assert asked == {"web-2": 1, "web-3": 1}

    def test_the_version_is_asked_once_for_the_looks_that_carry_none(self, central):
        central.nodes["web-2"].version = "4.3.0"

        gather("apps", manager=central.manager, refresh=True, deadline=None)
        gather("apps", manager=central.manager, refresh=True, deadline=None)
        gather("certificates", manager=central.manager, refresh=True, deadline=None)

        assert _version_requests(central, "web-2") == 1

    def test_the_version_is_asked_again_when_the_window_has_passed(self, central):
        gather("apps", manager=central.manager, refresh=True, deadline=None)
        central.nodes["web-2"].version = "4.3.0"
        central.fleet.clock.advance(aggregate.VERSION_RECHECK_SECONDS + 1)

        gather("apps", manager=central.manager, refresh=True, deadline=None)

        assert _version_requests(central, "web-2") == 2
        assert _recorded(central, "web-2") == "4.3.0"

    def test_a_view_that_already_carries_the_version_makes_it_a_request_of_its_own_never(
        self, central
    ):
        gather("servers", manager=central.manager, refresh=True, deadline=None)
        gather("apps", manager=central.manager, refresh=True, deadline=None)
        central.fleet.clock.advance(aggregate.VERSION_RECHECK_SECONDS - 1)
        gather("apps", manager=central.manager, refresh=True, deadline=None)

        assert _version_requests(central, "web-2") == 1

    def test_a_server_that_does_not_answer_the_version_is_still_seen(self, central):
        central.nodes["web-2"].responses["/api/system/version"] = (500, {"error": "boom"})

        result = gather("apps", manager=central.manager, refresh=True, deadline=None)

        assert result.outcome("web-2").status == "ok"
        assert _recorded(central, "web-2") == "4.2.1"

    def test_a_server_that_does_not_say_its_version_keeps_the_one_recorded(self, central):
        central.nodes["web-2"].responses["/api/system/version"] = (200, {"has_update": False})

        _probe_round(central)

        assert _recorded(central, "web-2") == "4.2.1"
