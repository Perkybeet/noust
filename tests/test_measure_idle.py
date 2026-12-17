# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``scripts/measure_idle.py`` says what it measured, so a number is never separated from its packages.

On the packages of a distribution the console runs on FastAPI and pydantic of that distribution, or
on a copy of its own (item 207): 554 MB on Debian 13 and 796 MB on Ubuntu 24.04 are two stacks, not
two sizes of one program. The report of ``--attach`` carries how Noust was installed and which
packages the console imports.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from scripts import measure_idle

ROOT = Path(__file__).resolve().parent.parent


class TestHowItWasInstalled:
    @pytest.mark.parametrize(
        ("interpreter", "method"),
        [
            ("/usr/bin/python3", "packages"),
            ("/usr/bin/python3.12", "packages"),
            ("/usr/local/bin/python3.11", "packages"),
            ("/opt/noust/bin/python", "pip"),
            ("/opt/noust/bin/python3.12", "pip"),
        ],
    )
    def test_the_interpreter_of_the_console_says_which_way(
        self, interpreter: str, method: str
    ) -> None:
        assert measure_idle.install_method(interpreter) == method

    def test_a_console_started_from_a_checkout_is_the_source_tree(self) -> None:
        assert measure_idle.install_method(sys.executable, tree=True) == "source tree"


class TestWhatThePackagesAre:
    def test_the_last_line_of_the_probe_is_the_answer(self) -> None:
        output = 'a warning\n{"where": "system", "versions": {"fastapi": "0.101.0"}}\n'

        assert measure_idle.read_stack(output) == {
            "where": "system",
            "versions": {"fastapi": "0.101.0"},
        }

    @pytest.mark.parametrize("output", ["", "no json here\n", "{broken", "[1, 2]"])
    def test_anything_else_is_no_answer_and_not_a_failure(self, output: str) -> None:
        assert measure_idle.read_stack(output) is None

    @pytest.mark.allow_subprocess
    def test_the_probe_asks_the_interpreter_that_runs_the_console(self) -> None:
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}

        stack = measure_idle.stack_of(sys.executable, environment)

        assert stack is not None
        assert stack["where"] in ("system", "environment")
        assert {"fastapi", "pydantic", "starlette", "uvicorn"} <= set(stack["versions"])
        assert stack["versions"]["fastapi"]

    @pytest.mark.allow_subprocess
    def test_an_interpreter_without_noust_is_no_answer(self, tmp_path: Path) -> None:
        stub = tmp_path / "python3"
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o755)

        assert measure_idle.stack_of(str(stub), dict(os.environ)) is None


class TestTheTable:
    RESULT = {
        "seconds": 60,
        "warmup": 120,
        "environment": {"python": "3.12.3", "cpus": 1, "memory_gb": 2.0},
        "install": {
            "method": "packages",
            "where": "system",
            "versions": {"fastapi": "0.101.0", "pydantic": "1.10.14", "starlette": "0.31.1"},
        },
        "console": {
            "memory_mb_median": 250.0,
            "memory_mb_peak": 260.0,
            "cpu_percent_of_one_core": 0.1,
            "threads": 8,
            "open_files": 30,
        },
        "monitor": {
            "memory_mb_median": 90.0,
            "memory_mb_peak": 100.0,
            "cpu_percent_of_one_core": 0.1,
            "threads": 3,
            "open_files": 20,
        },
    }

    def test_it_says_how_noust_was_installed_and_on_which_packages(self) -> None:
        text = measure_idle.markdown(self.RESULT)

        assert "Installed from the packages of the system" in text
        assert "fastapi 0.101.0" in text and "pydantic 1.10.14" in text

    def test_a_copy_of_its_own_is_said_to_be_one(self) -> None:
        own = {**self.RESULT, "install": {**self.RESULT["install"], "where": "environment"}}

        assert "its own copy of the packages" in measure_idle.markdown(own)

    def test_a_report_without_the_packages_is_still_a_table(self) -> None:
        bare = {key: value for key, value in self.RESULT.items() if key != "install"}

        text = measure_idle.markdown(bare)

        assert "| `noust-web` | 250.0 MB |" in text and "Installed from" not in text
