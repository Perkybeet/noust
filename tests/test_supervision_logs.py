# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The log of an application that is registered and has not been deployed yet (item 210).

An application is registered when its creation is accepted and gets its unit with the first
deployment. Until then the Logs tab asked journalctl about a unit that was not there and the API
answered 500 "Unknown service". Both engines of :func:`noust.managers.supervision.service_control`
answer ``unit_exists``, so the one place that says "no unit yet is no lines" is
:func:`~noust.managers.supervision.read_logs`, and the guard of ``ServiceManager.logs`` is untouched.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from noust.core.exceptions import ServiceError
from noust.core.runner import FakeRunner
from noust.core.store import App, NoustStore
from noust.managers.service_manager import UNIT_MARKER, ServiceManager
from noust.managers.supervision import read_logs
from noust.web.api import apps as apps_api
from noust.web.api.auth import get_current_session
from noust.web.api.deps import require_elevated
from tests.support.service_manager import (  # noqa: F401
    FakeStore,
    manager,
    store,
    unit_dirs,
)

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811

DOMAIN = "shop.example.com"
UNIT = "shop-example-com"


class TestReadingTheLogOfAUnitThatMayNotBeThereYet:
    def test_a_registered_application_without_a_unit_has_no_lines_and_asks_nobody(
        self, manager: ServiceManager, runner: FakeRunner, unit_dirs: dict[str, Path]
    ) -> None:
        assert read_logs(manager, UNIT, 100, registered=True) == ""
        assert not any(call[0] == "journalctl" for call in runner.calls)

    def test_an_application_nobody_registered_is_still_an_error(
        self, manager: ServiceManager, unit_dirs: dict[str, Path]
    ) -> None:
        with pytest.raises(ServiceError, match="Unknown service"):
            read_logs(manager, UNIT, 100, registered=False)

    def test_an_engine_that_has_the_log_is_not_asked_whether_the_unit_is_there(self) -> None:
        class Reads:
            def logs(self, name: str, lines: int = 50) -> str:
                return "a line\n"

        assert read_logs(Reads(), UNIT, 10, registered=True) == "a line\n"

    def test_a_unit_that_is_there_and_refused_is_still_refused(self) -> None:
        class Refuses:
            def unit_exists(self, name: str) -> bool:
                return True

            def logs(self, name: str, lines: int = 50) -> str:
                raise ServiceError("Refusing to read the logs of a unit that is not Noust's")

        with pytest.raises(ServiceError, match="Refusing"):
            read_logs(Refuses(), UNIT, 10, registered=True)

    def test_a_unit_that_is_there_is_read_as_before(
        self, manager: ServiceManager, runner: FakeRunner, unit_dirs: dict[str, Path]
    ) -> None:
        (unit_dirs["managed"] / f"{UNIT}.service").write_text(f"# {UNIT_MARKER}\n[Unit]\n")
        runner.script(["journalctl"], stdout="listening on 3000\n")

        assert read_logs(manager, UNIT, 25, registered=True) == "listening on 3000\n"
        assert ("journalctl", "-u", f"{UNIT}.service", "-n", "25", "--no-pager") in runner.calls

    def test_what_a_container_host_keeps_alive_answers_the_same_question(self) -> None:
        class Docker:
            def unit_exists(self, name: str) -> bool:
                return False

            def logs(self, name: str, lines: int = 50) -> str:
                raise ServiceError(f"Unknown service: {name}")

        assert read_logs(Docker(), UNIT, 10, registered=True) == ""


@pytest.fixture
def api_store(tmp_path: Path) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    NoustStore._instance = instance
    try:
        yield instance
    finally:
        instance.close()
        NoustStore.reset_instance()


class TestTheLogsEndpoint:
    @pytest.fixture
    def client(self, api_store: NoustStore) -> TestClient:
        app = FastAPI()
        app.include_router(apps_api.router, prefix="/api/apps")
        session = {"sid": "test", "scope": "admin"}
        app.dependency_overrides[get_current_session] = lambda: session
        app.dependency_overrides[require_elevated] = lambda: session
        return TestClient(app, raise_server_exceptions=False)

    def test_a_registered_application_with_no_unit_yet_answers_200_with_no_lines(
        self,
        client: TestClient,
        api_store: NoustStore,
        manager: ServiceManager,
        unit_dirs: dict[str, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        api_store.create_app(
            App(
                domain=DOMAIN,
                app_type="nodejs",
                source="https://github.com/you/app",
                branch="main",
                port=3000,
                app_path=f"/var/www/apps/{UNIT}",
            )
        )
        monkeypatch.setattr(apps_api, "service_control", lambda *a, **kw: manager)

        answer = client.get(f"/api/apps/{DOMAIN}/logs")

        assert answer.status_code == 200, answer.text
        assert answer.json()["logs"] == "No logs available"
