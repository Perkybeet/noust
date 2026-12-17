# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A setting of the fleet that a server holds some other way is a conflict, and the status says so (item 230).

The state the owner's fleet was found in (item 226): every server held the channels the fleet
shares, under the same names, and none of them was the fleet's. The status said "not applied yet",
an apply could not change it (it reports a conflict, which is not a failure) and the screen
promised that the change would arrive by itself. There are two ways a setting stays behind for
good, and each is a state of its own, decided once, here, for the console and for the command line:

- the server **holds one of the same name that this central did not make** (nothing of this central
  is recorded for it): applying leaves it as it is until a person says to take it over;
- the server **refused the value** (it answered the apply with a 4xx): applying the same value
  again gets the same answer until the value or the server changes.

What is pinned: the state is read from the server and never guessed (a server whose listing cannot
be read stays "pending"), what an apply that failed for other reasons is not a conflict, the watcher
does not apply again what only a person can settle, nothing is overwritten unless asked, and a
fleet that is settled asks nobody what it holds.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from noust.core.store import NoustStore
from noust.fleet.aggregate import set_aggregator
from noust.fleet.settings.desired import FleetSettings
from noust.web.fleet_settings_actions import REACH_EVERY
from tests.support.fleet_settings_actions_support import apply, save, states
from tests.support.fleet_settings_rig import Rig
from tests.support.fleet_views_support import Central, build_central

OTHER_VALUE = {
    "type": "slack",
    "enabled": True,
    "settings": {"webhook_url": "https://hooks.example.net/ops"},
}


@pytest.fixture
def central(tmp_path: Path) -> Iterator[Central]:
    built = build_central(tmp_path, ("web-1", "web-2", "web-3"))
    for name in built.nodes:
        FleetSettings(built.store, built.manager.secrets).clear_resync(name)
    yield built
    set_aggregator(None)
    NoustStore.reset_instance()


@pytest.fixture
def rig(central: Central) -> Rig:
    return Rig(central)


