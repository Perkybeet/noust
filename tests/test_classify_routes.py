# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The class of every operation, read from the routes, is the class the schema gives it (item 207).

``classify_schema`` reads the OpenAPI document, which takes seconds to build and stays in memory;
the routes carry the same three facts (permission, sudo mode, four-eyes rule) without it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI

from noust.core.accounts import AuthPolicy
from noust.core.operation_classes import UnclassifiedOperations, classify_schema
from noust.web.api.openapi import classify_routes
from noust.web.auth import SecurityConfig
from noust.web.server import create_app


@pytest.fixture
def app(sandbox: Path, real_config: object) -> FastAPI:
    return create_app(
        SecurityConfig(
            state_dir=sandbox / "state", rate_limit_requests=100_000, auth_policy=AuthPolicy()
        )
    )


def test_every_operation_has_the_class_the_schema_gives_it(app: FastAPI) -> None:
    from_routes = classify_routes(app.routes)

    assert from_routes == classify_schema(app.openapi())
    assert len(from_routes) > 900


def test_reading_the_routes_builds_no_schema(app: FastAPI) -> None:
    classify_routes(app.routes)

    assert app.openapi_schema is None


def test_a_route_with_no_permission_is_named_like_the_schema_names_it() -> None:
    app = FastAPI()

    @app.get("/nobody-said")
    def nobody_said() -> dict[str, str]:
        return {}

    with pytest.raises(UnclassifiedOperations) as refused:
        classify_routes(app.routes)

    assert "GET /nobody-said: it publishes no permission" in str(refused.value)
