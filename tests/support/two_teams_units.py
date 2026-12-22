# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A server with two teams, a systemd that keeps what was started, and applications with real units.

A test module imports the fixtures it asks for (``systemd``, ``units``, ``world``) by name.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from noust.core.applock import app_lock
from noust.core.config import Config
from noust.core.runner import CommandResult, FakeRunner, set_runner
from noust.core.store import App
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.target import name_lock
from noust.managers import app_processes
from noust.managers.service_manager import ServiceManager
from tests.support.teams_support import World, build_world


class Systemd(FakeRunner):
    """systemd as far as this asks it: what was started is loaded, and every unit has a journal."""

    def __init__(self) -> None:
        super().__init__()
        self.loaded: set[str] = set()

    def run(self, argv: Any, **options: Any) -> CommandResult:
        call = tuple(map(str, argv))
        answer = super().run(argv, **options)
        text = None
        if call[:2] == ("systemctl", "list-units"):
            wanted = call[-1].split("*")[0]
            text = "\n".join(
                f"{unit}.service loaded active running x"
                for unit in sorted(self.loaded)
                if unit.startswith(wanted)
            )
        elif call[:2] == ("systemctl", "show") and "ActiveState" in call[-1]:
            text = "ActiveState=active\nSubState=running\nNRestarts=0\n"
        elif call[:2] == ("systemctl", "restart"):
            self.loaded.add(call[2].removesuffix(".service"))
        elif call[0] == "journalctl":
            text = "a line of the journal"
        return answer if text is None else CommandResult(argv=call, exit_code=0, stdout=text)


@pytest.fixture
def systemd() -> Systemd:
    return Systemd()


@pytest.fixture
def units(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "systemd"
    directory.mkdir()
    monkeypatch.setattr(ServiceManager, "SYSTEMD_DIR", directory)
    monkeypatch.setattr(ServiceManager, "UNIT_SEARCH_DIRS", (directory,))
    return directory


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: FakeRunner,
    systemd: Systemd,
    units: Path,
) -> World:
    monkeypatch.setattr(Config, "apps_directory", property(lambda self: tmp_path / "apps"))
    monkeypatch.setattr(app_processes, "SETTLE_SECONDS", 0.01)
    made = build_world(tmp_path, monkeypatch)
    set_runner(systemd)
    return made


def add(world: World, domain: str, team: str, **changes: Any) -> App:
    target = world.targets[team]
    root = Config().apps_directory / domain_to_app_name(domain)
    root.mkdir(parents=True)
    fields: dict[str, Any] = {
        "app_type": "nodejs",
        "app_path": str(root),
        "port": 3100,
        "status": "running",
        "layout": "inplace",
        "project_id": target.project_id,
        "environment_id": target.environment_id,
    }
    return world.store.create_app(App(domain=domain, **(fields | changes)))


@contextmanager
def deploying(domain: str) -> Iterator[None]:
    """A first deployment of a domain under way in another thread (the lock is per thread)."""
    taken, release = threading.Event(), threading.Event()

    def hold() -> None:
        with app_lock(name_lock(domain), "first deployment"):
            taken.set()
            release.wait(30)

    thread = threading.Thread(target=hold)
    thread.start()
    assert taken.wait(30)
    try:
        yield
    finally:
        release.set()
        thread.join(30)