class TestAServerThatHoldsTheNameAndIsNotTheFleets:
    def test_it_is_a_conflict_and_not_a_server_that_is_behind(self, rig: Rig) -> None:
        # What the owner's central showed: the servers hold the channel, nothing of this central is recorded.
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        save(rig.settings)

        cell = rig.cell("web-2")

        assert cell["sync"] == "conflict", "today it says pending and an apply cannot change that"
        assert cell["conflict"]["why"] == "held"
        assert cell["conflict"]["coded"]["code"] == "fleet_settings.item_conflict"
        assert "already exists on this server" in cell["conflict"]["message"]
        assert cell["waiting"] is True, "the fleet's value has not arrived: that is still true"
        # The others hold nothing of that name and are simply behind.
        assert rig.cell("web-1")["sync"] == "pending"
        assert rig.cell("web-1")["conflict"] is None

    def test_it_says_what_the_server_has_by_its_name_and_never_by_its_value(self, rig: Rig) -> None:
        rig.nodes["web-2"].hold(
            "channel", "ops", type="slack", webhook_url="https://hooks.example.net/T0/B0/xyz"
        )
        save(rig.settings)

        said = str(rig.cell("web-2")["conflict"])

        assert "ops" in said
        assert "hooks.example.net" not in said and "xyz" not in said

    def test_a_row_of_another_central_is_not_this_centrals_even_at_the_same_version(
        self, rig: Rig
    ) -> None:
        wanted = save(rig.settings)
        for node in rig.nodes.values():
            node.hold("channel", "ops", type="slack")
            node.rows[("channel", "ops")] = {
                "resource": "channel",
                "name": "ops",
                "central": "old-central",
                "version": wanted.version,
                "fingerprint": "f" * 16,
                "state": "managed",
                "change": "c0123456789ab",
                "applied_by": "carol",
                "applied_at": "2026-10-28T10:00:00+00:00",
                "overridden_at": None,
                "restore_requested_at": None,
            }

        assert {c["sync"] for c in rig.entry()["servers"]} == {"conflict"}

    def test_it_is_not_counted_among_the_servers_that_follow_it(self, rig: Rig) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        save(rig.settings)

        entry = rig.entry()

        assert (entry["following"], entry["of"]) == (2, 3)

    def test_the_watcher_does_not_apply_what_only_a_person_can_settle(self, rig: Rig) -> None:
        for node in rig.nodes.values():
            node.hold("channel", "ops", type="slack")
        save(rig.settings)

        assert rig.later() == [], "an apply would leave it as it is, again and again"
        assert rig.later(50 * REACH_EVERY) == []
        assert rig.queued == []

    def test_an_apply_does_not_overwrite_what_the_server_has_unless_it_is_asked_to(
        self, rig: Rig
    ) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack", webhook_url="mine")
        save(rig.settings)

        assert states(apply(rig.central, "web-2"), "web-2") == [("channel", "ops", "conflict")]

        assert rig.nodes["web-2"].held[("channel", "ops")]["webhook_url"] == "mine"
        assert rig.nodes["web-2"].writes == []
        assert rig.cell("web-2")["sync"] == "conflict"

    def test_taking_it_over_settles_it(self, rig: Rig) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        save(rig.settings)

        assert states(apply(rig.central, "web-2", adopt=True), "web-2") == [
            ("channel", "ops", "updated")
        ]

        cell = rig.cell("web-2")
        assert (cell["sync"], cell["conflict"]) == ("in_sync", None)
        assert rig.later() == ["web-1", "web-3"], "the others are only behind"

    def test_a_server_that_goes_without_the_setting_is_only_behind_again(self, rig: Rig) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        save(rig.settings)
        assert rig.cell("web-2")["sync"] == "conflict"

        del rig.nodes["web-2"].held[("channel", "ops")]

        assert rig.cell("web-2")["sync"] == "pending"

    @pytest.mark.parametrize("kind", ["console_link", "policy"])
    def test_what_every_server_has_by_default_is_not_the_servers_own(
        self, rig: Rig, kind: str
    ) -> None:
        # A server always has a console address and a policy: only one its operator chose is a conflict.
        for node in rig.nodes.values():
            node.offer_policy()
        value = (
            {"url": "https://console.example.net"}
            if kind == "console_link"
            else {
                "updates_check": False,
                "ssl_email": "",
                "backup_max_per_app": 5,
                "delivery_max_minutes": 30,
            }
        )
        name = "console" if kind == "console_link" else "general"
        save(rig.settings, name=name, resource=kind, value=value)

        assert rig.cell("web-1", name)["sync"] == "pending"

        rig.nodes["web-1"].hold(
            kind,
            name,
            **(
                {"url": "https://other.example.net"}
                if kind == "console_link"
                else {"ssl_email": "a@example.net"}
            ),
        )

        assert rig.cell("web-1", name)["sync"] == "conflict"
        assert rig.cell("web-2", name)["sync"] == "pending"


