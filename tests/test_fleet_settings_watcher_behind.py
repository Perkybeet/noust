# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The console's slow look at a server whose settings are behind the fleet's.

A setting is applied when it is saved, and again to a server that joined or came back. A server
that missed a push for any other reason (it was restarting while the central saved, a request was
lost) stayed behind with nobody to notice: the screen said "not applied yet" and promised that the
change would arrive, and nothing was going to bring it. So, now and then, the watcher reads where
each server stands, whatever the settings are, and applies the fleet's settings to the servers
that are behind. What is pinned: a server that missed a push is brought up to date with nobody
asking, on the real engine and fake servers; only a server that an apply can change is queued
(never one that is refused, on an older Noust, independent, unreachable or that changed the setting
itself); and a server that stays behind after an apply that could not change anything (it holds a
setting of the same name that the fleet did not make, whether its row was released when a central
went or another central's, which only the operator may take over) is not applied to again until
the fleet's value changes, while one whose apply failed is tried again.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.core.store import NoustStore
from noust.fleet.aggregate import Asker, set_aggregator
from noust.fleet.settings.desired import FleetSettings
from noust.fleet.settings.status import read
from noust.web.fleet_settings_actions import LEFT_ALONE, REACH_EVERY, SettingsWatcher
from tests.support.fleet_settings_actions_support import apply, save, states
from tests.support.fleet_settings_node import ManagedNode
from tests.support.fleet_views_support import Central, build_central

READER = Asker(actor="automatic", scope="read")


class Clock:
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
            read=lambda settings: read(settings, asker=READER, manager=central.manager),
        )
        self.nodes = {name: ManagedNode(node) for name, node in central.nodes.items()}

    def queue(self, nodes: list[str], **_kw: Any) -> None:
        self.queued.append(list(nodes))
        apply(self.central, *nodes)

    def standing(self) -> dict[str, str]:
        view = read(self.settings, asker=READER, manager=self.central.manager)
        return {c["node"]: c["sync"] for c in view["settings"][0]["servers"]}

    def later(self, seconds: float = REACH_EVERY) -> list[str]:
        self.clock.now += seconds
        return self.watcher.look_behind()


@pytest.fixture(autouse=True)
def nothing_left_alone() -> Iterator[None]:
    LEFT_ALONE.clear()
    yield
    LEFT_ALONE.clear()


@pytest.fixture
def central(tmp_path: Path):
    built = build_central(tmp_path, ("web-1", "web-2", "web-3"))
    # Adding a server notes it for a first look: here nothing is waiting but what the test makes.
    for name in built.nodes:
        FleetSettings(built.store, built.manager.secrets).clear_resync(name)
    yield built
    set_aggregator(None)
    NoustStore.reset_instance()


@pytest.fixture
def rig(central: Central) -> Rig:
    return Rig(central)


class TestAServerThatMissedAPush:
    def test_it_is_brought_up_to_date_with_nobody_asking(self, rig: Rig) -> None:
        save(rig.settings)
        apply(rig.central)
        # The fleet's value changes while the servers do not take it (no apply follows the save).
        save(rig.settings, value={"type": "slack", "enabled": True, "settings": {"url": "u"}})
        assert set(rig.standing().values()) == {"pending"}
        assert rig.settings.pending_resync() == []

        queued = rig.later()

        assert queued == ["web-1", "web-2", "web-3"]
        assert set(rig.standing().values()) == {"in_sync"}

    def test_once_up_to_date_nothing_is_applied_again(self, rig: Rig) -> None:
        save(rig.settings)
        apply(rig.central)
        save(rig.settings, value={"type": "slack", "enabled": True, "settings": {"url": "u"}})
        rig.later()

        assert rig.later() == []
        assert len(rig.queued) == 1

    def test_a_fleet_without_settings_asks_nobody(self, rig: Rig) -> None:
        assert rig.later() == []
        assert all(not node.node.requests for node in rig.nodes.values())

    def test_the_look_is_slow(self, rig: Rig) -> None:
        save(rig.settings)
        assert rig.later() != []
        save(rig.settings, value={"type": "slack", "enabled": True, "settings": {"url": "u"}})

        assert rig.later(REACH_EVERY - 1) == []
        assert rig.later(1) != []


