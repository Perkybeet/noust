# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust web install --renew``: the one command that makes the console's own packages new again.

The command health and the doctor print is this one, and an update of Noust runs it, so what it
says and what it refuses are held here: it never installs the system's packages again, it says
when the console that runs will start using the new copy, and a rehearsal changes nothing.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from noust.cli.app import cli as root_cli
from noust.cli.commands import web
from noust.core import paths, web_stack
from noust.core.exceptions import DependencyError, ServiceError
from noust.managers import console_packages
from tests.support.web_stacks import (
    DEBIAN_12,
    UBUNTU_24_04,
    make_ready_copy,
    pretend_system,
    use_lists,
)


@pytest.fixture
def old_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """A Debian 12 server with Noust's own copy, which is where a renewal is for."""
    monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "web-env")
    use_lists(monkeypatch, tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
    monkeypatch.delenv("SERVICE_RESULT", raising=False)
    state = pretend_system(monkeypatch, DEBIAN_12)
    make_ready_copy(paths.WEB_ENV_DIR)
    return state


@pytest.fixture
def renewals(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """Replace the renewal with one that records its call and answers what a test says."""
    calls: list[dict[str, Any]] = []
    answer: dict[str, Any] = {"changed": True, "mode": "none", "restarted": False, "previous": "x"}

    def fake(
        *,
        restart: bool = False,
        dry_run: bool = False,
        runner: Any = None,
        fs: Any = None,
        on_step: Any = None,
        verbose: bool = False,
    ) -> console_packages.RenewalReport:
        calls.append({"restart": restart, "dry_run": dry_run})
        if on_step is not None:
            on_step("Installing the console's packages")
        changes = (
            (("fastapi", "0.115.11", "0.124.1"), ("starlette", "0.46.1", "0.50.0"))
            if answer["changed"]
            else ()
        )
        renewal = web_stack.Renewal(
            changed=bool(answer["changed"] and not dry_run),
            site=tmp_path / "web-env" / "python3.12-1",
            previous=answer["previous"],
            changes=changes,
        )
        return console_packages.RenewalReport(
            renewal, answer["mode"], restarted=bool(answer["restarted"])
        )

    monkeypatch.setattr(console_packages, "renew", fake)
    calls_answer: list[dict[str, Any]] = calls
    calls_answer.append({"answer": answer})
    return calls


def _answer(calls: list[dict[str, Any]]) -> dict[str, Any]:
    answer: dict[str, Any] = calls[0]["answer"]
    return answer


def _made(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [call for call in calls if "restart" in call]


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner()


class TestRenewing:
    def test_it_renews_and_says_what_changed_and_where_the_copy_is(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": False, "dry_run": False}]
        assert "fastapi 0.115.11 -> 0.124.1" in result.output
        assert "starlette 0.46.1 -> 0.50.0" in result.output
        assert "python3.12-1" in result.output

    def test_a_copy_that_is_already_the_newest_says_so(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        _answer(renewals)["changed"] = False

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert result.exit_code == 0, result.output
        assert "already the list this Noust carries" in result.output

    def test_a_console_that_runs_as_a_service_is_told_when_it_starts_using_it(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        _answer(renewals)["mode"] = "service"

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert "keeps using the previous packages until it restarts" in result.output
        assert "systemctl restart noust-web" in result.output

    def test_a_console_in_the_background_is_told_how_to_restart_it(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        _answer(renewals)["mode"] = "daemon"

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert "keeps using the previous packages until it restarts" in result.output
        # Without --daemon the command starts the console in the foreground and never returns,
        # which is what a console that had been started in the background must not be turned into.
        assert "noust web restart --daemon" in result.output

    def test_without_a_console_running_nothing_is_said_about_restarting(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert "restart" not in result.output.lower()

    def test_with_restart_the_console_is_restarted_and_says_it_runs_on_the_new_copy(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        _answer(renewals).update(mode="service", restarted=True)

        result = cli_runner.invoke(web.cli, ["install", "--renew", "--restart"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": True, "dry_run": False}]
        assert "restarted" in result.output
        assert "until it restarts" not in result.output

    def test_a_console_that_did_not_come_back_is_an_error_with_its_words(
        self, old_system: dict[str, Any], monkeypatch: pytest.MonkeyPatch, cli_runner: CliRunner
    ) -> None:
        def broken(**_: Any) -> None:
            raise ServiceError("put back", details="journalctl", output="it said no")

        monkeypatch.setattr(console_packages, "renew", broken)

        result = cli_runner.invoke(web.cli, ["install", "--renew", "--restart"])

        assert result.exit_code != 0
        assert isinstance(result.exception, ServiceError)

    def test_what_stops_a_renewal_comes_out_with_its_cause(
        self, old_system: dict[str, Any], monkeypatch: pytest.MonkeyPatch, cli_runner: CliRunner
    ) -> None:
        def refuse(**_: Any) -> None:
            raise DependencyError("pip failed", details="noust web install --renew again")

        monkeypatch.setattr(console_packages, "renew", refuse)

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert isinstance(result.exception, DependencyError)

    def test_a_rehearsal_changes_nothing_and_says_it(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--renew", "--dry-run"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": False, "dry_run": True}]
        assert "->" not in result.output


class TestWhereThereIsNothingToRenew:
    def test_a_system_that_is_enough_and_has_no_copy_has_nothing_to_renew(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        web_stack.remove_environment()
        old_system["versions"] = dict(UBUNTU_24_04)

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert result.exit_code == 0, result.output
        assert "nothing to renew" in result.output
        assert _made(renewals) == []

    def test_a_system_that_is_too_old_and_has_no_copy_gets_one(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        web_stack.remove_environment()

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": False, "dry_run": False}]

    def test_a_copy_left_where_the_system_now_suffices_is_still_renewed_if_asked(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        old_system["versions"] = dict(UBUNTU_24_04)

        result = cli_runner.invoke(web.cli, ["install", "--renew"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": False, "dry_run": False}]


class TestTheOptions:
    @pytest.mark.parametrize(
        "extra", [["--apt"], ["--pip"], ["--remove-environment"], ["--apt", "--pip"]]
    )
    def test_a_renewal_is_not_an_install_or_a_removal(
        self,
        old_system: dict[str, Any],
        renewals: list[dict[str, Any]],
        cli_runner: CliRunner,
        extra: list[str],
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--renew", *extra])

        assert result.exit_code == 2
        assert _made(renewals) == []

    def test_restart_belongs_to_a_renewal(
        self, old_system: dict[str, Any], renewals: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--restart"])

        assert result.exit_code == 2
        assert "--renew" in result.output
        assert _made(renewals) == []

    def test_the_command_an_update_of_noust_writes_is_accepted_as_written(
        self,
        old_system: dict[str, Any],
        renewals: list[dict[str, Any]],
        cli_runner: CliRunner,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The line a version writes into the unit of its own update is run by the next one: the
        # options it names are an interface between two versions and must keep parsing.
        result = cli_runner.invoke(
            root_cli,
            ["web", "install", "--renew", "--restart", "--reason", "noust-self-update"],
        )

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": True, "dry_run": False}]


class TestRunByTheUnitOfAnUpdate:
    """``$SERVICE_RESULT`` is what systemd gives a command that runs after the unit's own."""

    def test_after_an_update_that_did_not_end_well_nothing_is_renewed(
        self,
        old_system: dict[str, Any],
        renewals: list[dict[str, Any]],
        cli_runner: CliRunner,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SERVICE_RESULT", "exit-code")

        result = cli_runner.invoke(web.cli, ["install", "--renew", "--restart"])

        assert result.exit_code == 0, result.output
        assert "did not end well (exit-code)" in result.output
        assert _made(renewals) == []

    def test_after_one_that_did_it_is_renewed(
        self,
        old_system: dict[str, Any],
        renewals: list[dict[str, Any]],
        cli_runner: CliRunner,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SERVICE_RESULT", "success")

        result = cli_runner.invoke(web.cli, ["install", "--renew", "--restart"])

        assert result.exit_code == 0, result.output
        assert _made(renewals) == [{"restart": True, "dry_run": False}]
