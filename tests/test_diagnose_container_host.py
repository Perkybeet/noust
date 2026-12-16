# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Diagnosing an application on a container host says what the list of applications says.

A central in a container (a NAS) has no systemd: Docker keeps what it deploys alive, and the list of
applications reads it through :func:`noust.managers.supervision.service_control`. The diagnosis asked
``systemctl`` and ``ss`` inside that container, found no unit and nothing on the port, and said the
application was down while the list said it was running: two screens of the same console contradicting
each other. The state is decided by one function (:func:`noust.core.app_state.resolve_state_with_status`),
and on a container host the diagnosis reads it instead of asking what only a server can answer.
"""

from __future__ import annotations

from typing import Any

import pytest

from noust.core.runner import FakeRunner
from noust.managers import diagnose as diagnose_module
from tests.support.diagnose import APP_NAME, _app, _check, _diagnose


class _Supervisor:
    """What ``service_control`` gives on a container host, as far as the state of an application goes."""

    def __init__(self, *, active: bool, active_state: str, sub_state: str) -> None:
        self._status: dict[str, Any] = {
            "name": APP_NAME,
            "exists": True,
            "active": active,
            "enabled": True,
            "active_state": active_state,
            "sub_state": sub_state,
            "restarts": "0",
            "result": "",
            "managed": True,
            "scheduled": False,
            "engine": "docker",
        }

    def serving_units(self, _app: object) -> list[str]:
        return [APP_NAME]

    def get_status(self, _name: str, *, require_managed: bool = True) -> dict[str, Any]:
        return dict(self._status)


@pytest.fixture
def runner() -> FakeRunner:
    return FakeRunner()


def _container_host(monkeypatch: pytest.MonkeyPatch, supervisor: _Supervisor) -> None:
    monkeypatch.setattr(diagnose_module, "keeps_alive_with_docker", lambda: True)
    monkeypatch.setattr(diagnose_module, "service_control", lambda *_args, **_kwargs: supervisor)


def test_a_running_container_application_is_healthy_here_as_in_the_list(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> None:
    _container_host(
        monkeypatch, _Supervisor(active=True, active_state="active", sub_state="running")
    )

    result = _diagnose(monkeypatch, runner, app=_app(app_type="container"))

    assert result.verdict == "healthy"
    assert result.probable_cause is None
    unit = _check(result, "unit")
    assert unit.status == "ok"
    assert unit.coded is not None and unit.coded.code == "diagnose.unit.docker_ok"
    # What is asked of systemd and of this machine's sockets is not asked: they answer for a server, not for Docker's containers.
    asked = {call[0] for call in runner.calls}
    assert not asked & {"systemctl", "ss", "journalctl"}
    for name in ("port", "http_direct", "http_nginx", "journal", "nginx_log", "certificate", "oom"):
        check = _check(result, name)
        assert check.status == "skip", name
        assert check.coded is not None and check.coded.code == "diagnose.docker.not_asked", name


def test_a_stopped_container_application_is_down_with_docker_as_the_reason(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> None:
    _container_host(
        monkeypatch, _Supervisor(active=False, active_state="inactive", sub_state="dead")
    )

    result = _diagnose(monkeypatch, runner, app=_app(app_type="container"))

    assert result.verdict == "down"
    assert result.probable_cause_coded is not None
    assert result.probable_cause_coded.code == "diagnose.cause.docker_down"
    assert "Docker" in (result.probable_cause or "")
    assert _check(result, "unit").status == "fail"


def test_a_server_is_diagnosed_as_it_always_was(
    monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> None:
    # Not a container host: systemd is asked, and no unit is a unit that is missing.
    monkeypatch.setattr(diagnose_module, "keeps_alive_with_docker", lambda: False)

    result = _diagnose(monkeypatch, runner, app=_app())

    assert result.verdict == "down"
    assert result.probable_cause is not None and "No systemd unit found" in result.probable_cause
