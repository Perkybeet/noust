# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust web install``, ``enable`` and ``start`` on a system whose own web packages are too old.

Debian 12 and Ubuntu 22.04 install Noust from their archive and get a console that answers 422 on
every route or restarts in a loop; the command that was meant to repair it answered "All web
dependencies are already installed" because the module imported. These tests run the commands
over the real stacks of those releases: what they say, what they run, and that the Python of the
system is never written to.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from noust.cli.commands import web
from noust.core import paths, web_gate, web_stack
from noust.core.exceptions import DependencyError, ServiceError
from noust.core.logger import Logger
from noust.core.runner import FakeRunner
from noust.managers import console_service
from tests.support.console_patch_support import patch_console
from tests.support.web_stacks import (
    DEBIAN_12,
    DEBIAN_13,
    UBUNTU_24_04,
    make_ready_copy,
    pretend_system,
    use_lists,
    write_list,
)


@pytest.fixture
def old_system(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """A Debian 12 server: the console's packages are there, and too old."""
    monkeypatch.setattr(paths, "WEB_ENV_DIR", tmp_path / "web-env")
    use_lists(monkeypatch, tmp_path)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    # The suite itself runs in a virtual environment; a server's Noust runs in the system's Python.
    monkeypatch.setattr(web_stack, "in_virtualenv", lambda: False)
    return pretend_system(monkeypatch, DEBIAN_12)


@pytest.fixture
def built(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    """Replace the making of the copy with one that leaves what pip would, and record the call."""
    calls: list[dict[str, Any]] = []

    def fake(
        *, runner: Any = None, fs: Any = None, dry_run: bool = False, on_step: Any = None
    ) -> web_stack.EnvironmentReport:
        calls.append({"dry_run": dry_run})
        if on_step is not None:
            on_step(f"Installing the console's packages into {paths.WEB_ENV_DIR}")
        if not dry_run:
            make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)
        return web_stack.environment_state()

    monkeypatch.setattr(web_stack, "build_environment", fake)
    return calls


@pytest.fixture
def cli_runner() -> CliRunner:
    return CliRunner()


class TestTheDecisionEveryCommandReads:
    def test_debian_12_is_not_enough_and_the_packages_that_fall_short_are_named(
        self, old_system: dict[str, Any]
    ) -> None:
        ok, apt_packages, pip_requirements = console_service._check_dependencies()

        assert ok is False
        assert apt_packages[0] == "python3-fastapi"
        assert "fastapi>=0.109.0,<1" in pip_requirements

    def test_ubuntu_24_04_is_enough(
        self, old_system: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        old_system["versions"] = dict(UBUNTU_24_04)

        assert console_service._check_dependencies() == (True, [], [])

    def test_the_copy_is_used_where_the_system_is_not_enough(
        self, old_system: dict[str, Any], tmp_path: Path
    ) -> None:
        site = make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        assert console_service._check_dependencies() == (True, [], [])
        assert sys.path[0] == str(site)

    def test_starting_says_what_is_too_old_and_the_command_that_mends_it(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["start"])

        assert result.exit_code == 1
        assert "fastapi 0.92.0 (0.101.0 or later is needed)" in result.output
        assert "noust web install" in result.output

    def test_a_service_that_cannot_be_enabled_says_the_same(
        self, old_system: dict[str, Any]
    ) -> None:
        with pytest.raises(ServiceError) as raised:
            console_service.enable_loopback_service(8080, False)

        assert "cannot run it" in raised.value.message
        assert "fastapi 0.92.0" in raised.value.message
        assert "noust web install" in raised.value.details

    def test_before_starting_the_copy_is_put_in_front_so_the_service_runs_on_it(
        self, old_system: dict[str, Any]
    ) -> None:
        site = make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        assert console_service._dependencies_ready(Logger(), False, dry_run=True) is True
        assert sys.path[0] == str(site)


class TestWhatIsSaidWhenThereIsNoStack:
    """
    The words of a console that cannot start. On Debian 12 the first run of 4.4 on the console a
    4.3 left said "Or install the packages yourself: sudo apt install python3-fastapi ...", which
    installs what is already installed and is too old.
    """

    def test_a_system_whose_packages_are_too_old_is_not_told_to_install_them_again(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["start"])

        assert result.exit_code == 1
        assert "noust web install" in result.output
        assert "copy of its own" in result.output
        assert "apt install" not in result.output
        assert "pip install" not in result.output
        # They are installed: only what falls short is said, and not as missing.
        assert "Missing packages" not in result.output

    def test_the_token_command_says_the_same(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["token"])

        assert result.exit_code == 1
        assert "fastapi 0.92.0 (0.101.0 or later is needed)" in result.output
        assert "copy of its own" in result.output
        assert "apt install" not in result.output

    def test_packages_that_are_not_installed_keep_their_instructions(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        old_system["versions"].update({"fastapi": None, "starlette": None, "uvicorn": None})

        result = cli_runner.invoke(web.cli, ["start"])

        assert result.exit_code == 1
        assert "Missing packages: python3-fastapi" in result.output
        assert "noust web install" in result.output
        assert "apt install" in result.output


class TestInstall:
    def test_pip_does_not_say_everything_is_installed_when_it_is_too_old(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        cli_runner: CliRunner,
        runner: FakeRunner,
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--pip"])

        assert result.exit_code == 0, result.output
        assert "already installed" not in result.output
        assert built == [{"dry_run": False}]
        assert str(paths.WEB_ENV_DIR) in result.output
        # The system's Python is never written to: no pip of ours runs against it.
        assert runner.calls == []

    def test_without_a_choice_and_without_a_terminal_it_is_the_copy_too(
        self, old_system: dict[str, Any], built: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install"])

        assert result.exit_code == 0, result.output
        assert built == [{"dry_run": False}]

    def test_apt_is_tried_for_what_falls_short_and_then_the_copy_is_made(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        cli_runner: CliRunner,
        runner: FakeRunner,
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--apt"])

        assert result.exit_code == 0, result.output
        assert runner.calls[0][:3] == ("apt-get", "install", "-y")
        assert runner.calls[0][3:] == ("python3-fastapi", "python3-starlette", "python3-uvicorn")
        # The archive's packages are the ones that are too old: it says so and goes on.
        assert built == [{"dry_run": False}]
        assert "its own copy" in result.output

    def test_a_console_that_is_a_service_is_told_to_restart_the_service(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        cli_runner: CliRunner,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        unit_file = tmp_path / "noust-web.service"
        unit_file.write_text("[Service]\n")
        patch_console(monkeypatch, "_service_unit_path", lambda: unit_file)

        result = cli_runner.invoke(web.cli, ["install"])

        assert result.exit_code == 0, result.output
        # A start in the foreground would meet the service on its port.
        assert "systemctl reset-failed noust-web" in result.output
        assert "systemctl restart noust-web" in result.output
        assert "noust web start" not in result.output

    def test_without_a_service_it_says_how_to_start_the_console(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        cli_runner: CliRunner,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        patch_console(monkeypatch, "_service_unit_path", lambda: tmp_path / "absent.service")

        result = cli_runner.invoke(web.cli, ["install"])

        assert "noust web start" in result.output

    def test_a_system_that_is_enough_installs_nothing(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        cli_runner: CliRunner,
        runner: FakeRunner,
    ) -> None:
        old_system["versions"] = dict(UBUNTU_24_04)

        result = cli_runner.invoke(web.cli, ["install", "--pip"])

        assert result.exit_code == 0
        assert "already installed" in result.output
        assert built == [] and runner.calls == []

    def test_a_copy_that_is_ready_is_not_made_again(
        self, old_system: dict[str, Any], built: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        result = cli_runner.invoke(web.cli, ["install", "--pip"])

        assert result.exit_code == 0
        assert "own copy" in result.output
        assert built == []

    def test_a_rehearsal_makes_nothing(
        self, old_system: dict[str, Any], built: list[dict[str, Any]], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--pip", "--dry-run"])

        assert result.exit_code == 0, result.output
        assert built == [{"dry_run": True}]
        assert not paths.WEB_ENV_DIR.exists()

    def test_what_stops_it_comes_out_with_its_cause_and_the_command(
        self,
        old_system: dict[str, Any],
        monkeypatch: pytest.MonkeyPatch,
        cli_runner: CliRunner,
    ) -> None:
        def refuse(**_: Any) -> None:
            raise DependencyError("pip is not available", details="apt install python3-pip")

        monkeypatch.setattr(web_stack, "build_environment", refuse)

        result = cli_runner.invoke(web.cli, ["install", "--pip"])

        assert result.exit_code != 0
        assert isinstance(result.exception, DependencyError)
        assert "apt install python3-pip" in result.exception.details

    def test_inside_a_virtualenv_the_packages_go_into_it_and_never_into_the_users_site(
        self,
        old_system: dict[str, Any],
        built: list[dict[str, Any]],
        monkeypatch: pytest.MonkeyPatch,
        cli_runner: CliRunner,
        runner: FakeRunner,
    ) -> None:
        monkeypatch.setattr(web_stack, "in_virtualenv", lambda: True)
        listed = write_list(DEBIAN_13)

        cli_runner.invoke(web.cli, ["install", "--pip"])

        assert built == []
        assert runner.calls[0][:4] == (sys.executable, "-m", "pip", "install")
        assert "--user" not in runner.calls[0]
        assert "--break-system-packages" not in runner.calls[0]
        assert "--target" not in runner.calls[0]
        # The same list, by hash and as wheels only, as Noust's own copy is made from.
        assert "--require-hashes" in runner.calls[0]
        assert runner.calls[0][runner.calls[0].index("--only-binary") + 1] == ":all:"
        assert runner.calls[0][runner.calls[0].index("--requirement") + 1] == str(listed)
        assert "fastapi>=0.109.0,<1" not in runner.calls[0]


class TestRemoving:
    def test_the_copy_is_removed_and_nothing_else(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        result = cli_runner.invoke(web.cli, ["install", "--remove-environment"])

        assert result.exit_code == 0, result.output
        assert not paths.WEB_ENV_DIR.exists()
        assert "removed" in result.output

    def test_with_none_it_says_so(self, old_system: dict[str, Any], cli_runner: CliRunner) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--remove-environment"])

        assert result.exit_code == 0
        assert "no copy" in result.output

    def test_a_directory_noust_did_not_make_is_left_alone(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        paths.WEB_ENV_DIR.mkdir()
        (paths.WEB_ENV_DIR / "mine").write_text("x")

        result = cli_runner.invoke(web.cli, ["install", "--remove-environment"])

        assert result.exit_code != 0
        assert isinstance(result.exception, DependencyError)
        assert (paths.WEB_ENV_DIR / "mine").exists()

    def test_it_is_not_a_way_to_install(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        result = cli_runner.invoke(web.cli, ["install", "--remove-environment", "--pip"])

        assert result.exit_code == 2
        assert "not both" in result.output

    def test_a_rehearsal_removes_nothing(
        self, old_system: dict[str, Any], cli_runner: CliRunner
    ) -> None:
        make_ready_copy(paths.WEB_ENV_DIR, DEBIAN_13)

        result = cli_runner.invoke(web.cli, ["install", "--remove-environment", "--dry-run"])

        assert result.exit_code == 0
        assert paths.WEB_ENV_DIR.exists()
        assert "would remove" in result.output


def test_the_old_user_install_is_gone(old_system: dict[str, Any]) -> None:
    # `--user --break-system-packages` wrote into the Python of the system, which a console that
    # must be the same on every server cannot do and which PEP 668 refuses on the releases that
    # have this problem.
    source = Path(console_service.__file__).read_text(encoding="utf-8")

    assert "--break-system-packages" not in source
    assert '"--user"' not in source


class TestTheCommandsThatReadTheCredentialStore:
    """``noust token``, ``noust user`` and the rest import the web layer from the shell."""

    def test_an_import_that_fails_on_a_stack_too_old_names_what_falls_short(
        self, old_system: dict[str, Any]
    ) -> None:
        error = web_gate.missing_dependency(ImportError("cannot import name 'Annotated'"))

        assert error.coded is not None and error.coded.code == "web_stack.cannot_run"
        assert "fastapi 0.92.0" in error.message
        assert "noust web install" in error.details

    def test_an_import_that_fails_on_a_stack_that_suffices_keeps_pythons_own_words(
        self, old_system: dict[str, Any]
    ) -> None:
        old_system["versions"] = dict(UBUNTU_24_04)

        error = web_gate.missing_dependency(ImportError("No module named 'itsdangerous'"))

        assert "No module named 'itsdangerous'" in error.details
        assert error.coded is None
