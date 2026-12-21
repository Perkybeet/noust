# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Renewing the console's own packages on a server whose console may be running.

The copy is made again beside the live one and the console that is running keeps the files it
imported; it starts using the new copy the next time it starts. Where an update that already
restarts it asks for it, the console is restarted here, and if it does not come back the copy there
was is put back and it is restarted on that: a renewal never leaves the console down.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from noust.core import paths, web_stack
from noust.core.exceptions import DependencyError, ServiceError
from noust.managers import console_packages
from tests.support.console_patch_support import patch_console
from tests.support.web_stacks import DEBIAN_13, PipRunner, use_lists

NEWER = {**DEBIAN_13, "fastapi": "0.124.1"}


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "web-env"
    monkeypatch.setattr(paths, "WEB_ENV_DIR", root)
    use_lists(monkeypatch, tmp_path)
    monkeypatch.setattr(web_stack, "_pip_available", lambda: True)
    monkeypatch.setattr(web_stack, "_PROC", tmp_path / "proc")
    web_stack.build_environment(runner=PipRunner(DEBIAN_13))
    return root


@pytest.fixture
def console(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The console of this server: how it runs, and what was done to it."""
    state: dict[str, Any] = {"mode": "service", "restarts": [], "restart_fails": 0}

    def restart(verbose: bool = False) -> None:
        state["restarts"].append(web_stack.environment_site())
        if len(state["restarts"]) <= state["restart_fails"]:
            raise ServiceError("noust-web did not answer after the restart", details="journal")

    patch_console(monkeypatch, "console_run_mode", lambda verbose=False: state["mode"])
    patch_console(monkeypatch, "restart_console_service", restart)
    return state


class TestWithoutARestart:
    def test_a_console_that_runs_is_told_it_keeps_the_previous_copy_until_it_restarts(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        report = console_packages.renew(runner=PipRunner(NEWER))

        assert report.renewal.changed
        assert report.mode == "service"
        assert not report.restarted
        assert console["restarts"] == []

    def test_a_server_whose_console_does_not_run_has_nothing_to_wait_for(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        console["mode"] = "none"

        report = console_packages.renew(runner=PipRunner(NEWER))

        assert report.mode == "none"
        assert not report.restarted

    def test_a_console_in_the_background_is_not_restarted_by_this(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        console["mode"] = "daemon"

        report = console_packages.renew(runner=PipRunner(NEWER), restart=True)

        assert report.mode == "daemon"
        assert not report.restarted
        assert console["restarts"] == []


class TestWithARestart:
    def test_the_console_is_restarted_after_the_new_copy_is_live_and_not_before(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        before = web_stack.environment_site()

        report = console_packages.renew(runner=PipRunner(NEWER), restart=True)

        assert report.restarted
        assert console["restarts"] == [web_stack.environment_site()]
        assert console["restarts"][0] != before

    def test_nothing_is_restarted_when_nothing_changed(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        report = console_packages.renew(runner=PipRunner(DEBIAN_13), restart=True)

        assert not report.renewal.changed
        assert not report.restarted
        assert console["restarts"] == []

    def test_a_console_that_is_not_running_is_not_started_by_a_renewal(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        console["mode"] = "none"

        report = console_packages.renew(runner=PipRunner(NEWER), restart=True)

        assert not report.restarted
        assert console["restarts"] == []

    def test_a_console_that_does_not_come_back_is_put_back_on_the_copy_it_had(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        before = web_stack.environment_site()
        console["restart_fails"] = 1

        with pytest.raises(ServiceError) as raised:
            console_packages.renew(runner=PipRunner(NEWER), restart=True)

        assert web_stack.environment_site() == before
        assert console["restarts"] == [console["restarts"][0], before]
        assert "put back" in raised.value.message
        assert "did not answer" in (raised.value.output or "")
        assert web_stack.environment_state().ready

    def test_going_back_gives_the_copy_its_own_stamps_and_not_those_of_the_one_discarded(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        # The copy that comes back is as old as it was. With the stamps of the renewal that did not
        # serve it would read as made today, and nothing would say that it is behind.
        marker_path = environment / web_stack.MARKER_NAME
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["made_at"] = marker["confirmed_at"] = "2025-01-01T00:00:00+00:00"
        marker_path.write_text(json.dumps(marker), encoding="utf-8")
        console["restart_fails"] = 1

        with pytest.raises(ServiceError):
            console_packages.renew(runner=PipRunner(NEWER), restart=True)

        after = json.loads(marker_path.read_text(encoding="utf-8"))
        assert after["made_at"] == "2025-01-01T00:00:00+00:00"
        assert after["confirmed_at"] == "2025-01-01T00:00:00+00:00"

    def test_the_second_restart_failing_too_is_said_and_the_marker_is_still_the_old_one(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        before = web_stack.environment_site()
        console["restart_fails"] = 2

        with pytest.raises(ServiceError) as raised:
            console_packages.renew(runner=PipRunner(NEWER), restart=True)

        assert web_stack.environment_site() == before
        assert "put back" in raised.value.message
        assert "journalctl" in raised.value.details

    def test_a_renewal_that_fails_restarts_nothing(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        with pytest.raises(DependencyError):
            console_packages.renew(runner=PipRunner(NEWER, exit_code=1), restart=True)

        assert console["restarts"] == []


class TestARehearsal:
    def test_it_changes_and_restarts_nothing(
        self, environment: Path, console: dict[str, Any]
    ) -> None:
        before = web_stack.environment_site()
        runner = PipRunner(NEWER)

        report = console_packages.renew(runner=runner, restart=True, dry_run=True)

        assert not report.renewal.changed
        assert not report.restarted
        assert runner.calls == []
        assert console["restarts"] == []
        assert web_stack.environment_site() == before
