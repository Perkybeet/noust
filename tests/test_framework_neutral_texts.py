# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a sentence says when a framework other than the ENS holds a control on (item 215).

Noust has nine frameworks and works with none. What changes how a server behaves is a control,
which any of them (or the operator's own setting) turns on; the ENS is one of them. A sentence
that refuses, asks or helps must name the control that decides, and say where it comes from only
by reading who holds it, so these tests turn on ISO/IEC 27001 alone (or a setting, where no other
framework asks for the control) and fail on a sentence that still blames the ENS profile.
"""

from __future__ import annotations

import re
import shlex
from typing import Any

import click
import pytest
from click.testing import CliRunner

from noust.cli import audit_policy
from noust.cli.app import REASON_HELP, Context, NoustGroup, cli
from noust.core.audit import Actor
from noust.core.server_text import say
from tests.support.cli_tree_support import commands_named, names_a_command, walk

#: Words that make a sentence about the ENS: the framework, its profile of before frameworks, and
#: the spelling of its ids. The option ``--force-ens`` is a public name and is not a sentence.
BLAME = re.compile(
    r"\bENS\b|ens-medium|ens-media|ens-basica|ens-alta|Esquema Nacional", re.IGNORECASE
)


def says_ens(text: str) -> bool:
    """Whether a sentence speaks of the ENS, leaving out the public option name ``--force-ens``."""
    return BLAME.search(text.replace("--force-ens", "")) is not None


def run(command: str, input: str = "y\n") -> Any:
    """Run a command the way an operator types it, as the error that suggested it prints it."""
    argv = shlex.split(command)
    assert argv[0] == "noust", command
    return CliRunner().invoke(cli, argv[1:], input=input)


@pytest.fixture(autouse=True)
def operator(monkeypatch: pytest.MonkeyPatch) -> None:
    actor = Actor(kind="cli", id="0", name="root", via="sudo", source=None)
    monkeypatch.setattr(audit_policy.audit, "cli_actor", lambda: actor)


class TestTheHelpOfReason:
    def test_it_names_the_control_and_no_framework(self) -> None:
        assert "change_reasons" in REASON_HELP
        assert not says_ens(REASON_HELP)

    def test_the_option_every_group_adds_carries_it(self) -> None:
        shared = [
            option
            for _path, command in walk(cli)
            for option in command.params
            if isinstance(option, click.Option) and option.help == REASON_HELP
        ]

        assert shared, "no command carries the shared --reason help"

    def test_a_server_where_only_iso_asks_for_a_reason_refuses_without_naming_the_ens(
        self, real_config: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from noust.core.audit import failclosed

        # ISO/IEC 27001 also refuses changes while the trail cannot be written; what is under test
        # is the reason, so the trail is taken as writable.
        monkeypatch.setattr(failclosed, "refusal", lambda config=None: None)
        real_config.set("security.frameworks", ["iso-27001"])

        @click.group("thing", cls=NoustGroup)
        def thing() -> None:
            """A group standing in for any command module."""

        @thing.command("change")
        @click.argument("name")
        def change(name: str) -> None:
            """Change something."""

        result = CliRunner().invoke(thing, ["change", "shop"], obj=Context())

        assert result.exit_code == 2 and "--reason" in result.output
        assert "change_reasons" in result.output
        assert not says_ens(result.output)


class TestTheBackupsThatLeaveOnlySealed:
    """Two hints said the ens-medium profile refused a copy; the control is ``backup_encryption``."""

    CODES = (
        ("backup_collection.server_lets_copy_leave", {}),
        ("backup_destinations.encrypted_backups_leave_server", {"name": "offsite"}),
    )

    @pytest.mark.parametrize(("code", "values"), CODES)
    def test_the_hint_names_the_control_and_no_profile(
        self, code: str, values: dict[str, str]
    ) -> None:
        hint = say(code, **values).hint

        assert hint is not None and "backup_encryption" in hint
        assert not says_ens(hint)

    @pytest.mark.parametrize(("code", "values"), CODES)
    def test_every_command_it_tells_the_operator_to_run_exists(
        self, code: str, values: dict[str, str]
    ) -> None:
        hint = say(code, **values).hint or ""

        named = commands_named(hint)
        assert named, hint
        assert [one for one in named if not names_a_command(one)] == []


class TestTheApprovalOfWhatATokenChanges:
    def test_the_note_names_the_control_and_no_profile(self) -> None:
        from noust.core.caller_policy import PROPOSE, _why_not
        from noust.core.callers import TOKEN

        note = _why_not(TOKEN, "apps.deploy", (PROPOSE,))

        assert "token_production_approval" in note
        assert not says_ens(note) and "security profile" not in note

    def test_the_list_of_cells_says_which_control_holds_the_floor(
        self, tmp_path: Any, real_config: Any
    ) -> None:
        from noust.core.store import NoustStore

        NoustStore.reset_instance()
        NoustStore(tmp_path / "noust.db")
        try:
            real_config.set("security.token_production_approval", True)
            runner = CliRunner()
            runner.invoke(
                cli, ["approvals", "policy", "set", "apps.deploy", "token", "other", "never"]
            )

            result = runner.invoke(cli, ["approvals", "policy", "show"])
        finally:
            NoustStore.reset_instance()

        assert result.exit_code == 0, result.output
        assert "token_production_approval" in result.output
        assert not says_ens(result.output) and "security profile" not in result.output
