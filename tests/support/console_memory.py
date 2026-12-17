# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the console holds in memory once it is built, read in a process of its own (item 207).

``tests/test_web_memory_budget.py`` runs this module in a fresh interpreter, because the resident
size of a test process says what every test before it left behind. It builds the application the
way ``noust web start`` does, in a scratch directory, and reports:

- how much memory the process uses (``rss_mb``) after it, and what an application with no
  schema built costs to the interpreter that imported nothing of Noust (``rss_import_mb``);
- how many routes are alive for how many endpoints (``routes_alive``, ``endpoints``): FastAPI up
  to 0.12x copies a route each time it goes through ``include_router``;
- how many entries the class checks left in the caches of every ABC (``abc_entries``): under
  pydantic 1, every model is one;
- whether the OpenAPI schema exists (``schema_built``): nobody asked for it.

It can be run by hand (``PYTHONPATH=src python tests/support/console_memory.py``) on any machine
whose packages are in question; it prints one line of JSON.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from typing import Any


def resident_mb() -> float:
    """
    Returns:
        The resident memory of this process in megabytes, as the kernel counts it.
    """
    with open("/proc/self/statm") as statm:
        return int(statm.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)


def abc_entries() -> int:
    """
    Returns:
        The entries in the registries and caches of every ``ABCMeta`` class that is alive.
    """
    import abc
    import gc

    total = 0
    for candidate in gc.get_objects():
        if isinstance(candidate, abc.ABCMeta):
            registry, cache, negative, _ = abc._get_dump(candidate)  # type: ignore[attr-defined]
            total += len(registry) + len(cache) + len(negative)
    return total


def measure() -> dict[str, Any]:
    """
    Build the console's application and read what it holds.

    Returns:
        The readings the module's docstring lists, and the versions of what they were read on.
    """
    import gc

    scratch = tempfile.mkdtemp(prefix="noust-memory-")
    os.environ["HOME"] = scratch
    os.environ["NOUST_DATA_DIR"] = scratch
    os.environ["NOUST_WEB_STATE_DIR"] = os.path.join(scratch, "web")
    before = resident_mb()

    import fastapi
    import pydantic
    from fastapi import routing

    from noust.web import server
    from noust.web.api.openapi import api_routes

    app = server.create_app()
    gc.collect()
    endpoints = sum(1 for _ in api_routes(app.routes))
    alive = sum(1 for candidate in gc.get_objects() if isinstance(candidate, routing.APIRoute))
    return {
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "pydantic": pydantic.VERSION,
        "fastapi": fastapi.__version__,
        # FastAPI 0.13x keeps an included router as one node and copies nothing.
        "copies_routes": not hasattr(routing, "iter_route_contexts"),
        "endpoints": endpoints,
        "routes_alive": alive,
        "abc_entries": abc_entries(),
        "schema_built": app.openapi_schema is not None,
        "rss_import_mb": round(before, 1),
        "rss_mb": round(resident_mb(), 1),
    }


if __name__ == "__main__":
    print(json.dumps(measure()))
