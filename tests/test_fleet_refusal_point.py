# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A central stops speaking to a server only on the word of the server's fleet admission.

A route answers 401 for its own reasons (a provisioning source's token is not the central's), and a
central that read every 401 as "the server no longer takes my token" stopped speaking to a server
for a call anybody could make. Two rules hold it, read from the code rather than from a list of the
routes there are today:

* the server is recorded as refused in a closed set of places, and the one that reads an HTTP answer
  is ``NodeClient.settle_refusal``, which is handed the answer of the admission's own check;
* a route that does not authenticate through the console (``PUBLIC``) and checks a credential of
  its own is not one a central forwards to: what it asks for is the server's, not the person's.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import httpx
import pytest

from noust.core.exceptions import NodeRefusedError
from noust.fleet import nodes as nodes_module
from noust.fleet.client import ADMISSION_CHECK_PATH
from noust.web.auth import SELF_AUTHENTICATING_PREFIXES, fleet_refusal
from noust.web.permissions import PUBLIC
from noust.web.permissions.registry import route_map
from tests.support.fleet_support import build_fleet

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"

#: Every place that records a server as refused, and why that place may.
MARKS_REFUSED: dict[tuple[str, str], str] = {
    ("fleet/client.py", "mark_refused"): "the one writer, called only by settle_refusal",
    ("fleet/client.py", "settle_refusal"): "the answer of the admission's own check",
    ("fleet/tunnels.py", "_start"): "ssh's own words: the server removed the central's key",
    ("fleet/nodes.py", "test"): "the operator's own check, the call the admission check repeats",
}

#: Routes a central may address that the console's authentication does not cover, and why each
#: never answers 401 about a credential of its own to the fleet token.
PUBLIC_AND_FORWARDED: dict[tuple[str, str], str] = {
    ("GET", "/api/auth/session"): "says who the credential is; the fleet token is one of them",
}


def _marks(node: ast.Call) -> bool:
    function = node.func
    name = function.attr if isinstance(function, ast.Attribute) else getattr(function, "id", "")
    if name == "mark_refused":
        return True
    return (
        name == "set_node_status"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "refused"
    )


def _places_that_mark() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(function):
                if isinstance(call, ast.Call) and _marks(call):
                    found.add((path.relative_to(SRC).as_posix(), function.name))
    return found


def test_a_server_is_recorded_as_refused_only_where_the_table_says() -> None:
    marking = _places_that_mark()
    assert set(MARKS_REFUSED) <= marking, "a place in the table no longer marks: take it off"
    stray = marking - set(MARKS_REFUSED)
    assert not stray, (
        f"{sorted(stray)} record a server as refused. Only its fleet admission says so: hand "
        "NodeClient.settle_refusal the answer to ADMISSION_CHECK_PATH instead."
    )


def test_mark_refused_is_called_only_by_settle_refusal() -> None:
    callers: set[tuple[str, str]] = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for call in ast.walk(function):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "mark_refused"
                ):
                    callers.add((path.relative_to(SRC).as_posix(), function.name))
    assert callers == {("fleet/client.py", "settle_refusal")}


def test_the_admission_check_is_the_operators_check() -> None:
    assert ADMISSION_CHECK_PATH == nodes_module.VERSION_PATH


def _concrete(template: str) -> str:
    return re.sub(r"\{[^/{}]+\}", "x", template)


def test_no_route_with_a_credential_of_its_own_is_forwarded() -> None:
    reached = {
        key
        for key, permission in route_map().items()
        if permission == PUBLIC
        and key[1].startswith(("/api/", "/ws/"))
        and fleet_refusal(key[0], _concrete(key[1])) is None
    }
    assert reached == set(PUBLIC_AND_FORWARDED), (
        "A central would forward these, and they do not authenticate through the console: "
        f"{sorted(reached - set(PUBLIC_AND_FORWARDED))}. When one checks a credential of its own, "
        "put its prefix in SELF_AUTHENTICATING_PREFIXES; when it does not, say why here."
    )


@pytest.mark.parametrize("prefix", SELF_AUTHENTICATING_PREFIXES)
def test_every_prefix_that_authenticates_itself_is_refused_to_a_central(prefix: str) -> None:
    assert fleet_refusal("GET", prefix + "/v2/Users") is not None
    assert fleet_refusal("POST", prefix + "/v2/Users") is not None


class TestTheClient:
    def test_a_routes_own_401_is_that_calls_answer(self, tmp_path: Path) -> None:
        fleet = build_fleet(tmp_path)
        fleet.added()
        fleet.node.responses["/api/scim/v2/Users"] = (401, {"detail": "Authentication failed"})
        client = fleet.manager.client("web-2")

        answer = client.request("GET", "/api/scim/v2/Users")

        assert answer.status_code == 401
        assert fleet.store.get_node("web-2").status != "refused"
        asked = [r.url.path for r in fleet.node.requests]
        assert asked[-2:] == ["/api/scim/v2/Users", ADMISSION_CHECK_PATH]
        assert client.get_json(ADMISSION_CHECK_PATH)["current_version"]

    def test_the_check_carries_no_person(self, tmp_path: Path) -> None:
        fleet = build_fleet(tmp_path)
        fleet.added()
        fleet.node.responses["/api/own"] = (401, {})

        fleet.manager.client("web-2").request(
            "GET", "/api/own", actor="session:ab12", actor_scope="admin", elevated=True
        )

        check = fleet.node.requests[-1]
        assert check.url.path == ADMISSION_CHECK_PATH
        assert check.headers["X-Noust-Actor-Scope"] == "read"
        assert "X-Noust-Actor" not in check.headers
        assert "X-Noust-Elevated" not in check.headers

    def test_a_revoked_token_is_still_recorded(self, tmp_path: Path) -> None:
        fleet = build_fleet(tmp_path)
        fleet.added()
        fleet.node.revoked = True

        with pytest.raises(NodeRefusedError) as caught:
            fleet.manager.client("web-2").request("GET", "/api/apps")

        assert caught.value.status_code == 401
        assert fleet.store.get_node("web-2").status == "refused"

    def test_a_check_that_gets_no_answer_records_nothing(self, tmp_path: Path) -> None:
        fleet = build_fleet(tmp_path)
        fleet.added()
        client = fleet.manager.client("web-2")

        def silent_after_one(request: httpx.Request) -> httpx.Response:
            if request.url.path == ADMISSION_CHECK_PATH:
                raise httpx.ConnectError("gone", request=request)
            return httpx.Response(401, json={})

        client._transport = httpx.MockTransport(silent_after_one)

        assert client.request("GET", "/api/own").status_code == 401
        assert fleet.store.get_node("web-2").status != "refused"
