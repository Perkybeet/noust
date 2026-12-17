# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Saying which control asks, and how to stop it asking.

The owner, holding every permission, was asked for an approval and for a reason and read it as a
permissions problem: both come from controls (``approvals``, ``change_reasons``) that apply to
everybody. A refusal that asks something of a person says which control asks, who turned it on, and
the command that turns it off, and a test runs each command it names.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from noust.cli import audit_policy
from noust.cli.app import cli
from noust.core.audit import Actor
from noust.core.compliance import resolve
from noust.core.compliance.explain import why_on
from noust.core.config import Config
from noust.core.store import NoustStore, get_store


@pytest.fixture(autouse=True)
def operator(monkeypatch: pytest.MonkeyPatch) -> None:
    actor = Actor(kind="cli", id="0", name="root", via="sudo", source=None)
    monkeypatch.setattr(audit_policy.audit, "cli_actor", lambda: actor)


@pytest.fixture(autouse=True)
def store(tmp_path: Path) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    instance = get_store()
    yield instance
    NoustStore.reset_instance()


def run(argv: list[str], input: str = "y\n") -> Any:
    return CliRunner().invoke(cli, argv, input=input)


class TestAControlTheOperatorSwitchedOn:
    def test_it_says_which_control_and_the_command_that_turns_it_off(
        self, real_config: Config
    ) -> None:
        real_config.set("approval.enabled", True)

        why = why_on("approvals", real_config)

        assert why.control == "approvals" and why.forced_by == ()
        assert why.command == "noust compliance set approvals off"
        assert "Settings > Compliance" in why.sentence()
        assert "approvals" in why.sentence() and why.command in why.sentence()

    def test_it_is_a_sentence_of_the_catalog_with_the_control_and_the_command_as_values(
        self, real_config: Config
    ) -> None:
        real_config.set("approval.enabled", True)

        said = why_on("approvals", real_config).said()

        assert said is not None
        assert said.code == "controls.asked_by_setting"
        assert said.params == {
            "control": "approvals",
            "command": "noust compliance set approvals off",
        }
        assert said.hint is not None and "noust compliance set approvals off" in said.hint

    def test_the_command_it_names_works(self, real_config: Config) -> None:
        real_config.set("approval.enabled", True)
        why = why_on("approvals", real_config)

        result = run(shlex.split(why.command)[1:])

        assert result.exit_code == 0, result.output
        assert not resolve.is_on("approvals", real_config)


class TestAControlAFrameworkAsksFor:
    def test_it_names_the_framework_and_the_command_that_takes_it_off(
        self, real_config: Config
    ) -> None:
        assert run(["compliance", "enable", "ens-media", "--yes"]).exit_code == 0

        why = why_on("approvals", real_config)

        assert why.forced_by == ("ens-media",)
        assert why.command.startswith("noust compliance disable ens-media")
        assert "ens-media" in why.sentence()
        assert "cannot" in why.sentence() or "stays" in why.sentence()

    def test_it_is_the_sentence_for_a_framework_with_the_frameworks_as_a_value(
        self, real_config: Config
    ) -> None:
        run(["compliance", "enable", "ens-media", "iso-27001", "--yes"])

        said = why_on("separation_of_duties", real_config).said()

        assert said is not None
        assert said.code == "controls.asked_by_framework"
        assert said.params["frameworks"] == "ens-media, iso-27001"
        assert said.params["control"] == "separation_of_duties"

    def test_the_command_it_names_works_and_carries_the_reason_that_server_asks_for(
        self, real_config: Config
    ) -> None:
        run(["compliance", "enable", "ens-media", "--yes"])
        why = why_on("approvals", real_config)

        result = run(shlex.split(why.command)[1:])

        assert result.exit_code == 0, result.output
        assert not resolve.is_on("approvals", real_config)

    def test_several_frameworks_are_all_named(self, real_config: Config) -> None:
        run(["compliance", "enable", "ens-media", "iso-27001", "--yes"])

        why = why_on("separation_of_duties", real_config)

        assert set(why.forced_by) == {"ens-media", "iso-27001"}
        assert "ens-media" in why.command and "iso-27001" in why.command


class TestAControlThatIsOff:
    def test_it_has_nothing_to_explain(self, real_config: Config) -> None:
        why = why_on("approvals", real_config)

        assert why.on is False
        assert why.sentence() == ""
        assert why.said() is None


class TestTheReasonTheCommandLineAsksFor:
    def test_it_says_which_control_asks_and_how_to_stop_it(self, real_config: Config) -> None:
        real_config.set("security.change_reasons", True)

        result = run(["compliance", "set", "session_idle_minutes", "10", "--yes"])

        assert result.exit_code == 2
        assert "change_reasons" in result.output
        assert "noust compliance set change_reasons off" in result.output
        assert "Settings > Compliance" in result.output

    def test_the_command_it_names_works(self, real_config: Config) -> None:
        real_config.set("security.change_reasons", True)
        refused = run(["compliance", "set", "session_idle_minutes", "10", "--yes"])
        command = next(
            line.strip()
            for line in refused.output.splitlines()
            if line.strip().startswith("noust compliance set change_reasons")
        )

        result = run(shlex.split(command)[1:])

        assert result.exit_code == 0, result.output
        assert not resolve.is_on("change_reasons", real_config)


class TestWhoHoldsItOn:
    """A refusal that is not a coded sentence still says who holds the control, in one phrase."""

    def test_a_framework_other_than_the_ens_is_named_alone(self, real_config: Config) -> None:
        real_config.set("security.frameworks", ["iso-27001"])

        why = why_on("console_exposure", real_config)

        assert why.holder() == "the framework in force (iso-27001)"
        assert "ens" not in why.holder().lower()

    def test_several_frameworks_are_all_named(self, real_config: Config) -> None:
        real_config.set("security.frameworks", ["iso-27001", "nis2"])

        holder = why_on("second_factor", real_config).holder()

        assert holder.startswith("the frameworks in force (")
        assert "iso-27001" in holder and "nis2" in holder

    def test_the_operators_own_setting_is_that_and_no_framework(self, real_config: Config) -> None:
        real_config.set("security.console_exposure", "refused")

        why = why_on("console_exposure", real_config)

        assert why.forced_by == ()
        assert why.holder() == "this server's own setting"

    def test_the_command_for_a_control_that_is_a_choice_works(self, real_config: Config) -> None:
        real_config.set("security.console_exposure", "refused")
        why = why_on("console_exposure", real_config)

        result = run(shlex.split(why.command)[1:])

        assert result.exit_code == 0, result.output
        assert not resolve.restricts("console_exposure", real_config)

    def test_the_command_for_a_framework_that_is_not_the_ens_works(
        self, real_config: Config
    ) -> None:
        assert run(["compliance", "enable", "iso-27001", "--yes"]).exit_code == 0
        why = why_on("console_exposure", real_config)

        result = run(shlex.split(why.command)[1:])

        assert result.exit_code == 0, result.output
        assert not resolve.restricts("console_exposure", real_config)

    def test_a_refusal_says_who_holds_it_what_follows_and_the_command_that_allows_it(
        self, real_config: Config
    ) -> None:
        real_config.set("security.frameworks", ["iso-27001"])

        said = why_on("database_remote_listen", real_config).refusal("so a tunnel is used")

        assert said.startswith(
            "It is refused on this server by the framework in force (iso-27001), so a tunnel is "
            "used. To allow it: noust compliance disable iso-27001"
        )
