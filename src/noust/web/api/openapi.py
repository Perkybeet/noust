# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The API's own schema, as JSON.

``FastAPI(openapi_url=None)`` in :mod:`noust.web.server` keeps the schema off
the unauthenticated ``/openapi.json`` FastAPI would otherwise serve by
default - a map of every endpoint on an API that runs systemd as root is not
something an anonymous caller gets for free. This is the same document,
served instead at ``GET /api/openapi.json`` behind the same session or token
every other endpoint requires.

``scripts/export_openapi.py`` calls ``app.openapi()`` directly rather than
this route, so the committed ``panel/openapi.json`` - the one input of the
console's generated types - does not depend on a server listening anywhere.
This route exists for tooling that only has network access, and for an
operator who wants to see what the panel they are running actually exposes.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Request
from fastapi import routing as fastapi_routing
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from noust import __version__
from noust.core.operation_classes import (
    OperationClass,
    Unclassified,
    UnclassifiedOperations,
    classify_parts,
)
from noust.core.plans.registry import PLAN_EXTENSION, PLANNED
from noust.web.api.deps import NoustErrorRoute, require_elevated
from noust.web.auth import require_auth
from noust.web.permissions.enforce import annotate_permissions
from noust.web.versioning import API_VERSION, VERSIONED_PREFIX

router = APIRouter(route_class=NoustErrorRoute)

#: Marks an operation that demands sudo mode. A central reads it from each
#: node's schema and asks for its own operator's confirmation before
#: forwarding, so the node stays the one source of truth for what is
#: destructive, and a central that is older or newer than the node still asks
#: for exactly what that node asks for.
ELEVATION_EXTENSION = "x-noust-requires-elevation"

#: Marks an operation a four-eyes approval rule covers, with the rule's
#: ``action``, ``kind`` and ``when`` (``always`` or the condition on the body).
#: Published whether or not approvals are on here: ``GET /api/approvals/policy``
#: says whether they apply; this says in advance which calls they would hold.
APPROVAL_EXTENSION = "x-noust-requires-approval"


def _dependency_calls(dependant: Dependant) -> Iterator[Callable[..., Any] | None]:
    """
    Walk every dependency a route resolves, however deeply nested.

    Args:
        dependant: FastAPI's dependency graph of a route, which already
            includes the dependencies of every router it was included through.

    Yields:
        The callable of each dependency, depth first.
    """
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from _dependency_calls(dependency)


def api_routes(routes: list[Any]) -> Iterator[Any]:
    """
    Every API route of an application, as the schema sees it.

    FastAPI 0.13x keeps an included router as one opaque node and resolves
    its routes - with the prefixes and dependencies of every router they were
    included through - on demand; ``iter_route_contexts`` is what its own
    schema generator walks. Older releases, the ones Debian and Ubuntu ship,
    flatten ``app.routes`` into plain ``APIRoute`` objects instead.

    Args:
        routes: The application's routes.

    Yields:
        Objects with the ``APIRoute`` interface: ``path_format``,
        ``methods``, ``include_in_schema`` and ``dependant``.
    """
    iterate = getattr(fastapi_routing, "iter_route_contexts", None)
    if iterate is None:
        yield from (route for route in routes if isinstance(route, APIRoute))
        return
    for context in iterate(routes):
        if isinstance(context.original_route, APIRoute):
            yield context


def route_requires_elevation(route: Any) -> bool:
    """
    Report whether a route depends on :func:`~noust.web.api.deps.require_elevated`.

    Read from the dependency graph FastAPI resolves at request time, not from a
    list: a route that gains the dependency is marked the moment it does.

    Args:
        route: An ``APIRoute``, or a route context from :func:`api_routes`.

    Returns:
        True when ``require_elevated`` is anywhere in its dependency graph.
    """
    return any(call is require_elevated for call in _dependency_calls(route.dependant))


def annotate_elevation(schema: dict[str, Any], routes: list[Any]) -> dict[str, Any]:
    """
    Mark every operation whose route requires sudo mode.

    Args:
        schema: The OpenAPI document. Modified in place.
        routes: The application's routes.

    Returns:
        The same document.
    """
    paths: dict[str, Any] = schema.get("paths", {})
    for route in api_routes(routes):
        if not route.include_in_schema:
            continue
        if not route_requires_elevation(route):
            continue
        operations = paths.get(route.path_format, {})
        for method in route.methods:
            operation = operations.get(method.lower())
            if isinstance(operation, dict):
                operation[ELEVATION_EXTENSION] = True
    return schema


def annotate_approval(schema: dict[str, Any], routes: list[Any]) -> dict[str, Any]:
    """
    Mark every operation a second person would have to approve.

    Args:
        schema: The OpenAPI document. Modified in place.
        routes: The application's routes.

    Returns:
        The same document.
    """
    from noust.core.accounts.approvals import route_requirement
    from noust.web.permissions.registry import permission_for_route

    paths: dict[str, Any] = schema.get("paths", {})
    for route in api_routes(routes):
        if not route.include_in_schema:
            continue
        operations = paths.get(route.path_format, {})
        for method in route.methods or ():
            template = str(route.path_format)
            permission = permission_for_route(method, template)
            requirement = route_requirement(method, template, [permission] if permission else [])
            operation = operations.get(method.lower())
            if requirement is not None and isinstance(operation, dict):
                operation[APPROVAL_EXTENSION] = requirement
    return schema