class TestAServerThatRefusedTheValue:
    REFUSAL = {"error": "validation_error", "detail": "A slack channel has no setting 'url'"}

    def refuse(self, rig: Rig, node: str = "web-2", status: int | None = None) -> None:
        key = ("PUT", "/api/notifications/channels/ops")
        rig.nodes[node].refusals[key] = self.REFUSAL
        if status is not None:
            rig.nodes[node].refusal_status[key] = status

    def test_it_is_a_conflict_with_the_servers_own_words(self, rig: Rig) -> None:
        self.refuse(rig)
        save(rig.settings)
        assert rig.cell("web-2")["sync"] == "pending", "nothing has been tried yet"

        assert states(apply(rig.central, "web-2"), "web-2") == [("channel", "ops", "failed")]

        cell = rig.cell("web-2")
        assert cell["sync"] == "conflict", "today it says pending, and so it does after every try"
        conflict = cell["conflict"]
        assert conflict["why"] == "rejected"
        assert "A slack channel has no setting 'url'" in (conflict["said"] or "")
        assert conflict["code"] == "validation_error"
        assert conflict["coded"]["code"] == "fleet_settings.item_refused"

    def test_a_server_that_failed_is_not_one_that_said_no(self, rig: Rig) -> None:
        self.refuse(rig, status=500)
        save(rig.settings)

        assert states(apply(rig.central, "web-2"), "web-2") == [("channel", "ops", "failed")]

        assert rig.cell("web-2")["sync"] == "pending"
        assert rig.cell("web-2")["conflict"] is None

    def test_a_server_that_did_not_answer_is_not_one_that_said_no(self, rig: Rig) -> None:
        save(rig.settings)
        rig.central.nodes["web-2"].down = True

        apply(rig.central, "web-2")
        rig.central.nodes["web-2"].down = False

        assert rig.cell("web-2")["conflict"] is None

    def test_the_watcher_does_not_try_the_same_value_again_and_a_new_value_is_tried(
        self, rig: Rig
    ) -> None:
        self.refuse(rig)
        save(rig.settings)
        apply(rig.central, "web-2")
        rig.queued.clear()

        assert rig.later() == ["web-1", "web-3"], "web-2 said no to this very value"
        assert rig.later(50 * REACH_EVERY) == []

        save(rig.settings, value=OTHER_VALUE)
        assert "web-2" in rig.later(), "another value is another question"

    def test_a_person_applying_it_again_tries_it_and_it_settles_once_the_server_accepts(
        self, rig: Rig
    ) -> None:
        self.refuse(rig)
        save(rig.settings)
        apply(rig.central, "web-2")
        assert rig.cell("web-2")["sync"] == "conflict"

        del rig.nodes["web-2"].refusals[("PUT", "/api/notifications/channels/ops")]
        apply(rig.central, "web-2")

        assert rig.cell("web-2")["sync"] == "in_sync"

    def test_a_server_that_was_updated_since_is_tried_again_by_itself(self, rig: Rig) -> None:
        """What an older Noust did not accept, the one it runs now may."""
        self.refuse(rig)
        save(rig.settings)
        apply(rig.central, "web-2")
        assert rig.cell("web-2")["sync"] == "conflict"
        rig.later()
        rig.queued.clear()

        rig.central.nodes["web-2"].version = "4.4.0"
        rig.central.manager.test("web-2")
        del rig.nodes["web-2"].refusals[("PUT", "/api/notifications/channels/ops")]

        assert rig.cell("web-2")["sync"] == "pending"
        assert "web-2" in rig.later()
        assert rig.cell("web-2")["sync"] == "in_sync"

    def test_a_value_changed_in_the_fleet_clears_it(self, rig: Rig) -> None:
        self.refuse(rig)
        save(rig.settings)
        apply(rig.central, "web-2")

        save(rig.settings, value=OTHER_VALUE)

        assert rig.cell("web-2")["sync"] == "pending"


class TestWhatIsNeverGuessed:
    def test_a_server_whose_listing_cannot_be_read_stays_behind_and_is_not_called_a_conflict(
        self, rig: Rig
    ) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        rig.nodes["web-2"].unreadable.add("/api/notifications/channels")
        save(rig.settings)

        cell = rig.cell("web-2")

        assert (cell["sync"], cell["conflict"]) == ("pending", None)
        # The other servers' cells are as they were.
        assert rig.cell("web-1")["sync"] == "pending"

    def test_a_server_that_is_settled_is_not_asked_what_it_holds(self, rig: Rig) -> None:
        save(rig.settings)
        apply(rig.central)
        before = {name: rig.listings_asked(name) for name in rig.central.nodes}

        rig.view()

        assert {name: rig.listings_asked(name) for name in rig.central.nodes} == before

    def test_a_server_left_out_of_the_fleet_is_not_asked_either(self, rig: Rig) -> None:
        rig.settings.set_mode("web-3", "independent", person="carol")
        rig.nodes["web-3"].hold("channel", "ops", type="slack")
        save(rig.settings)

        cell = rig.cell("web-3")

        assert cell["origin"] == "independent" and cell["conflict"] is None
        assert cell["if_followed"] == "pending"
        assert rig.listings_asked("web-3") == 0

    def test_a_server_on_an_older_noust_is_unsupported_not_a_conflict(self, rig: Rig) -> None:
        rig.nodes["web-2"].hold("channel", "ops", type="slack")
        rig.nodes["web-2"].kinds.remove("channel")
        save(rig.settings)

        assert rig.cell("web-2")["sync"] == "unsupported"
        assert rig.listings_asked("web-2") == 0
