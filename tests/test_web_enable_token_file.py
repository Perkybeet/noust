# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``noust web enable --token-file``: the access key goes to a file only root reads, not to the output.

An installer that runs unattended (cloud-init, a pipeline) keeps its output in a log that other
accounts read, and the banner of ``noust web enable`` carries the only copy of the key that opens
the machine. With a path, the key is written there, created private (the mode is given at
creation, never changed afterwards) and never through a link, and the banner says where it is.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from click.testing import CliRunner

from noust.cli.commands import web
from noust.managers import console_service
from tests.support.console_patch_support import patch_console

TOKEN = "noust_SECRETSECRETSECRETSECRETSECRETSECRET0000"


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A server where enabling the console works and issues ``TOKEN``."""
    patch_console(monkeypatch, "_check_dependencies", lambda: (True, [], []))
    patch_console(monkeypatch, "_running_daemon_pid", lambda: None)
    patch_console(monkeypatch, "_service_status", lambda verbose=False: None)
    patch_console(monkeypatch, "check_root", lambda: True)
    patch_console(
        monkeypatch,
        "_install_and_start",
        lambda options, config, verbose, logger, dry_run=False: console_service.ConsoleService(
            unit=tmp_path / "noust-web.service", token=TOKEN, port=options.port
        ),
    )


def _enable(*arguments: str) -> tuple[int, str]:
    result = CliRunner().invoke(web.cli, ["enable", *arguments])
    return result.exit_code, result.output


def test_without_a_path_the_key_is_in_the_banner_as_it_always_was(enabled: None) -> None:
    code, output = _enable()

    assert code == 0, output
    assert f"Access Token: {TOKEN}" in output


def test_with_a_path_the_key_is_in_the_file_and_not_in_the_output(
    enabled: None, tmp_path: Path
) -> None:
    target = tmp_path / "access-key"

    code, output = _enable("--token-file", str(target))

    assert code == 0, output
    assert target.read_text(encoding="utf-8") == TOKEN + "\n"
    assert TOKEN not in output
    assert str(target) in output


def test_the_file_is_born_private(enabled: None, tmp_path: Path) -> None:
    target = tmp_path / "access-key"
    previous = os.umask(0o000)  # a permissive umask must not matter: the mode is given at creation
    try:
        _enable("--token-file", str(target))
    finally:
        os.umask(previous)

    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_file_that_was_there_is_replaced_and_made_private(enabled: None, tmp_path: Path) -> None:
    target = tmp_path / "access-key"
    target.write_text("an old key\n")
    target.chmod(0o644)

    _enable("--token-file", str(target))

    assert target.read_text(encoding="utf-8") == TOKEN + "\n"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_a_link_in_its_place_is_replaced_and_what_it_pointed_at_is_left_alone(
    enabled: None, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "somewhere-else"
    elsewhere.write_text("not ours\n")
    target = tmp_path / "access-key"
    target.symlink_to(elsewhere)

    _enable("--token-file", str(target))

    assert elsewhere.read_text() == "not ours\n"
    assert not target.is_symlink()
    assert target.read_text(encoding="utf-8") == TOKEN + "\n"


def test_a_relative_path_is_refused_before_anything_is_started(
    enabled: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[bool] = []
    patch_console(monkeypatch, "_install_and_start", lambda *a, **k: started.append(True))

    code, output = _enable("--token-file", "access-key")

    assert code == 2 and "absolute" in output
    assert started == []


def test_a_path_that_cannot_be_written_says_so_and_never_prints_the_key(
    enabled: None, tmp_path: Path
) -> None:
    blocker = tmp_path / "a-file"
    blocker.write_text("x")

    result = CliRunner().invoke(web.cli, ["enable", "--token-file", str(blocker / "key")])

    assert result.exit_code != 0
    assert TOKEN not in result.output
    assert result.exception is not None
    assert getattr(result.exception, "coded", None) is not None
    assert result.exception.coded.code == "web.token_file_failed"  # type: ignore[attr-defined]
