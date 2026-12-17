# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Routers that only gather other routers, mounted without a copy of every route on the way.

FastAPI 0.101 to 0.12x (what Debian, Ubuntu and the other distributions ship) builds a new
``APIRoute`` each time a route goes through ``include_router``: the validators, the dependency
graph and the response field of every parameter, all again. The API is assembled in three or four
steps (a module's router, the area that gathers it, the aggregate every area joins, the
application), so the same endpoint was built three times and a half and every copy was kept: the
aggregates are module objects that live as long as the process. That was most of what the console
used before it served a request (item 207: 4,041 routes alive for 1,263 endpoints).

A :class:`MountTable` writes down what it was asked to include, and builds nothing. Including it in
the application includes each module's router once, with the prefix, the tags and the dependencies
the aggregates would have given it, in the order FastAPI would have given them. The routes come out
the same, in the same order, so nothing about the API changes (``tests/test_mount_table.py`` holds it
against the aggregate built the old way).

An aggregate that holds routes of its own, or that is given anything but dependencies, is not one
of these and stays an ``APIRouter``: the table refuses what it cannot reproduce exactly.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.params import Depends as DependsParam
from starlette.routing import BaseRoute

from noust.web.api.deps import NoustErrorRoute

#: What an ``include_router`` call may carry. FastAPI has more (``responses``, ``deprecated``,
#: ``default_response_class``...), and each one would have to be merged level by level to come
#: out as the aggregates did: the table says so instead of getting it nearly right.
_INCLUDE_KEYS = frozenset({"prefix", "tags", "dependencies"})


class MountTable(APIRouter):
    """
    An ``APIRouter`` that gathers routers and includes them without building copies of their routes.

    Its ``routes`` are those an ordinary aggregate would have, built the first time somebody asks
    (a test that reads the whole table); the application never asks, it calls :meth:`include_into`.
    """

    def __init__(
        self,
        *,
        dependencies: Sequence[DependsParam] | None = None,
        route_class: Any = None,
    ) -> None:
        """
        Args:
            dependencies: What every route below this table depends on, ahead of its own.
            route_class: Accepted for the routers this one replaces; nothing is built here.
        """
        # Set before Router.__init__ assigns ``routes``: the setter below reads it.
        self._includes: list[tuple[APIRouter, dict[str, Any]]] = []
        self._flat: list[BaseRoute] | None = None
        kwargs: dict[str, Any] = {"dependencies": dependencies}
        if route_class is not None:
            kwargs["route_class"] = route_class
        super().__init__(**kwargs)

    @property
    def routes(self) -> list[BaseRoute]:
        """
        Returns:
            The routes of the aggregate, built on first use and kept until something is included.
        """
        if self._flat is None:
            # A bare container: the routes in it are copies of the module routers' own, whose class
            # include_router keeps, so the class given here never builds one.
            flat = APIRouter(route_class=NoustErrorRoute)
            self.include_into(flat)
            self._flat = flat.routes
        return self._flat

    @routes.setter
    def routes(self, value: list[BaseRoute]) -> None:
        if value:
            raise TypeError("a MountTable has no routes of its own; include routers in it")

    def include_router(self, router: APIRouter, **kwargs: Any) -> None:
        """
        Write down a router to include; nothing is built.

        Args:
            router: The router (or table) to include.
            **kwargs: ``prefix``, ``tags`` and ``dependencies``, as FastAPI takes them.

        Raises:
            TypeError: Anything else, or the table itself.
        """
        unsupported = sorted(set(kwargs) - _INCLUDE_KEYS)
        if unsupported:
            raise TypeError(
                f"MountTable.include_router takes {sorted(_INCLUDE_KEYS)}, not {unsupported}: "
                "use an APIRouter for an aggregate that needs them"
            )
        if router is self:
            raise TypeError("a router cannot include itself")
        self._includes.append((router, kwargs))
        self._flat = None

    def add_api_route(self, *args: Any, **kwargs: Any) -> None:
        """
        Refuse a route of the table's own: it would have to be mounted in order with the includes.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            TypeError: Always.
        """
        raise TypeError(
            "a MountTable holds routers, not routes: declare the route in a module's router"
        )

    def add_api_websocket_route(self, *args: Any, **kwargs: Any) -> None:
        """
        Refuse a WebSocket route of the table's own, for the same reason as a route.

        Args:
            *args: Ignored.
            **kwargs: Ignored.

        Raises:
            TypeError: Always.
        """
        raise TypeError(
            "a MountTable holds routers, not routes: declare the route in a module's router"
        )

    def include_into(
        self,
        target: FastAPI | APIRouter,
        *,
        prefix: str = "",
        tags: Sequence[str] = (),
        dependencies: Sequence[DependsParam] = (),
    ) -> None:
        """
        Include everything the table gathered in ``target``, each router once.

        What FastAPI would have given a route by passing it through each aggregate comes first
        from the outermost: the prefix, the tags and the dependencies of the include, then those
        of the table the include is in (its own dependencies, then the ``include_router`` call's).

        Args:
            target: The application, or the router to mount in.
            prefix: The prefix this table is mounted under.
            tags: The tags of the includes that lead here.
            dependencies: The dependencies of the includes and tables that lead here.
        """
        outer = [*dependencies, *self.dependencies]
        for router, kwargs in self._includes:
            below_prefix = prefix + kwargs.get("prefix", "")
            below_tags = [*tags, *(kwargs.get("tags") or ())]
            below_dependencies = [*outer, *(kwargs.get("dependencies") or ())]
            if isinstance(router, MountTable):
                router.include_into(
                    target, prefix=below_prefix, tags=below_tags, dependencies=below_dependencies
                )
            else:
                target.include_router(
                    router,
                    prefix=below_prefix,
                    tags=below_tags or None,
                    dependencies=below_dependencies or None,
                )
