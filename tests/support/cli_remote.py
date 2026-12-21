# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The command line on another server, as its tests drive it: a home of their own, a scripted server, a token."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from click.testing import CliRunner

from noust.cli.app import cli as root_cli
from noust.client import ApiClient
from tests.support.client_support import Wire

TOKEN = "noust_tok_" + "r" * 40
URL = "https://noust.test"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home of the test's own, with no server in the environment."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in ("NOUST_REMOTE", "NOUST_CONTEXT", "NOUST_TOKEN", "NOUST_TOKEN_FILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    return tmp_path


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Iterator[Wire]:
    """A scripted server behind every client the command line builds."""
    scripted = Wire()
    monkeypatch.setattr(ApiClient, "_network", staticmethod(lambda ca_file: scripted))
    yield scripted


@pytest.fixture
def token_file(tmp_path: Path) -> Path:
    """A private file holding a token."""
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    path.chmod(0o600)
    return path


def run(*args: str, code: int = 0, stdin: str | None = None) -> str:
    """
    Run the command line.

    Args:
        *args: The arguments after ``noust``.
        code: The exit code expected.
        stdin: What to pipe in.

    Returns:
        Everything it printed, error included.
    """
    result = CliRunner().invoke(root_cli, list(args), input=stdin)
    output = f"{result.output}{result.exception or ''}"
    assert result.exit_code == code, f"{output}"
    return output
