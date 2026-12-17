# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which ports the routes of a repository's ``noust.nginx.yaml`` may be sent to.

The file is the repository's, whoever deploys it, so it says which of the application's own ports serves a
path and no other: a port Noust or an operator gave it, one its containers publish, one it answers on. The
rest of the machine (another application, an engine, Docker itself) is sent a prefix by whoever runs it,
with ``noust app policy route``.

:class:`RoutePorts` is the judge ``NginxConfigBuilder.validate`` asks, and every deployer builds one.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from typing import TYPE_CHECKING

from noust.core.store import App
from noust.managers.port_reach import answered_by, is_port_of, ports_given_to
from noust.managers.server.security_sockets import ANY_ADDRESSES
from noust.managers.site_topology import local_ports

if TYPE_CHECKING:
    from noust.core.logger import Logger
    from noust.core.runner import CommandRunner
    from noust.core.store import NoustStore
    from noust.deployers.helpers.compose_ports import PortMapping
    from noust.deployers.helpers.nginx_config import NginxRoute
    from noust.managers.siteconf.tree import Kind
    from noust.managers.webserver import WebServerManager

#: How long an application that just started has to open the other ports its file routes to.
SETTLE_SECONDS = 10

#: The addresses of a published port that a site, which connects to 127.0.0.1, reaches.
_REACHED = frozenset({None, "", "127.0.0.1", "localhost", *ANY_ADDRESSES})


class RoutePorts:
    """
    Judge the port of each route of one application's file.

    Attributes:
        refused: The ports refused so far.
    """

    def __init__(
        self,
        app: App,
        *,
        manager: WebServerManager,
        logger: Logger,
        published: Iterable[PortMapping] = (),
        store: NoustStore | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        """
        Args:
            app: The application; its row, or what is known of one that has none yet.
            manager: The web server its site is in.
            logger: Where a port that is kept is reported.
            published: What the Compose file being deployed publishes.
            store: The store; the process-wide one by default.
            runner: Runs the readings; the process-wide one by default.
        """
        self.refused: set[int] = set()
        self._app = app
        self._manager = manager
        self._logger = logger
        self._declared = frozenset(
            mapping.host_port
            for mapping in published
            if mapping.protocol == "tcp"
            and mapping.host_port is not None
            and mapping.host_ip in _REACHED
        )
        self._store = store
        self._runner = runner

    def __call__(self, route: NginxRoute) -> str | None:
        """
        Say why a route may not be sent to its port.

        Args:
            route: The route, its port a number from 1 to 65535.

        Returns:
            The reason, or None when it may.
        """
        port = route.upstream_port
        if port in ports_given_to(self._app, prefixes=False, store=self._store) or is_port_of(
            port, [self._app], declared=self._declared, store=self._store, runner=self._runner
        ):
            return None
        if port in self._served():
            self._logger.warning(
                f"{route.path} goes to port {port}, which {self._app.domain} does not answer on. It is "
                f"kept because its site already did; give it yourself instead: {self._command(route)}"
            )
            return None
        self.refused.add(port)
        nobody = answered_by(port, [self._app], runner=self._runner) is None
        return (
            (
                f"nothing answers on port {port} yet"
                if nobody
                else f"{self._app.domain} does not answer on port {port}"
            )
            + f". To send the path to something "
            f"else of this server, take the route out of the file and run: {self._command(route)}"
        )

    def _command(self, route: NginxRoute) -> str:
        """Returns: What sends a route's path to its port for whoever runs the server."""
        path = route.path.rstrip("/") or "/PREFIX"
        return (
            f"noust app policy route add {self._app.domain} {path} "
            f"--proxy-port {route.upstream_port}" + (" --strip" if route.strip_prefix else "")
        )

    def _served(self) -> set[int]:
        """Returns: The ports the site Noust wrote for the application goes to now."""
        if not self._manager.site_is_noust(self._app.domain):
            return set()
        text = self._manager.get_site_config(self._app.domain) or ""
        kind: Kind = "apache" if self._manager.backend.name == "apache" else "nginx"
        return local_ports(text, kind)

    def wait(self) -> None:
        """Give what was refused because nothing answered there a moment to answer."""
        for _ in range(SETTLE_SECONDS):
            if all(
                answered_by(port, [self._app], runner=self._runner) is not None
                for port in self.refused
            ):
                return
            time.sleep(1)
