# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An update of Noust renews the console's own packages by the way it already uses the network.

The console, the fleet and the command update Noust through ``SelfUpdate``, in a transient unit.
That unit runs, after the installation and whatever way it ended, ``noust web install --renew``:
systemd runs it itself (``ExecStopPost``), so it also runs when the installation restarted the
console that asked, which is what the package of a distribution does. The line a version writes is
run by the next one, so what it names is an interface between two versions. Nothing here renews at
night or on a timer of its own, and the package's own scripts still download nothing.
"""

from __future__ import annotations

import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from noust.cli.app import cli as root_cli
from noust.core import paths, web_stack
from noust.core.fs import RealFileSystem
from noust.core.runner import FakeRunner
from noust.managers import console_packages
from noust.managers.self_update import SelfUpdate
from noust.managers.upgrade_preflight import PreflightReport
from tests.support.web_stacks import (
    DEBIAN_12,
    DEBIAN_13,
    make_ready_copy,
    pretend_system,
    use_lists,
)

PYTHON = "/usr/bin/python3"


def manager(
    tmp_path: Path,
    runner: FakeRunner,
    *,
    method: str = "apt",
    systemd: bool = True,
    renewal: Any = None,
) -> SelfUpdate:
    return SelfUpdate(
        runner=runner,
        fs=RealFileSystem(),
        record_path=tmp_path / "self-update.json",
        sleep=lambda seconds: None,
        method=method,
        container=False,
        systemd=systemd,
        version="3.1.0",
        process_started=0.0,
        preflight=lambda method, names: PreflightReport(),
        renewal=renewal,
    )


def renewal_with_a_copy(restart: bool) -> tuple[str, ...]:
    flags = ["--renew", *(["--restart"] if restart else [])]
    return (PYTHON, "-m", "noust", "web", "install", *flags, "--reason", "noust-self-update")


def unit_argv(runner: FakeRunner) -> tuple[str, ...]:
    return next(call for call in runner.calls if call[0] == "systemd-run")


def property_of(argv: tuple[str, ...], name: str) -> str | None:
    prefix = f"--property={name}="
    found = [item[len(prefix) :] for item in argv[: argv.index("--")] if item.startswith(prefix)]
    return found[0] if found else None


class TestTheUnitThatUpdates:
    def test_after_a_package_that_restarts_the_console_the_renewal_restarts_it_again_on_the_new_packages(
        self, tmp_path: Path
    ) -> None:
        runner = FakeRunner()

        manager(tmp_path, runner, method="apt", renewal=renewal_with_a_copy).start()

        value = property_of(unit_argv(runner), "ExecStopPost")
        assert value == (
            f"-{PYTHON} -m noust web install --renew --restart --reason noust-self-update"
        )

    def test_the_dash_means_a_failed_renewal_cannot_turn_the_update_into_a_failure(
        self, tmp_path: Path
    ) -> None:
        runner = FakeRunner()

        manager(tmp_path, runner, renewal=renewal_with_a_copy).start()

        assert property_of(unit_argv(runner), "ExecStopPost").startswith("-/")  # type: ignore[union-attr]

    @pytest.mark.parametrize("method", ["pip", "pipx"])
    def test_where_the_install_does_not_restart_the_console_the_renewal_does_not_either(
        self, tmp_path: Path, method: str
    ) -> None:
        # The restart comes after the unit ends (follow schedules it), so it finds the new
        # copy live: restarting here too would be a second one for nothing.
        runner = FakeRunner()

        manager(tmp_path, runner, method=method, renewal=renewal_with_a_copy).start()

        value = property_of(unit_argv(runner), "ExecStopPost")
        assert value is not None
        assert "--restart" not in value
        assert "--renew" in value

    def test_systemd_waits_for_it_as_long_as_a_pip_and_a_trial_may_take(
        self, tmp_path: Path
    ) -> None:
        runner = FakeRunner()

        manager(tmp_path, runner, renewal=renewal_with_a_copy).start()

        wait = int(property_of(unit_argv(runner), "TimeoutStopSec"))  # type: ignore[arg-type]
        assert wait >= web_stack.INSTALL_TIMEOUT + web_stack.PROBE_TIMEOUT
        assert wait == console_packages.RENEW_TIMEOUT

    def test_a_server_with_no_copy_has_the_update_it_always_had(self, tmp_path: Path) -> None:
        runner = FakeRunner()

        manager(tmp_path, runner, renewal=lambda restart: None).start()

        argv = unit_argv(runner)
        assert property_of(argv, "ExecStopPost") is None
        assert property_of(argv, "TimeoutStopSec") is None

    def test_a_path_systemd_would_expand_is_not_put_in_a_line_it_reads(
        self, tmp_path: Path
    ) -> None:
        # %, $, ;, quotes and spaces mean something in an Exec line: nothing a path or a
        # variable holds is allowed to turn into a second command.
        runner = FakeRunner()

        def odd(restart: bool) -> tuple[str, ...]:
            return ("/opt/my python/bin/python3;rm", "-m", "noust", "web", "install", "--renew")

        lines: list[str] = []
        manager(tmp_path, runner, renewal=odd).start(on_line=lines.append)

        assert property_of(unit_argv(runner), "ExecStopPost") is None
        assert any("not renewed" in line for line in lines)

    def test_the_line_the_unit_writes_is_one_the_next_version_still_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        runner = FakeRunner()
        manager(tmp_path, runner, renewal=renewal_with_a_copy).start()
        line = shlex.split(property_of(unit_argv(runner), "ExecStopPost").lstrip("-"))  # type: ignore[union-attr]
        asked: list[dict[str, Any]] = []

        def renewed(**kwargs: Any) -> console_packages.RenewalReport:
            asked.append(kwargs)
            return console_packages.RenewalReport(
                web_stack.Renewal(changed=False, site=tmp_path), "none"
            )

        monkeypatch.setattr(console_packages, "renew", renewed)
        monkeypatch.setattr(web_stack, "environment_state", lambda: _ready(tmp_path))

        arguments = line[line.index("noust") + 1 :]
        result = CliRunner().invoke(root_cli, arguments)

        assert result.exit_code == 0, result.output
        assert asked and asked[0]["restart"] is True


def _ready(tmp_path: Path) -> web_stack.EnvironmentReport:
    return web_stack.EnvironmentReport("ready", tmp_path, tmp_path)


class TestWhereNothingRestartsTheConsole:
    """No systemd: the process that asks runs the install, and the renewal after it."""

    def test_the_renewal_runs_after_an_install_that_worked(self, tmp_path: Path) -> None:
        runner = FakeRunner()

        record = manager(
            tmp_path, runner, method="pip", systemd=False, renewal=renewal_with_a_copy
        ).start()

        assert record.status == "succeeded"
        assert runner.calls[-1] == renewal_with_a_copy(False)
        assert "--restart" not in runner.calls[-1]

    def test_it_does_not_run_after_an_install_that_failed(self, tmp_path: Path) -> None:
        runner = FakeRunner().script([sys.executable, "-m", "pip"], exit_code=1)

        record = manager(
            tmp_path, runner, method="pip", systemd=False, renewal=renewal_with_a_copy
        ).start()

        assert record.status == "failed"
        assert renewal_with_a_copy(False) not in runner.calls

    def test_a_renewal_that_fails_is_said_and_does_not_undo_the_update(
        self, tmp_path: Path
    ) -> None:
        runner = FakeRunner().script(["/usr/bin/python3", "-m", "noust"], exit_code=1)
        lines: list[str] = []

        record = manager(
            tmp_path, runner, method="pip", systemd=False, renewal=renewal_with_a_copy
        ).start(on_line=lines.append)

        assert record.status == "succeeded"
        assert any("noust web install --renew" in line for line in lines)

    def test_a_server_with_no_copy_runs_only_the_install(self, tmp_path: Path) -> None:
        runner = FakeRunner()

        manager(tmp_path, runner, method="pip", systemd=False, renewal=lambda r: None).start()

        assert len(runner.calls) == 1


class TestWhichServersRenew:
    @pytest.fixture
    def old_system(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
        monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "web-env")
        use_lists(monkeypatch, tmp_path)
        monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
        return pretend_system(monkeypatch, DEBIAN_12)

    def test_a_server_with_no_copy_does_not_get_one_from_an_update(
        self, old_system: dict[str, Any]
    ) -> None:
        assert console_packages.update_renewal(restart=True) is None

    def test_a_copy_the_console_runs_on_is_renewed_with_the_interpreter_that_updates(
        self, old_system: dict[str, Any]
    ) -> None:
        make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        assert console_packages.update_renewal(restart=True) == (
            sys.executable,
            "-m",
            "noust",
            "web",
            "install",
            "--renew",
            "--restart",
            "--reason",
            "noust-self-update",
        )
        assert "--restart" not in console_packages.update_renewal(restart=False)  # type: ignore[operator]

    def test_a_copy_left_where_the_system_now_suffices_is_not_renewed(
        self, old_system: dict[str, Any]
    ) -> None:
        make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)
        old_system["versions"] = dict(DEBIAN_13)

        assert console_packages.update_renewal(restart=True) is None
