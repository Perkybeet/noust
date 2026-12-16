# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust setup init`` gives nginx's table of server names room (item 203).

The step itself is pinned in ``test_nginx_hash_bucket.py``; here is what the setup does with it:
it runs for nginx and only for nginx, it says what it did, and a refusal or a setting somebody else
made is never a failed setup.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from noust.cli.commands import setup as setup_cmd
from noust.managers import nginx_hash_bucket
from noust.managers.nginx_manager import NginxManager
from noust.managers.webserver import NGINX_BACKEND
from tests.support.cli_setup import (  # noqa: F401
    Wasm,
    _empty_summary,
    prepared,
    wasm,
)
from tests.support.nginx_tree import DEFAULT_BUCKET, SimulatedNginx

# A fixture imported from the support module is found by pytest in this module's namespace.
# ruff: noqa: F811

DIRECTIVE = nginx_hash_bucket.DIRECTIVE


@pytest.fixture
def make_machine(
    tmp_path: Path, prepared: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., SimulatedNginx]]:
    """Build a Debian server whose nginx reads a tree of the test's own."""
    from noust.core.runner import set_runner

    def build(main_extra: str = "") -> SimulatedNginx:
        simulated = SimulatedNginx(tmp_path / "etc-nginx", main_extra=main_extra)
        set_runner(simulated)
        prepared["installed"].update({"apt-get", "nginx", "certbot"})
        monkeypatch.setattr(
            nginx_hash_bucket,
            "server_manager",
            lambda: NginxManager(
                backend=replace(
                    NGINX_BACKEND,
                    sites_available=simulated.root / "sites-available",
                    sites_enabled=simulated.root / "sites-enabled",
                )
            ),
        )
        return simulated

    yield build
    set_runner(None)


@pytest.fixture
def machine(make_machine: Callable[..., SimulatedNginx]) -> SimulatedNginx:
    return make_machine()


def test_init_sets_the_table_up_and_says_so(wasm: Wasm, machine: SimulatedNginx) -> None:
    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    assert f"nginx: {DIRECTIVE} set to 128" in result.output
    assert machine.setting() == 128
    assert machine.problem() is None
    assert DEFAULT_BUCKET == 64


def test_init_run_again_finds_it_there_and_writes_nothing(
    wasm: Wasm, machine: SimulatedNginx
) -> None:
    wasm("setup", "init", "--yes")
    machine.calls.clear()

    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    assert f"nginx: {DIRECTIVE} is already set by Noust" in result.output
    assert ("systemctl", "reload", "nginx") not in machine.calls


def test_a_setting_of_the_operators_is_left_and_named(
    wasm: Wasm, make_machine: Callable[..., SimulatedNginx]
) -> None:
    simulated = make_machine(f"    {DIRECTIVE} 256;\n")

    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    assert f"nginx: {DIRECTIVE} is already set in" in result.output
    assert simulated.setting() == 256
    assert not (simulated.root / "sites-available" / nginx_hash_bucket.SITE_NAME).exists()


def test_a_refusal_is_a_warning_with_nginxs_words_and_not_a_failed_setup(
    wasm: Wasm, machine: SimulatedNginx
) -> None:
    original = machine.problem

    def problem() -> str | None:
        if (machine.root / "sites-enabled" / nginx_hash_bucket.SITE_NAME).exists():
            return "nginx: [emerg] a module nobody loaded does not know it"
        return original()

    machine.problem = problem  # type: ignore[method-assign]

    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    assert f"nginx: {DIRECTIVE} was not set, and nothing was changed" in result.output
    assert "a module nobody loaded does not know it" in result.output
    assert not (machine.root / "sites-enabled" / nginx_hash_bucket.SITE_NAME).exists()
    assert "Setup complete" in result.output


def test_a_configuration_nginx_cannot_read_is_said_and_the_setup_goes_on(
    wasm: Wasm, machine: SimulatedNginx
) -> None:
    machine.broken = True

    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    assert "its configuration could not be read" in result.output


def test_apache_has_no_such_table_and_is_not_asked(
    machine: SimulatedNginx, prepared: dict[str, Any]
) -> None:
    from noust.core.logger import Logger

    manager = next(pm for pm in setup_cmd.PACKAGE_MANAGERS if pm.program == "apt-get")

    failures = setup_cmd._install_dependencies(
        Logger(stream=open("/dev/null", "w")),
        manager,
        {"webserver_choice": "apache", "install_certbot": False},
    )

    assert failures == []
    assert ("nginx", "-T") not in machine.calls
    assert not (machine.root / "sites-available" / nginx_hash_bucket.SITE_NAME).exists()


def test_init_leaves_it_alone_while_an_old_certbot_renews_through_nginx(
    wasm: Wasm, machine: SimulatedNginx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    renewals = tmp_path / "renewal"
    renewals.mkdir()
    (renewals / "shop.example.com.conf").write_text("authenticator = nginx\n")
    monkeypatch.setattr(nginx_hash_bucket, "RENEWAL_DIR", renewals)
    machine.script(["certbot", "--version"], stdout="certbot 1.21.0\n")

    result = wasm("setup", "init", "--yes")

    assert result.exit_code == 0, result.output
    said = " ".join(result.output.split())
    assert "shop.example.com" in said
    assert "would stop renewing" in said
    assert "certbot 1.24 or newer" in said
    assert machine.setting() is None