def classify_routes(routes: list[Any]) -> dict[tuple[str, str], OperationClass]:
    """
    Classify every operation of the API from its routes, without building the schema.

    :func:`~noust.core.operation_classes.classify_schema` reads the three facts it judges (the
    permission, sudo mode, the four-eyes rule) from the OpenAPI document; the routes carry the same
    ones, which is where :func:`annotate_permissions`, :func:`annotate_elevation` and
    :func:`annotate_approval` read them from to write the document. The document takes seconds to
    build and stays in memory (item 207), and a table that counts what each permission governs does
    not need it.

    Args:
        routes: The application's routes.

    Returns:
        ``(METHOD, path)`` to its class, for every operation the schema would list.

    Raises:
        UnclassifiedOperations: Naming every operation that could not be, so one run says them all.
    """
    from noust.core.accounts.approvals import route_requirement
    from noust.web.permissions.registry import permission_for_route

    found: dict[tuple[str, str], OperationClass] = {}
    failed: list[str] = []
    for route in api_routes(routes):
        if not route.include_in_schema:
            continue
        template = str(route.path_format)
        elevation = route_requires_elevation(route)
        for method in route.methods or ():
            permission = permission_for_route(method, template)
            requirement = route_requirement(method, template, [permission] if permission else [])
            when = requirement.get("when") if isinstance(requirement, dict) else None
            try:
                found[(method.upper(), template)] = classify_parts(
                    method,
                    template,
                    permission,
                    elevation=elevation,
                    approval=str(when) if when is not None else None,
                )
            except Unclassified as exc:
                failed.append(str(exc))
    if failed:
        raise UnclassifiedOperations(sorted(failed))
    return found


def annotate_plans(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Mark every operation that has a plan with where the plan is.

    The registry (:mod:`noust.core.plans.registry`) lists the operations and the route of each plan;
    this says it in the operation itself, so the console and the built-in assistant know whether an
    operation has a "See what it will do" from the schema alone, as they know whether it needs sudo
    mode. A central reads it from each node's schema: a node that has no plan for an operation does
    not say so, and the console does not offer one there.

    Args:
        schema: The OpenAPI document. Modified in place.

    Returns:
        The same document.
    """
    paths: dict[str, Any] = schema.get("paths", {})
    for planned in PLANNED:
        operation = paths.get(planned.path, {}).get(planned.method.lower())
        if isinstance(operation, dict):
            operation[PLAN_EXTENSION] = {
                "method": planned.plan_method,
                "path": planned.plan_path,
                "operation": planned.key,
            }
    return schema


def annotate_version(schema: dict[str, Any]) -> dict[str, Any]:
    """
    Say which API the document describes and which release serves it.

    ``info.version`` is the API's version (:data:`~noust.web.versioning.API_VERSION`),
    the one a client's compatibility promise is made against. The product's
    version, which moves with every release whether or not the API did, is in
    ``info.x-noust-version``; ``scripts/export_openapi.py`` replaces it with a
    placeholder so the committed file does not change on a release bump.
    ``info.x-noust-api-prefix`` is the address every path below also answers
    at: the document lists the canonical ``/api/...`` paths once, and a client
    that wants the versioned address puts this prefix in their place.

    Args:
        schema: The OpenAPI document. Modified in place.

    Returns:
        The same document.
    """
    info = schema.setdefault("info", {})
    info["version"] = API_VERSION
    info["x-noust-version"] = __version__
    info["x-noust-api-prefix"] = VERSIONED_PREFIX
    return schema


def install_openapi(app: FastAPI) -> None:
    """
    Make ``app.openapi()`` carry the version, elevation, permission, approval and plan extensions.

    Wrapped rather than rebuilt so the document stays FastAPI's own, cached
    exactly as FastAPI caches it, whoever asks: this route, the export
    script or a test. FastAPI keeps the document it builds but takes no lock
    while it builds it, so two requests on a cold application each built the
    whole of it (seconds of work, over a thousand operations) and each took
    twice as long: one build at a time here, and the extensions are added to a
    document once, when it is built, not to the same one on every request.

    Args:
        app: The application.
    """
    build = app.openapi
    lock = threading.Lock()
    annotated: dict[str, Any] | None = None

    def openapi() -> dict[str, Any]:
        """
        Returns:
            The application's OpenAPI document, annotated.
        """
        nonlocal annotated
        with lock:
            schema = build()
            # FastAPI hands back the same document until it is told the routes
            # changed (``app.openapi_schema = None``), and then a new one.
            if schema is not annotated:
                annotate_version(
                    annotate_plans(
                        annotate_approval(
                            annotate_permissions(
                                annotate_elevation(schema, app.routes), app.routes
                            ),
                            app.routes,
                        )
                    )
                )
                annotated = schema
            return schema

    # FastAPI documents overriding app.openapi as the way to customise the
    # schema; mypy objects to assigning to a method, hence setattr.
    setattr(app, "openapi", openapi)  # noqa: B010


@router.get("/openapi.json", response_model=dict[str, Any])
def get_openapi_schema(
    request: Request, session: dict[str, Any] = Depends(require_auth)
) -> dict[str, Any]:
    """
    Serve the application's own OpenAPI document.

    Args:
        request: The incoming request, used to reach the application that
            owns the route table ``app.openapi()`` walks.
        session: Authenticated session, injected. Any credential that clears
            ``require_auth`` may read this; the schema names endpoints and
            shapes, not secrets.

    Returns:
        The OpenAPI document, the same one ``scripts/export_openapi.py``
        writes to ``panel/openapi.json``.
    """
    # Request.app is typed Any by Starlette - it has no way to know the
    # ASGI app in scope["app"] is a FastAPI and not a bare Starlette. The
    # explicit annotation, not a cast, is what tells mypy .openapi() exists
    # and returns dict[str, Any] rather than Any.
    app: FastAPI = request.app
    return app.openapi()
