# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The trial a new copy of the console's packages passes before it goes live.

Importing is not the question (Debian 12 imported FastAPI 0.92 and answered 422 on every route), so
the trial builds the console's application and its schema and asks it the sign-in session. The real
one runs here in a process of its own, against the packages this suite runs on.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from noust.core import web_stack, web_stack_probe

SITE = Path(os.path.dirname(os.path.dirname(__import__("fastapi").__file__)))
SRC = Path(web_stack.__file__).resolve().parents[2]


class TestWhereThePackagesCameFrom:
    def test_packages_imported_from_another_directory_are_not_the_copy_under_trial(
        self, tmp_path: Path
    ) -> None:
        problem = web_stack_probe.where_from(str(tmp_path))

        assert problem is not None
        assert "was imported from" in problem
        assert str(tmp_path) in problem

    def test_packages_that_come_from_the_directory_pass(self) -> None:
        assert web_stack_probe.where_from(str(SITE)) is None


class TestTheCall:
    def test_it_needs_the_directory_and_says_how_it_is_called(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert web_stack_probe.main([]) == 2
        assert web_stack_probe.main(["/nowhere/at/all"]) == 2
        assert "python -m noust.core.web_stack_probe" in capsys.readouterr().err

    def test_the_reason_a_trial_fails_is_what_the_caller_reads(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        monkeypatch.setattr(web_stack_probe, "check", lambda _d: "fastapi came from elsewhere")

        assert web_stack_probe.main([str(tmp_path)]) == 1
        assert "fastapi came from elsewhere" in capsys.readouterr().err


class TestFirstRequest:
    @pytest.mark.parametrize("status", [200, 401, 403, 404])
    def test_what_a_console_that_works_answers(self, status: int) -> None:
        assert status in web_stack_probe.ANSWERING

    def test_422_and_no_answer_are_a_console_that_does_not(self) -> None:
        assert 422 not in web_stack_probe.ANSWERING
        assert 0 not in web_stack_probe.ANSWERING

    def test_the_status_an_application_answers_is_read_from_its_first_response(self) -> None:
        import asyncio

        async def app(scope: Any, receive: Any, send: Any) -> None:
            await send({"type": "http.response.start", "status": 401, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        assert asyncio.run(web_stack_probe.first_status(app)) == 401

    def test_an_application_that_answers_nothing_is_zero(self) -> None:
        import asyncio

        async def app(scope: Any, receive: Any, send: Any) -> None:
            return None

        assert asyncio.run(web_stack_probe.first_status(app)) == 0


@pytest.mark.allow_subprocess
def test_the_real_console_starts_with_the_packages_this_suite_runs_on(tmp_path: Path) -> None:
    """The one test that builds the whole application: it takes seconds, in a process of its own."""
    env = {**os.environ, "NOUST_DATA_DIR": str(tmp_path), "PYTHONPATH": str(SRC)}

    done = subprocess.run(
        [sys.executable, "-m", web_stack.PROBE_MODULE, str(SITE)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    # Nothing of the server's was touched: what it wrote is under the directory it was given.
    assert (tmp_path / "state").exists()
