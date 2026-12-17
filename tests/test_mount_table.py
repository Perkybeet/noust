# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A router that only gathers routers mounts them without a copy of every route (item 207).

What the table must do is come out exactly as the aggregate built the old way: the same routes in
the same order, under the same paths, with the same tags and the same dependencies in the same
order. Each case builds one application with plain ``APIRouter`` aggregates, another with tables
in their place, and compares everything a route is made of, and the OpenAPI document it writes.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter, Depends, FastAPI, Header

from noust.web.api.mount_table import MountTable
from noust.web.api.openapi import api_routes


def first(x_first: str | None = Header(default=None)) -> None:
    """A dependency every route below the outer aggregate carries."""


def second(x_second: str | None = Header(default=None)) -> None:
    """A dependency of the inner aggregate."""


def third() -> None:
    """A dependency of one include."""


def own() -> None:
    """A dependency a leaf router declares for its own routes."""


def call_name(call: Callable[..., Any]) -> str:
    return call.__qualname__


def chain(dependant: Any) -> list[str]:
    names: list[str] = []
    for below in dependant.dependencies:
        names.append(call_name(below.call))
        names.extend(chain(below))
    return names


def describe(app: FastAPI) -> list[dict[str, Any]]:
    """Everything the composition decides about each route, in the order the application keeps."""
    described = []
    for route in api_routes(app.routes):
        original = getattr(route, "original_route", route)
        described.append(
            {
                "path": str(route.path_format),
                "methods": sorted(route.methods or ()),
                "name": route.name,
                "tags": list(getattr(route, "tags", None) or getattr(original, "tags", None) or []),
                "dependencies": chain(route.dependant),
            }
        )
    return described


def leaves() -> dict[str, APIRouter]:
    """Three routers of the kind a module declares, built fresh so each application has its own."""
    things = APIRouter(tags=["Own"], dependencies=[Depends(own)])

    @things.get("")
    def list_things() -> list[str]:
        return []

    @things.get("/{name}")
    def get_thing(name: str) -> str:
        return name

    other = APIRouter()

    @other.get("/ping")
    def ping() -> str:
        return "pong"

    @other.post("/ping", tags=["Own route"])
    def ping_back() -> str:
        return "pong"

    lone = APIRouter()

    @lone.get("/lone")
    def lone_route() -> str:
        return "lone"

    return {"things": things, "other": other, "lone": lone}


def aggregate(factory: Callable[..., Any]) -> tuple[Any, Any, Any]:
    """The inner and outer aggregates and the application, with ``factory`` making the aggregates."""
    made = leaves()
    inner = factory(dependencies=[Depends(second)])
    inner.include_router(made["things"], prefix="/things", tags=["Things"])
    inner.include_router(made["other"], prefix="/other", dependencies=[Depends(third)])
    outer = factory(dependencies=[Depends(first)])
    outer.include_router(made["lone"], tags=["Lone"])
    outer.include_router(inner, prefix="/inner", tags=["Inner"])
    outer.include_router(made["other"], prefix="/again", tags=["Again"])
    return inner, outer, made


def built_the_old_way() -> FastAPI:
    _, outer, _ = aggregate(lambda **kwargs: APIRouter(**kwargs))
    app = FastAPI(openapi_url=None)
    app.include_router(outer, prefix="/api")
    return app


def built_with_tables() -> FastAPI:
    _, outer, _ = aggregate(lambda **kwargs: MountTable(**kwargs))
    app = FastAPI(openapi_url=None)
    outer.include_into(app, prefix="/api")
    return app


class TestTheApplicationIsTheSame:
    def test_same_routes_in_the_same_order_with_the_same_dependencies(self) -> None:
        assert describe(built_with_tables()) == describe(built_the_old_way())

    def test_the_dependencies_come_from_the_outside_in(self) -> None:
        by_path = {row["path"]: row["dependencies"] for row in describe(built_with_tables())}

        # the outer aggregate's, the inner's, the include's, then the router's own
        assert by_path["/api/inner/other/ping"] == ["first", "second", "third"]
        assert by_path["/api/inner/things"] == ["first", "second", "own"]
        assert by_path["/api/lone"] == ["first"]
        assert by_path["/api/again/ping"] == ["first"]

    def test_the_tags_come_from_the_outside_in(self) -> None:
        by_path = {
            (row["path"], tuple(row["methods"])): row["tags"]
            for row in describe(built_with_tables())
        }

        assert by_path[("/api/inner/things", ("GET",))] == ["Inner", "Things", "Own"]
        assert by_path[("/api/inner/other/ping", ("POST",))] == ["Inner", "Own route"]
        assert by_path[("/api/lone", ("GET",))] == ["Lone"]

    def test_the_openapi_document_is_the_same_down_to_the_order_of_its_keys(self) -> None:
        old = json.dumps(built_the_old_way().openapi())
        new = json.dumps(built_with_tables().openapi())

        assert new == old

    def test_one_router_included_twice_is_built_twice(self) -> None:
        paths = [row["path"] for row in describe(built_with_tables())]

        assert "/api/inner/other/ping" in paths and "/api/again/ping" in paths


class TestWhatTheTableHolds:
    def test_its_routes_are_those_of_the_aggregate_it_replaces(self) -> None:
        _, old, _ = aggregate(lambda **kwargs: APIRouter(**kwargs))
        _, table, _ = aggregate(lambda **kwargs: MountTable(**kwargs))

        def paths(routes: list[Any]) -> list[tuple[str, list[str]]]:
            return [
                (str(route.path_format), chain(route.dependant)) for route in api_routes(routes)
            ]

        assert paths(table.routes) == paths(old.routes)

    def test_a_router_included_later_is_in_its_routes(self) -> None:
        table = MountTable()
        assert table.routes == []
        late = APIRouter()

        @late.get("/late")
        def late_route() -> None:
            return None

        table.include_router(late, prefix="/x")

        assert [str(route.path_format) for route in api_routes(table.routes)] == ["/x/late"]

    def test_the_table_builds_a_route_once_however_often_it_is_mounted_for_nothing(self) -> None:
        _, table, made = aggregate(lambda **kwargs: MountTable(**kwargs))

        assert table.routes is table.routes
        # the module's routers keep the routes they declared and nothing else
        assert len(made["things"].routes) == 2


class TestWhatTheTableRefuses:
    def test_an_include_with_anything_but_prefix_tags_and_dependencies(self) -> None:
        table = MountTable()

        with pytest.raises(TypeError, match="responses"):
            table.include_router(APIRouter(), responses={404: {"description": "none"}})
        with pytest.raises(TypeError, match="deprecated"):
            table.include_router(APIRouter(), deprecated=True)

    def test_a_route_of_its_own(self) -> None:
        table = MountTable()

        with pytest.raises(TypeError, match="holds routers"):

            @table.get("/own")
            def own_route() -> None:
                return None

    def test_a_websocket_of_its_own(self) -> None:
        table = MountTable()

        with pytest.raises(TypeError, match="holds routers"):

            @table.websocket("/ws")
            async def socket(websocket: Any) -> None:
                return None

    def test_itself(self) -> None:
        table = MountTable()

        with pytest.raises(TypeError, match="itself"):
            table.include_router(table)

    def test_a_prefix_or_tags_of_its_own(self) -> None:
        with pytest.raises(TypeError):
            MountTable(prefix="/x")  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            MountTable(tags=["x"])  # type: ignore[call-arg]