class TestWhatAnApplyCannotChange:
    """The state the owner's fleet was found in: every server held the channels and none was theirs."""

    def hold_without_a_row(self, rig: Rig, how: str) -> None:
        for node in rig.nodes.values():
            node.hold("channel", "ops", type="slack")
        if how == "another_central":
            for node in rig.nodes.values():
                node.rows[("channel", "ops")] = {
                    "resource": "channel",
                    "name": "ops",
                    "central": "old-central",
                    "version": 3,
                    "fingerprint": "f" * 16,
                    "state": "managed",
                    "change": "c0123456789ab",
                    "applied_by": "carol",
                    "applied_at": "2026-10-28T10:00:00+00:00",
                    "overridden_at": None,
                    "restore_requested_at": None,
                }

    @pytest.mark.parametrize("how", ["row_released", "another_central"])
    def test_a_server_that_holds_the_name_and_is_not_the_fleets_is_applied_to_once(
        self, rig: Rig, how: str
    ) -> None:
        self.hold_without_a_row(rig, how)
        save(rig.settings)
        assert set(rig.standing().values()) == {"pending"}

        assert rig.later() == ["web-1", "web-2", "web-3"]

        assert set(rig.standing().values()) == {"pending"}, "an apply cannot change this"
        assert rig.later() == []
        assert rig.later(50 * REACH_EVERY) == [], "not at every look, and not an hour later"
        assert len(rig.queued) == 1

    def test_the_operator_taking_it_over_settles_it_and_it_stays_settled(self, rig: Rig) -> None:
        self.hold_without_a_row(rig, "row_released")
        save(rig.settings)
        rig.later()

        assert states(apply(rig.central, "web-2", adopt=True), "web-2") == [
            ("channel", "ops", "updated")
        ]

        assert rig.standing()["web-2"] == "in_sync"
        assert rig.later() == []

    def test_a_new_value_of_the_fleet_is_a_new_state_and_is_tried_at_the_next_look(
        self, rig: Rig
    ) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        save(rig.settings)
        rig.later()
        rig.queued.clear()

        save(rig.settings, value={"type": "slack", "enabled": True, "settings": {"url": "u"}})

        assert rig.later() == ["web-1", "web-2", "web-3"]

    def test_a_server_that_refused_it_is_tried_again(self, rig: Rig) -> None:
        rig.nodes["web-2"].refusals[("PUT", "/api/notifications/channels/ops")] = {
            "error": "validation_error",
            "detail": "No",
        }
        save(rig.settings)
        assert rig.later() == ["web-1", "web-2", "web-3"]
        assert states(apply(rig.central, "web-2"), "web-2") == [("channel", "ops", "failed")]
        rig.queued.clear()

        assert rig.later() == ["web-2"], "a failure may pass: only what cannot change is left"

    @pytest.mark.parametrize("ceiling", ["read", "deploy"])
    def test_a_server_whose_ceiling_does_not_let_the_central_set_it_is_left(
        self, rig: Rig, ceiling: str
    ) -> None:
        rig.central.store.set_node_access("web-1", ceiling, False)
        save(rig.settings)

        assert "web-1" not in rig.later()

    def test_a_server_on_an_older_noust_is_left(self, rig: Rig) -> None:
        rig.nodes["web-2"].kinds.remove("channel")
        save(rig.settings)

        assert rig.later() == ["web-1", "web-3"]

    def test_an_independent_server_is_left(self, rig: Rig) -> None:
        rig.settings.set_mode("web-3", "independent", person="carol")
        save(rig.settings)

        assert rig.later() == ["web-1", "web-2"]

    def test_a_server_that_does_not_answer_is_left_for_when_it_comes_back(self, rig: Rig) -> None:
        rig.central.nodes["web-2"].down = True
        save(rig.settings)

        assert rig.later() == ["web-1", "web-3"]

    def test_a_setting_its_server_changed_itself_is_left_as_its_own(self, rig: Rig) -> None:
        save(rig.settings)
        apply(rig.central)
        rig.nodes["web-1"].edit_by_hand("channel", "ops", enabled=False)
        rig.queued.clear()

        assert rig.later() == []
