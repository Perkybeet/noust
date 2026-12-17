# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The console's memory budget: what it holds once it is built (item 207).

The console is a process that is always there, on servers of 1 and 2 GB, and on 4.3.0 it used 554 MB
on Debian 13's packages and 796 MB on Ubuntu 24.04's before it served a request. Three things made
most of it, and each is held here by a count that does not depend on how fast the machine is:

- every route was built three times and a half (FastAPI up to 0.12x copies it each time it goes
  through ``include_router``): ``routes_alive`` stays under twice the endpoints;
- under pydantic 1 every class check against a model filled the cache of every model: the entries of
  every ABC stay in the thousands, not the million;
- the OpenAPI schema was built when the console started, and kept: nobody has asked for it here.

The resident size is the last line and the loosest, because it moves with the Python and the
packages: a budget for each stack the tests run on, the measured value with a margin, and the
measurement for the stacks of the distributions that the CI does not install is in
``MEASURED``. A figure that goes up on purpose is raised in the same commit that raises it, with
the new measure written next to the old one.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent

#: Resident megabytes after the application is built, as ``tests/support/console_memory.py`` reads
#: them, on each stack (2026-12-17, Python 3.12 and 3.13): the ones with a budget below, and the
#: packages of Debian 13 and Ubuntu 24.04, which are measured by hand.
MEASURED = {
    ("pydantic 1", "copies routes"): 216,  # Ubuntu 24.04: 204 (FastAPI 0.101, Python 3.12.3)
    ("pydantic 2", "copies routes"): 374,  # Debian 13: FastAPI 0.115.6, Python 3.13
    ("pydantic 2", "one copy"): 208,  # FastAPI 0.13x and later
}

#: The most the process may use, per stack: the measure plus a margin for the Python and the
#: packages the stack is built on (Python 3.10 to 3.14), loose enough not to fail on one and tight
#: enough that the state before this budget (516 MB for the first, 468 for the second) does not
#: pass. Under pydantic 1 the margin is half as large again as under 2 because its models vary more
#: from one release to the next.
BUDGET_MB = {
    ("pydantic 1", "copies routes"): 300,
    ("pydantic 2", "copies routes"): 440,
    ("pydantic 2", "one copy"): 290,
}

#: Routes alive for each endpoint: the endpoint's own and the one in the application. The old
#: composition had 3.2.
MOST_ROUTES_PER_ENDPOINT = 2.1

#: Entries in the caches of every ABC: 5,000 to 12,000 measured on Python 3.12 to 3.15 and 107,500 on
#: 3.10 (with pydantic 2, in 201 MB: they are small there), 1,350,000 before.
MOST_ABC_ENTRIES = 200_000


@pytest.fixture(scope="module")
def console() -> dict[str, Any]:
    """The application built in a process of its own, as ``tests/support/console_memory.py`` reads it."""
    return _run_probe()


def _run_probe() -> dict[str, Any]:
    environment = {
        **{name: value for name, value in os.environ.items() if not name.startswith("NOUST_")},
        "PYTHONPATH": os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")]),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    done = subprocess.run(
        [sys.executable, str(ROOT / "tests" / "support" / "console_memory.py")],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    reading: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return reading


def _stack(reading: dict[str, Any]) -> tuple[str, str]:
    major = "pydantic 1" if reading["pydantic"].startswith("1.") else "pydantic 2"
    return major, "copies routes" if reading["copies_routes"] else "one copy"


@pytest.mark.allow_subprocess
class TestWhatTheConsoleHoldsOnceItIsBuilt:
    def test_a_route_is_alive_once_for_the_module_and_once_for_the_application(
        self, console: dict[str, Any]
    ) -> None:
        assert console["endpoints"] > 1200
        assert console["routes_alive"] <= console["endpoints"] * MOST_ROUTES_PER_ENDPOINT, console

    def test_the_class_checks_of_pydantic_leave_the_caches_of_the_models_alone(
        self, console: dict[str, Any]
    ) -> None:
        assert console["abc_entries"] <= MOST_ABC_ENTRIES, console

    def test_nobody_has_asked_for_the_openapi_schema_so_it_is_not_there(
        self, console: dict[str, Any]
    ) -> None:
        assert console["schema_built"] is False

    def test_the_process_stays_inside_the_budget_of_its_stack(
        self, console: dict[str, Any]
    ) -> None:
        stack = _stack(console)

        assert console["rss_mb"] <= BUDGET_MB[stack], (stack, console, MEASURED[stack])

    def test_every_budget_is_above_what_was_measured(self) -> None:
        assert all(BUDGET_MB[stack] > measured for stack, measured in MEASURED.items())
