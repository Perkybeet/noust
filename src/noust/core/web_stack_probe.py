# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Try the whole console with a copy of its packages that is not live yet.

``python -m noust.core.web_stack_probe <directory>``, which ``noust web install`` runs through the
command runner before it makes a new copy the live one (:func:`noust.core.web_stack.renew_environment`).
It puts the directory in front of ``sys.path``, says where FastAPI, Starlette, pydantic and uvicorn
came from (they must come from it, or the trial tried something else), builds the application the
console serves and its schema, and asks the sign-in session of it the way a browser does first.
Debian 12 imported FastAPI 0.92 happily and answered 422 on every route, so importing is not the
question.

It lives here and not in ``noust.web`` because importing a package runs its ``__init__``, and the one
of ``noust.web`` imports FastAPI before anything could put the directory in front of it. The console
is imported by name for the same reason it is not an import of this layer: this is the one place
that must look at the web layer from outside it. The caller gives it a data directory of its own
(``NOUST_DATA_DIR``), so that nothing of the server is read or written.
"""

from __future__ import annotations

import asyncio
import importlib
import os
import sys
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

#: The packages that decide whether the console works; each must come from the directory tried.
WATCHED = ("fastapi", "starlette", "pydantic", "uvicorn")

#: What the console answers to a request that carries no credential when it works: the session it
#: reports, or a refusal of a stranger. 422 is a console on packages too old.
ANSWERING = (200, 401, 403, 404)


def where_from(directory: str) -> str | None:
    """
    Check that the packages of the console come from the directory being tried.

    Args:
        directory: The directory put in front of ``sys.path``.

    Returns:
        What is wrong, or None when every watched package is from it.
    """
    root = os.path.realpath(directory)
    for name in WATCHED:
        module = importlib.import_module(name)
        origin = os.path.realpath(getattr(module, "__file__", None) or "")
        if not origin.startswith(root + os.sep):
            return f"{name} was imported from {origin or 'nowhere'}, not from {root}"
    return None


async def first_status(app: Any) -> int:
    """
    Ask the application for the sign-in session, the way a browser's first request does.

    The request goes straight to the ASGI application: no test client, which needs a package
    (``httpx``) that the console does not need and whose support Starlette is retiring.

    Args:
        app: The ASGI application.

    Returns:
        The HTTP status it answered, or 0 when it answered nothing.
    """
    status = 0
    path = "/api/auth/session"
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"127.0.0.1")],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8080),
    }

    async def receive() -> MutableMapping[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = int(message["status"])

    await app(scope, receive, send)
    return status


def check(directory: str) -> str | None:
    """
    Build the console with the packages of a directory and ask it the first request of a browser.

    Args:
        directory: The directory of packages to try.

    Returns:
        What is wrong, or None when the console works with them.
    """
    sys.path.insert(0, directory)
    importlib.invalidate_caches()
    problem = where_from(directory)
    if problem is not None:
        return problem
    auth = importlib.import_module("noust.web.auth")
    server = importlib.import_module("noust.web.server")
    state = Path(os.environ.get("NOUST_DATA_DIR", ".")) / "state"
    app = server.create_app(auth.SecurityConfig(state_dir=state, rate_limit_requests=5000))
    app.openapi()
    status = asyncio.run(first_status(app))
    if status not in ANSWERING:
        return f"the console answered {status} to its sign-in session"
    return None


def main(argv: list[str]) -> int:
    """
    Run the trial.

    Args:
        argv: The directory to try.

    Returns:
        0 when the console works with it; 1 when it does not (the reason is on stderr); 2 for a
        wrong call.
    """
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        sys.stderr.write("usage: python -m noust.core.web_stack_probe <directory of packages>\n")
        return 2
    problem = check(argv[0])
    if problem is not None:
        sys.stderr.write(f"{problem}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
