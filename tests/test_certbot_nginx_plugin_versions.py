# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The nginx plugin of an old certbot is not used beside the table of names Noust sets (items 203, 204).

Before certbot 1.24 the plugin looked for ``server_names_hash_bucket_size`` only in ``nginx.conf``
itself, so beside the file ``noust setup init`` writes (which http includes) it added a second
setting for the length of the challenge and nginx refused to reload: the order failed. Ubuntu 22.04
packages certbot 1.21. Issuing then goes through webroot, as it did before the plugin was
installed by the setup, and the setup does not install a plugin that would clash.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.cli.commands import setup as setup_cmd
from noust.core.certbot_versions import nginx_plugin_clashes, version_of
from noust.core.logger import Logger
from noust.core.runner import FakeRunner, set_runner
from noust.core.store import NoustStore
from noust.managers import nginx_hash_bucket as hash_bucket
from noust.managers.cert_manager import CertManager
from noust.managers.nginx_hash_bucket import HashBucket
from noust.managers.nginx_manager import NginxManager
from noust.managers.webserver import NGINX_BACKEND
from tests.support.nginx_tree import SimulatedNginx

LISTING = "Plugins:\n* nginx\n* apache\n* webroot\n"


class Said(Logger):
    def __init__(self) -> None:
        super().__init__(stream=open("/dev/null", "w"))
        self.said: list[str] = []

    def _write(self, message: str, newline: bool = True) -> None:
        self.said.append(message)


@pytest.mark.parametrize(
    ("version", "clashes"),
    [
        ("1.12.0", True),
        ("1.21.0", True),
        ("1.23.0", True),
        ("1.24.0", False),
        ("1.32.0", False),
        ("2.9.0", False),
        ("4.0.0", False),
        (None, False),
        ("", False),
        ("unreadable", False),
    ],
)
def test_the_version_that_clashes(version: str | None, clashes: bool) -> None:
    assert nginx_plugin_clashes(version) is clashes


@pytest.fixture
def table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimulatedNginx:
    """An nginx whose files are real and in which Noust has set the table, as the setup does."""
    simulated = SimulatedNginx(tmp_path / "etc-nginx")
    set_runner(simulated)
    web = NginxManager(
        backend=replace(
            NGINX_BACKEND,
            sites_available=simulated.root / "sites-available",
            sites_enabled=simulated.root / "sites-enabled",
        )
    )
    monkeypatch.setattr(hash_bucket, "server_manager", lambda: web)
    simulated.web = web  # type: ignore[attr-defined]
    yield simulated
    set_runner(None)


@pytest.fixture
def certs(table: SimulatedNginx, tmp_path: Path) -> Any:
    NoustStore.reset_instance()
    NoustStore(tmp_path / "noust.db")
    manager = CertManager()
    manager.config = SimpleNamespace(ssl_email="")  # type: ignore[assignment]
    table.script(["certbot", "plugins"], stdout=LISTING)
    yield manager
    NoustStore.reset_instance()


def set_the_table(table: SimulatedNginx) -> None:
    """What ``noust setup init`` does, through the code that does it."""
    outcome = HashBucket(table.web).ensure()  # type: ignore[attr-defined]
    assert outcome.action == "written"


def method_of(certs: Any, **given: Any) -> list[str]:
    command = certs._build_issue_command(
        ["shop.example.com"],
        email=None,
        webroot=None,
        standalone=False,
        nginx=given.get("nginx", False),
        apache=given.get("apache", False),
        expand=False,
        dry_run=False,
    )
    return [
        word for word in command if word in {"--nginx", "--apache", "--webroot", "--standalone"}
    ]


@pytest.mark.parametrize(
    ("output", "version"),
    [
        ("certbot 1.21.0\n", "1.21.0"),
        ("certbot 2.9.0\n\n", "2.9.0"),
        ("/usr/bin/certbot: error\n", None),
        ("", None),
    ],
)
def test_the_version_line(output: str, version: str | None) -> None:
    assert version_of(output) == version


