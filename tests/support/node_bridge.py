# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A central and the server it drives, both the real console, in one process.

The proxy of the central speaks to the same application over ASGI, from the loopback address an SSH
tunnel ends on and with a real fleet token, so what a person is answered through the central is what
the server's own code answers to what the central said of them. The server's version is what the test
says it is, and ``forget`` takes headers off the way, which is how a central of before one speaks.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import pytest

from noust.web.api import node_proxy
from noust.web.api.scope import INSTANCE_PERMISSIONS_SINCE
from noust.web.server import get_token_manager
from tests.support.teams_support import World


class Bridge(httpx.ASGITransport):
    """
    The tunnel: every call the central makes to a server, answered by the application itself.

    Attributes:
        seen: What arrived, as ``(method, path, headers)``, the schema left out.
        forget: Headers a central of another release would not send.
    """

    def __init__(self, world: World, token: str) -> None:
        """
        Args:
            world: The console that is both ends.
            token: The fleet token the server gave the central.
        """
        super().__init__(app=world.client.app, client=("127.0.0.1", 50001))
        self.world = world
        self.token = token
        self.seen: list[tuple[str, str, dict[str, str]]] = []
        self.forget: frozenset[str] = frozenset()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Give the call the server's token, note it, and let the application answer."""
        request.headers["authorization"] = f"Bearer {self.token}"
        for name in self.forget:
            if name in request.headers:
                del request.headers[name]
        if "openapi" not in request.url.path:
            self.seen.append((request.method, request.url.path, dict(request.headers)))
        return await super().handle_async_request(request)

    @contextmanager
    def central_without(self, *headers: str) -> Iterator[None]:
        """
        Speak as a central that does not send some headers.

        Args:
            *headers: Their names.
        """
        before, self.forget = self.forget, frozenset(headers)
        try:
            yield
        finally:
            self.forget = before

    def runs(self, version: str | None, *nodes: str) -> None:
        """
        Say which version servers run.

        Args:
            version: The version, or None for one the central never learned.
            *nodes: Their names; every server when none is given.
        """
        with self.world.store._transaction() as cursor:
            for node in nodes or [record.name for record in self.world.store.list_nodes()]:
                cursor.execute("UPDATE nodes SET version = ? WHERE name = ?", (version, node))

    def __call__(
        self, who: str | dict[str, str], method: str, path: str, *, node: str = "acme-1", **kw: Any
    ) -> tuple[bool, httpx.Response]:
        """
        Call a server through the central.

        Args:
            who: One of the people, or the headers of another credential.
            method: The HTTP method.
            path: The server's own path, from ``/api`` on.
            node: The server.
            **kw: The body or the query.

        Returns:
            Whether the call reached the server, and the answer.
        """
        before = len(self.seen)
        headers = self.world.as_(who) if isinstance(who, str) else who
        answer = self.world.client.request(
            method, f"/api/nodes/{node}{path}", headers=headers, **kw
        )
        return len(self.seen) > before, answer


def build_bridge(world: World, monkeypatch: pytest.MonkeyPatch) -> Bridge:
    """
    Join the central to its servers.

    Args:
        world: The console, whose store has the servers (``tests.support.node_teams_api.fleet``).
        monkeypatch: Patching helper.

    Returns:
        The bridge; every server runs the release that reads what the central says of a person.
    """
    bridge = Bridge(world, get_token_manager().create_fleet_token("fleet-hub")["token"])
    monkeypatch.setattr(
        node_proxy,
        "_new_client",
        lambda upstream, timeout=None: httpx.AsyncClient(
            transport=bridge, base_url="http://127.0.0.1"
        ),
    )
    bridge.runs(INSTANCE_PERMISSIONS_SINCE)
    return bridge
