# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust setup init`` installs the certbot plugin of the web server beside certbot (item 204).

Certbot without the nginx or the Apache plugin cannot prove a name through the web server that
already answers on port 80, and Noust fell back to webroot with a warning at every issuance. The
plugin used to be installed only together with a certbot Noust installed itself, so a server that
already had certbot (from the distribution, or by hand) never got it. What is pinned: the plugin of
the web server in use, named by the package table of the family and nothing else, is installed
whether certbot was there or not; a family without the package, or an install that fails, never
fails the setup; and issuing still never lets certbot edit a site.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.cli.commands import setup as setup_cmd
from noust.core.logger import Logger
from noust.core.runner import DryRunRunner, FakeRunner, set_runner
from noust.core.store import NoustStore
from noust.managers.cert_manager import CertManager
from tests.support.cli_setup import (  # noqa: F401
    Wasm,
    _empty_summary,
    prepared,
    wasm,
)

# A fixture imported from the support module is found by pytest in this module's namespace.
# ruff: noqa: F811

WITH_NGINX = "Plugins:\n* nginx\nDescription: Nginx Web Server plugin\n"
WITHOUT = "Plugins:\n* standalone\n* webroot\n"


def installs(runner: FakeRunner) -> list[tuple[str, ...]]:
    """What the package manager was asked to install, one call per entry."""
    return [call for call in runner.calls if call[:3] in {("apt-get", "install", "-y")}]


class _Quiet(Logger):
    """A logger that keeps what it says, for the helper tests that call the steps directly."""

    def __init__(self) -> None:
        super().__init__(stream=open("/dev/null", "w"))
        self.said: list[str] = []

    def _write(self, message: str, newline: bool = True) -> None:
        self.said.append(message)


def debian() -> Any:
    return next(pm for pm in setup_cmd.PACKAGE_MANAGERS if pm.program == "apt-get")


class TestWhenCertbotIsAlreadyThere:
    def test_the_plugin_of_the_web_server_is_installed_and_certbot_is_left_alone(
        self, wasm: Wasm, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].update({"apt-get", "certbot"})
        runner.script(["certbot", "plugins"], stdout=WITHOUT)

        result = wasm("setup", "init", "--yes")

        assert result.exit_code == 0, result.output
        assert ("apt-get", "install", "-y", "python3-certbot-nginx") in runner.calls
        assert not any("certbot" in call[3:] for call in installs(runner) if len(call) == 4)

    def test_a_plugin_that_is_there_is_not_installed_again(
        self, wasm: Wasm, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].update({"apt-get", "certbot"})
        runner.script(["certbot", "plugins"], stdout=WITH_NGINX)

        result = wasm("setup", "init", "--yes")

        assert result.exit_code == 0, result.output
        assert not any("certbot" in word for call in installs(runner) for word in call)

    def test_apache_gets_its_own_plugin(self, runner: FakeRunner, prepared: dict[str, Any]) -> None:
        prepared["installed"].update({"apt-get", "certbot"})
        runner.script(["certbot", "plugins"], stdout=WITH_NGINX)
        logger = _Quiet()

        failures = setup_cmd._install_dependencies(
            logger, debian(), {"webserver_choice": "apache", "install_certbot": False}
        )

        assert failures == []
        assert ("apt-get", "install", "-y", "python3-certbot-apache") in runner.calls

    def test_each_family_uses_the_name_its_table_gives(
        self, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].add("certbot")
        runner.script(["certbot", "plugins"], stdout=WITHOUT)
        for manager in setup_cmd.PACKAGE_MANAGERS:
            runner.calls.clear()

            setup_cmd._install_dependencies(
                _Quiet(), manager, {"webserver_choice": "nginx", "install_certbot": False}
            )

            package = manager.packages["certbot-nginx"]
            assert (*manager.install, package) in runner.calls, manager.program