class TestIssuing:
    def test_an_old_certbot_beside_the_file_noust_wrote_proves_the_name_through_webroot(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 1.21.0\n")
        warned: list[str] = []
        certs.logger.warning = warned.append

        assert method_of(certs) == ["--webroot"]
        assert any("1.21.0" in line and "webroot" in line for line in warned)
        # The sentence must not tell the operator to install what is installed.
        assert not any("Install it with" in line for line in warned)

    def test_the_reason_is_said_once_for_the_whole_order(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 1.21.0\n")
        warned: list[str] = []
        certs.logger.warning = warned.append

        method_of(certs)
        method_of(certs)

        assert len(warned) == 1
        assert sum(1 for call in table.calls if call[:2] == ("certbot", "--version")) == 1

    def test_asking_for_the_plugin_by_name_is_not_a_way_round_it(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 1.21.0\n")

        assert method_of(certs, nginx=True) == ["--webroot"]

    def test_an_old_certbot_where_noust_set_nothing_keeps_the_plugin_it_always_used(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        # No file of ours, so nothing for the plugin to add a second one beside.
        table.script(["certbot", "--version"], stdout="certbot 1.21.0\n")

        assert method_of(certs) == ["--nginx"]

    def test_a_certbot_that_reads_included_files_uses_the_plugin(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 2.9.0\n")

        assert method_of(certs) == ["--nginx"]

    def test_the_first_certbot_that_reads_them_is_1_24(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 1.24.0\n")

        assert method_of(certs) == ["--nginx"]

    def test_a_version_that_cannot_be_read_changes_nothing(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)

        assert method_of(certs) == ["--nginx"]

    def test_apache_has_no_such_setting_and_keeps_its_plugin(
        self, certs: Any, table: SimulatedNginx
    ) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 1.21.0\n")

        assert method_of(certs, apache=True) == ["--apache"]

    def test_the_order_stays_certonly(self, certs: Any, table: SimulatedNginx) -> None:
        set_the_table(table)
        table.script(["certbot", "--version"], stdout="certbot 2.9.0\n")

        command = certs._build_issue_command(
            ["shop.example.com"],
            email=None,
            webroot=None,
            standalone=False,
            nginx=True,
            apache=False,
            expand=False,
            dry_run=False,
        )

        assert command[:2] == ["certbot", "certonly"]


class TestTheSetup:
    @pytest.fixture(autouse=True)
    def certbot_is_there(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(setup_cmd, "command_exists", lambda program: program == "certbot")

    def manager(self) -> Any:
        return next(pm for pm in setup_cmd.PACKAGE_MANAGERS if pm.program == "apt-get")

    def test_the_plugin_that_would_clash_is_not_installed_and_the_setup_says_why(
        self, runner: FakeRunner
    ) -> None:
        runner.script(["certbot", "--version"], stdout="certbot 1.21.0\n")
        logger = Said()

        setup_cmd._install_certbot_plugin(logger, self.manager(), "nginx", look=True)

        assert not any(call[:2] == ("apt-get", "install") for call in runner.calls)
        assert any("1.21.0" in line and "webroot" in line for line in logger.said)

    def test_a_certbot_installed_in_this_run_is_asked_too(self, runner: FakeRunner) -> None:
        runner.script(["certbot", "--version"], stdout="certbot 1.21.0\n")

        setup_cmd._install_certbot_plugin(Said(), self.manager(), "nginx", look=False)

        assert not any(call[:2] == ("apt-get", "install") for call in runner.calls)

    def test_a_rehearsal_that_installed_no_certbot_reads_no_version(
        self, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(setup_cmd, "command_exists", lambda program: False)

        setup_cmd._install_certbot_plugin(Said(), self.manager(), "nginx", look=False)

        assert not any(call[:2] == ("certbot", "--version") for call in runner.calls)

    def test_a_newer_certbot_gets_its_plugin(self, runner: FakeRunner) -> None:
        runner.script(["certbot", "--version"], stdout="certbot 2.9.0\n")
        runner.script(["certbot", "plugins"], stdout="Plugins:\n* webroot\n")

        setup_cmd._install_certbot_plugin(Said(), self.manager(), "nginx", look=True)

        assert ("apt-get", "install", "-y", "python3-certbot-nginx") in runner.calls

    def test_apache_is_never_held_back(self, runner: FakeRunner) -> None:
        runner.script(["certbot", "--version"], stdout="certbot 1.21.0\n")
        runner.script(["certbot", "plugins"], stdout="Plugins:\n* webroot\n")

        setup_cmd._install_certbot_plugin(Said(), self.manager(), "apache", look=True)

        assert ("apt-get", "install", "-y", "python3-certbot-apache") in runner.calls