class TestWhenCertbotIsInstalledHere:
    def test_certbot_and_the_plugin_go_in_two_steps_so_that_the_plugin_cannot_fail_the_first(
        self, wasm: Wasm, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].add("apt-get")

        result = wasm("setup", "init", "--yes")

        assert result.exit_code == 0, result.output
        calls = installs(runner)
        assert ("apt-get", "install", "-y", "certbot") in calls
        assert ("apt-get", "install", "-y", "python3-certbot-nginx") in calls
        assert calls.index(("apt-get", "install", "-y", "certbot")) < calls.index(
            ("apt-get", "install", "-y", "python3-certbot-nginx")
        )

    def test_certbot_failing_is_still_a_failed_setup(
        self, wasm: Wasm, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].add("apt-get")
        runner.script(
            ["apt-get", "install", "-y", "certbot"], stderr="E: no such package", exit_code=100
        )

        result = wasm("setup", "init", "--yes")

        assert result.exit_code == 1
        assert "Certbot" in result.output
        # With no certbot there is nothing a plugin could be for.
        assert ("apt-get", "install", "-y", "python3-certbot-nginx") not in runner.calls


class TestWhatDoesNotStopTheSetup:
    def test_a_family_that_does_not_package_it_continues_and_says_how(
        self, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].add("certbot")
        runner.script(["certbot", "plugins"], stdout=WITHOUT)
        bare = setup_cmd.PackageManager(
            program="apt-get",
            refresh=("apt-get", "update"),
            install=("apt-get", "install", "-y"),
            packages={"certbot": "certbot"},
            services={},
        )
        logger = _Quiet()

        failures = setup_cmd._install_dependencies(
            logger, bare, {"webserver_choice": "nginx", "install_certbot": False}
        )

        assert failures == []
        said = "\n".join(logger.said)
        assert "nginx plugin" in said and "webroot" in said
        assert not any(call[:3] == ("apt-get", "install", "-y") for call in runner.calls)

    def test_an_install_that_fails_is_a_warning_and_the_setup_goes_on(
        self, wasm: Wasm, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].update({"apt-get", "certbot"})
        runner.script(["certbot", "plugins"], stdout=WITHOUT)
        runner.script(
            ["apt-get", "install", "-y", "python3-certbot-nginx"],
            stderr="E: Unable to locate package python3-certbot-nginx",
            exit_code=100,
        )

        result = wasm("setup", "init", "--yes")

        assert result.exit_code == 0, result.output
        assert "Unable to locate package python3-certbot-nginx" in result.output
        assert "webroot" in result.output
        assert "Setup complete" in result.output

    def test_a_rehearsal_looks_and_installs_nothing(
        self, runner: FakeRunner, prepared: dict[str, Any]
    ) -> None:
        prepared["installed"].update({"apt-get", "certbot"})
        runner.script(["certbot", "plugins"], stdout=WITHOUT)
        rehearsal = DryRunRunner(runner)
        set_runner(rehearsal)
        try:
            failures = setup_cmd._install_dependencies(
                _Quiet(), debian(), {"webserver_choice": "nginx", "install_certbot": False}
            )
        finally:
            set_runner(runner)

        assert failures == []
        # What a real run would do is told; what only looks (the list of plugins) is asked.
        assert ("apt-get", "install", "-y", "python3-certbot-nginx") in rehearsal.skipped
        assert ("certbot", "plugins") in runner.calls
        assert installs(runner) == []


class TestIssuingStillNeverEditsASite:
    @pytest.fixture
    def certs(self, runner: FakeRunner, tmp_path: Path) -> Any:
        NoustStore.reset_instance()
        NoustStore(tmp_path / "noust.db")
        manager = CertManager()
        manager.LETSENCRYPT_DIR = tmp_path / "letsencrypt"
        manager.LIVE_DIR = manager.LETSENCRYPT_DIR / "live"
        manager.config = SimpleNamespace(ssl_email="")  # type: ignore[assignment]
        runner.script(["certbot", "plugins"], stdout=WITH_NGINX)
        yield manager
        NoustStore.reset_instance()

    def test_with_the_plugin_the_order_is_certonly_and_never_an_installer(
        self, certs: Any, runner: FakeRunner
    ) -> None:
        certs.obtain("shop.example.com", nginx=True)

        (command,) = [call for call in runner.calls if call[:2] == ("certbot", "certonly")]
        assert "--nginx" in command
        assert "--installer" not in command and "--redirect" not in command
        assert "run" not in command and "install" not in command
