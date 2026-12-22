# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The central's side of the fleet: ``/api/nodes`` and the proxy to each node.

The node here is a small ASGI application served by uvicorn on a random
loopback port - the fake end of a tunnel - so every proxied request, stream
and WebSocket crosses a real socket, exactly as it does through ssh. The
central is the real application. The tunnel manager is the only fake between
them: it hands out that port instead of starting ssh.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from noust.core.exceptions import NodeUnreachableError
from noust.core.runner import FakeRunner
from noust.fleet import tunnels as tunnels_module
from noust.fleet.client import ADMISSION_CHECK_PATH
from noust.web import server as server_module
from noust.web.api import node_proxy
from noust.web.api import nodes as nodes_api
from noust.web.api.openapi import ELEVATION_EXTENSION
from noust.web.auth import CSRF_HEADER_NAME, SESSION_COOKIE_NAME
from noust.web.server import create_app, get_token_manager
from tests.support.node_proxy import FLEET_TOKEN, FakeManager, FakeNode, FakeTunnels, ServedNode
from tests.support.web_auth import make_config, read_audit

# ------------------------------------------------------------- the node


# ------------------------------------------------------------ the fleet


@pytest.fixture(scope="module")
def fake_node() -> Iterator[tuple[FakeNode, int]]:
    """
    Yields:
        The fake node and its port, for the whole module.
    """
    node = FakeNode()
    with ServedNode(node) as served:
        yield node, served.port


@pytest.fixture
def node(fake_node: tuple[FakeNode, int]) -> FakeNode:
    """
    Returns:
        The fake node, with what it saw forgotten.
    """
    fake, _ = fake_node
    fake.seen.clear()
    fake.handshakes.clear()
    fake.schema_fetches = 0
    fake.oversized_schema_bytes = None
    fake.revoked = False
    fake.admission_checks = 0
    fake.own_credential = set()
    node_proxy.node_schemas.forget()
    return fake


@pytest.fixture
def manager(fake_node: tuple[FakeNode, int], monkeypatch: pytest.MonkeyPatch) -> FakeManager:
    """
    Returns:
        The registry the central's API uses.
    """
    fake = FakeManager(FakeTunnels(fake_node[1]))
    monkeypatch.setattr(nodes_api, "node_manager", lambda: fake)
    monkeypatch.setattr(nodes_api, "tunnels", lambda: fake.tunnels)
    return fake


@pytest.fixture
def central(sandbox: Path, runner: FakeRunner, manager: FakeManager, node: FakeNode) -> TestClient:
    """
    Returns:
        A client of the central, not signed in.
    """
    app = create_app(make_config(sandbox))
    return TestClient(app, client=("testclient", 50000))


@pytest.fixture
def master(central: TestClient) -> dict[str, str]:
    """
    Returns:
        Headers carrying the central's master token.
    """
    return {"Authorization": f"Bearer {get_token_manager().generate_master_token()}"}


def token_headers(scope: str, name: str) -> dict[str, str]:
    """
    Args:
        scope: The API token's scope.
        name: Its name.

    Returns:
        Headers carrying a new API token of the central.
    """
    issued = get_token_manager().create_api_token(name, scope)
    return {"Authorization": f"Bearer {issued['token']}"}


def sign_in(central: TestClient) -> str:
    """
    Sign the client in with a cookie session.

    Args:
        central: The client.

    Returns:
        The master token, for elevating later.
    """
    master_token = get_token_manager().generate_master_token()
    response = central.post("/api/auth/login", json={"token": master_token})
    assert response.status_code == 200, response.text
    central.headers[CSRF_HEADER_NAME] = response.json()["csrf_token"]
    return master_token


# ------------------------------------------------------------ /api/nodes


class TestRegistry:
    def test_list_with_tunnel_status(self, central: TestClient, master: dict[str, str]) -> None:
        response = central.get("/api/nodes", headers=master)

        assert response.status_code == 200
        (item,) = response.json()["items"]
        assert item["name"] == "web-2"
        assert item["status"] == "reachable"
        assert item["tunnel"]["open"] is True

    def test_one_and_unknown(self, central: TestClient, master: dict[str, str]) -> None:
        assert (
            central.get("/api/nodes/web-2", headers=master).json()["ssh_host"] == "web2.example.com"
        )
        missing = central.get("/api/nodes/web-9", headers=master)
        assert missing.status_code == 404
        assert missing.json()["error"] == "not_found"

    def test_adding_needs_sudo_mode(self, central: TestClient) -> None:
        sign_in(central)

        response = central.post(
            "/api/nodes", json={"name": "web-3", "ssh_target": "web3.example.com", "join_code": "x"}
        )

        assert response.status_code == 403
        assert response.json()["error"] == "elevation_required"

    def test_adding(self, central: TestClient, master: dict[str, str], sandbox: Path) -> None:
        response = central.post(
            "/api/nodes",
            json={"name": "web-3", "ssh_target": "root@web3.example.com", "join_code": "code"},
            headers=master,
        )

        assert response.status_code == 201, response.text
        assert response.json()["name"] == "web-3"
        assert any(
            e["action"] == "fleet.node.add" and e["resource"] == "node:web-3"
            for e in read_audit(sandbox)
        )

    def test_a_policy_blocker_is_a_400_with_its_sentences(
        self, central: TestClient, master: dict[str, str]
    ) -> None:
        response = central.post(
            "/api/nodes",
            json={"name": "web-3", "ssh_target": "web3.example.com", "join_code": "blocked"},
            headers=master,
        )

        assert response.status_code == 400
        assert response.json()["detail"] == "This central cannot register a node yet"
        assert response.json()["hint"] == "Turn on two-factor authentication first."

    def test_an_unreachable_node_is_a_502_with_ssh_verbatim(
        self, central: TestClient, master: dict[str, str]
    ) -> None:
        response = central.post(
            "/api/nodes",
            json={"name": "web-3", "ssh_target": "web3.example.com", "join_code": "unreachable"},
            headers=master,
        )

        assert response.status_code == 502
        body = response.json()
        assert body["error"] == "node_unreachable"
        assert body["output"] == "ssh: connect to host web3.example.com port 22: Connection refused"

    def test_removing(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        response = central.delete("/api/nodes/web-2?revoke=false", headers=master)

        assert response.status_code == 200
        assert response.json()["name"] == "web-2"
        assert manager.removed == [("web-2", False)]

    def test_testing(self, central: TestClient, master: dict[str, str]) -> None:
        response = central.post("/api/nodes/web-2/test", headers=master)

        assert response.status_code == 200
        assert response.json()["reachable"] is True

    def test_the_key_is_admin_only_and_audited(
        self, central: TestClient, master: dict[str, str], sandbox: Path
    ) -> None:
        response = central.get("/api/nodes/web-5/key", headers=master)
        assert response.status_code == 200
        assert response.json()["authorize_command"].startswith("noust fleet authorize")
        assert any(e["action"] == "fleet.node.key" for e in read_audit(sandbox))

        reader = token_headers("read", "dashboard")
        assert central.get("/api/nodes/web-5/key", headers=reader).status_code == 403


# ------------------------------------------------------------ the proxy


def proxied(central: TestClient, method: str, path: str, **kwargs: Any) -> Any:
    """
    Args:
        central: The central's client.
        method: HTTP method.
        path: The node's path after ``/api/``.
        **kwargs: Request arguments.

    Returns:
        The central's response.
    """
    return central.request(method, f"/api/nodes/web-2/api/{path}", **kwargs)


class TestForwarding:
    def test_query_body_and_the_fleet_headers(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        response = proxied(
            central,
            "POST",
            "echo/a/b?x=1&y=two%20words",
            content=b'{"hello": "node"}',
            headers={**master, "content-type": "application/json", "if-none-match": '"v0"'},
        )

        assert response.status_code == 200, response.text
        assert response.json() == {"rest": "a/b", "body": '{"hello": "node"}'}
        (seen,) = node.seen
        assert seen["path"] == "/api/echo/a/b"
        assert seen["query"] == "x=1&y=two%20words"
        assert seen["headers"]["authorization"] == f"Bearer {FLEET_TOKEN}"
        assert seen["headers"]["x-noust-actor"] == "master"
        assert seen["headers"]["x-noust-actor-scope"] == "admin"
        # The master token is exempt from sudo mode on the central.
        assert seen["headers"]["x-noust-elevated"] == "1"
        assert seen["headers"]["content-type"] == "application/json"
        assert seen["headers"]["if-none-match"] == '"v0"'

    def test_a_reboot_asked_through_the_central_is_expected_until_cancelled(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        from noust.core.store import get_store
        from noust.fleet import expected

        get_store().save_node(manager.records["web-2"])

        response = proxied(central, "POST", "server/power/reboot", json={}, headers=master)

        assert response.status_code == 200, response.text
        assert response.json()["scheduled_for"] == "2099-01-01T00:05:00+00:00"
        outage = expected.current("web-2")
        assert outage is not None
        assert outage.due_at == "2099-01-01T00:05:00+00:00"
        assert outage.requested_by == "master"

        cancelled = proxied(central, "DELETE", "server/power/scheduled", headers=master)

        assert cancelled.status_code == 200, cancelled.text
        assert expected.current("web-2") is None

    def test_the_centrals_own_credentials_stay_on_the_central(
        self, central: TestClient, node: FakeNode
    ) -> None:
        sign_in(central)

        response = proxied(
            central, "POST", "echo/x", json={}, headers={"X-Forwarded-For": "1.2.3.4"}
        )

        assert response.status_code == 200, response.text
        headers = node.seen[-1]["headers"]
        assert "cookie" not in headers
        assert CSRF_HEADER_NAME.lower() not in headers
        assert "x-forwarded-for" not in headers
        assert headers["authorization"] == f"Bearer {FLEET_TOKEN}"
        # A cookie session that has not confirmed is not vouched for.
        assert "x-noust-elevated" not in headers
        assert SESSION_COOKIE_NAME not in json.dumps(headers)

    def test_response_headers_are_filtered(
        self, central: TestClient, master: dict[str, str]
    ) -> None:
        response = proxied(central, "GET", "echo/x", headers=master)

        assert "node_session" not in response.headers.get("set-cookie", "")
        assert "x-node-internal" not in response.headers
        assert response.headers["etag"] == '"v1"'
        assert response.headers["content-disposition"] == 'attachment; filename="x.json"'
        # The central's own hardening still applies.
        assert "Content-Security-Policy" in response.headers

    def test_a_node_error_passes_through_verbatim(
        self, central: TestClient, master: dict[str, str]
    ) -> None:
        response = proxied(central, "GET", "fail", headers=master)

        assert response.status_code == 500
        assert response.json()["output"] == "nginx: [emerg] unknown directive"
        assert response.json()["error"] == "sitererror"

    def test_a_node_401_is_never_the_operators_401(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        node.revoked = True

        response = proxied(central, "GET", "echo/x", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_refused"
        assert "Invalid or expired" in response.json()["output"]

    def test_a_routes_own_401_leaves_the_node_in_use(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        response = proxied(central, "GET", "revoked", headers=master)

        assert response.status_code == 403
        assert response.json()["coded"]["code"] == "fleet.route_credential"
        assert "A credential of its own" in response.json()["output"]
        assert node.admission_checks == 1
        assert manager.records["web-2"].status == "reachable"
        assert proxied(central, "GET", "echo/x", headers=master).status_code == 200

    def test_the_admission_is_asked_with_the_token_and_no_person(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        asked: list[dict[str, str]] = []
        original = node_proxy._new_client

        def noting(upstream: Any, timeout: Any = node_proxy.HTTP_TIMEOUT) -> Any:
            client = original(upstream, timeout)

            async def note(request: Any) -> None:
                if request.url.path == ADMISSION_CHECK_PATH:
                    asked.append(dict(request.headers))

            client.event_hooks["request"].append(note)
            return client

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(node_proxy, "_new_client", noting)
            proxied(central, "GET", "revoked", headers=master)

        (headers,) = asked
        assert headers["authorization"] == f"Bearer {FLEET_TOKEN}"
        assert headers["x-noust-actor-scope"] == "read"
        assert not {"x-noust-actor", "x-noust-actor-permissions", "x-noust-elevated"} & set(headers)

    def test_a_node_401_is_recorded_and_the_node_left_alone(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        node.revoked = True
        proxied(central, "GET", "echo/x", headers=master)
        assert manager.records["web-2"].status == "refused"
        seen = len(node.seen)

        # Every later call stops here: a revoked token presented again would
        # only be another failure in the node's audit log.
        response = proxied(central, "GET", "echo/x", headers=master)
        events = central.get("/api/nodes/web-2/events", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_refused"
        assert "noust node test web-2" in response.json()["output"]
        assert events.status_code == 502
        assert len(node.seen) == seen

    def test_a_redirect_stays_behind_the_proxy(
        self, central: TestClient, master: dict[str, str]
    ) -> None:
        response = proxied(central, "GET", "moved", headers=master, follow_redirects=False)

        assert response.status_code == 307
        assert response.headers["location"] == "/api/nodes/web-2/api/echo/landed"

    def test_a_dead_tunnel_is_a_502(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        manager.tunnels.error = NodeUnreachableError(
            "The tunnel to web-2 failed", details="Host key verification failed."
        )

        response = proxied(central, "GET", "echo/x", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_unreachable"
        assert response.json()["output"] == "Host key verification failed."

    def test_a_closed_port_is_a_502(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            manager.tunnels.port = int(probe.getsockname()[1])

        response = proxied(central, "GET", "echo/x", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_unreachable"

    def test_unknown_node(self, central: TestClient, master: dict[str, str]) -> None:
        assert central.get("/api/nodes/nope/api/apps", headers=master).status_code == 404

    def test_what_no_node_accepts_is_refused_here(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        for method, path in (
            ("POST", "auth/tokens"),
            ("POST", "auth/login"),
            ("GET", "nodes"),
            ("GET", "scim/v2/Users"),
            ("GET", "v1/scim/v2/Users"),
        ):
            response = proxied(central, method, path, json={}, headers=master)
            assert response.status_code == 403, path
        assert node.seen == []

    def test_every_mutation_is_audited_on_the_central(
        self, central: TestClient, master: dict[str, str], sandbox: Path
    ) -> None:
        proxied(central, "POST", "echo/x", json={}, headers=master)

        entry = [e for e in read_audit(sandbox) if e["action"] == "api.post"][-1]
        assert entry["resource"] == "/api/nodes/web-2/api/echo/x"
        assert entry["actor"] == "master"


class TestScopes:
    def test_a_read_token_reads_as_read(self, central: TestClient, node: FakeNode) -> None:
        reader = token_headers("read", "dashboard")

        response = proxied(central, "GET", "echo/x", headers=reader)

        assert response.status_code == 200
        assert node.seen[-1]["headers"]["x-noust-actor-scope"] == "read"
        assert node.seen[-1]["headers"]["x-noust-actor"] == "token:dashboard"

    @pytest.mark.parametrize("scope", ["read", "deploy"])
    def test_only_admin_mutates(self, central: TestClient, node: FakeNode, scope: str) -> None:
        response = proxied(
            central, "POST", "echo/x", json={}, headers=token_headers(scope, f"t-{scope}")
        )

        assert response.status_code == 403
        assert node.seen == []

    def test_a_deploy_token_clears_the_proxy_for_a_deploy_scoped_path(
        self, central: TestClient, node: FakeNode
    ) -> None:
        # /api/jobs/update is a deploy-scope path locally; through the proxy
        # it is /api/nodes/web-2/api/jobs/update, and must be judged the
        # same way. The fake node has no such route, so reaching it (a 404
        # from the node, not a 403 from the central) is what proves the
        # scope table matched on the path after the /api/nodes/{node}
        # prefix, not before it.
        response = proxied(
            central, "POST", "jobs/update", json={}, headers=token_headers("deploy", "deployer")
        )

        assert response.status_code == 404, response.text
        assert node.seen == []


class TestElevation:
    def test_an_elevated_operation_needs_the_centrals_sudo_mode(
        self, central: TestClient, node: FakeNode
    ) -> None:
        master_token = sign_in(central)

        refused = proxied(central, "DELETE", "apps/shop.example.com")
        assert refused.status_code == 403
        assert refused.json()["error"] == "elevation_required"
        assert node.seen == []

        assert central.post("/api/auth/elevate", json={"token": master_token}).status_code == 200
        allowed = proxied(central, "DELETE", "apps/shop.example.com")

        assert allowed.status_code == 202, allowed.text
        assert node.seen[-1]["headers"]["x-noust-elevated"] == "1"

    def test_a_plain_read_of_the_same_path_does_not(
        self, central: TestClient, node: FakeNode
    ) -> None:
        sign_in(central)

        assert proxied(central, "GET", "apps/shop.example.com").status_code == 200

    def test_the_schema_is_cached_per_node_version(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        for _ in range(3):
            proxied(central, "GET", "echo/x", headers=master)
        assert node.schema_fetches == 1

        manager.records["web-2"] = replace(manager.records["web-2"], version="3.0.1")
        proxied(central, "GET", "echo/x", headers=master)

        assert node.schema_fetches == 2

    def test_requests_arriving_together_fetch_the_schema_once(
        self, fake_node: tuple[FakeNode, int], node: FakeNode, manager: FakeManager
    ) -> None:
        # A page opened on a node asks it several things at once, on a cold cache.
        upstream = node_proxy.Upstream(base_url=f"http://127.0.0.1:{fake_node[1]}", headers={})
        record = manager.records["web-2"]

        async def together() -> list[node_proxy.NodeSchema]:
            async with node_proxy._new_client(upstream) as client:
                return await asyncio.gather(
                    *(node_proxy.node_schemas.get(record, client, upstream) for _ in range(8))
                )

        schemas = asyncio.run(together())

        assert all(schema is schemas[0] for schema in schemas)
        assert node.schema_fetches == 1

    @pytest.mark.parametrize("revoked", [False, True])
    def test_a_schema_answered_401_asks_the_admission(
        self,
        central: TestClient,
        master: dict[str, str],
        node: FakeNode,
        manager: FakeManager,
        revoked: bool,
    ) -> None:
        node.own_credential = {"/api/openapi.json"}
        node.revoked = revoked

        response = proxied(central, "GET", "echo/x", headers=master)

        assert response.status_code == 502
        assert node.admission_checks == 1
        if revoked:
            assert response.json()["error"] == "node_refused"
            assert manager.records["web-2"].status == "refused"
        else:
            assert response.json()["error"] == "node_unreachable"
            assert manager.records["web-2"].status == "reachable"

    def test_a_schema_over_the_size_cap_is_a_clean_502_not_a_memory_blowout(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        node.oversized_schema_bytes = node_proxy._MAX_SCHEMA_BYTES + 1

        response = proxied(central, "GET", "echo/x", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_unreachable"
        assert node.seen == []

    def test_the_cap_has_ample_headroom_over_nousts_own_schema(self) -> None:
        # Noust's own openapi.json (committed at panel/openapi.json) is what
        # a node this size actually serves; the cap must clear it many times
        # over, not merely exceed it.
        openapi = Path(__file__).resolve().parents[1] / "panel" / "openapi.json"
        assert node_proxy._MAX_SCHEMA_BYTES >= openapi.stat().st_size * 4

    def test_matching_follows_the_nodes_route_order(self) -> None:
        schema = node_proxy.compile_schema(
            {
                "paths": {
                    "/api/apps/import": {"post": {}},
                    "/api/apps/{domain}": {"post": {ELEVATION_EXTENSION: True}, "get": {}},
                    "/api/apps/{domain}/releases/{release}/activate": {"post": {}},
                }
            },
            "3.0.0",
        )

        assert not schema.requires_elevation("POST", "/api/apps/import")
        assert schema.requires_elevation("POST", "/api/apps/shop.example.com")
        assert not schema.requires_elevation("GET", "/api/apps/shop.example.com")
        assert not schema.requires_elevation("POST", "/api/apps/a/releases/b/activate")
        assert not schema.requires_elevation("POST", "/api/apps/a/b")

    def test_a_trailing_or_doubled_slash_matches_the_same_as_the_plain_path(self) -> None:
        schema = node_proxy.compile_schema(
            {"paths": {"/api/apps/{domain}": {"delete": {ELEVATION_EXTENSION: True}}}},
            "3.0.0",
        )

        assert schema.requires_elevation("DELETE", "/api/apps/x")
        assert schema.requires_elevation("DELETE", "/api/apps/x/")
        assert schema.requires_elevation("DELETE", "/api//apps/x")
        assert schema.requires_elevation("DELETE", "/api/apps/x//")


class TestEvents:
    def test_the_nodes_stream_is_relayed(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        with central.stream(
            "GET", "/api/nodes/web-2/events", headers={**master, "Last-Event-ID": "7"}
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())

        assert ": connected" in body
        assert body.count("event: machine") == 3
        seen = node.seen[-1]["headers"]
        assert seen["authorization"] == f"Bearer {FLEET_TOKEN}"
        assert seen["last-event-id"] == "7"

    def test_a_dead_tunnel_is_a_502(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        manager.tunnels.error = NodeUnreachableError(
            "The tunnel to web-2 failed", details="timeout"
        )

        response = central.get("/api/nodes/web-2/events", headers=master)

        assert response.status_code == 502

    def test_a_streams_own_401_leaves_the_node_in_use(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        node.own_credential = {"/events"}

        response = central.get("/api/nodes/web-2/events", headers=master)

        assert response.status_code == 403
        assert response.json()["coded"]["code"] == "fleet.route_credential"
        assert manager.records["web-2"].status == "reachable"
        assert manager.tunnels.leases == 0

    def test_a_revoked_token_on_the_stream_is_recorded(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        node.revoked = True

        response = central.get("/api/nodes/web-2/events", headers=master)

        assert response.status_code == 502
        assert response.json()["error"] == "node_refused"
        assert manager.records["web-2"].status == "refused"
        assert manager.tunnels.leases == 0

    def test_the_stream_leases_the_tunnel_while_it_runs(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        before = manager.tunnels.leased
        # The test client runs the stream to its end before handing it over,
        # so what is observable is that a lease was taken and returned.
        with central.stream("GET", "/api/nodes/web-2/events", headers=master) as response:
            assert response.status_code == 200
            "".join(response.iter_text())

        assert manager.tunnels.leased == before + 1
        assert manager.tunnels.leases == 0

    def test_a_plain_call_takes_no_lease(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        before = manager.tunnels.leased
        proxied(central, "GET", "echo/x", headers=master)
        assert manager.tunnels.leased == before


class TestWebSockets:
    def test_a_round_trip(
        self, central: TestClient, master: dict[str, str], node: FakeNode, manager: FakeManager
    ) -> None:
        leased = manager.tunnels.leased
        with central.websocket_connect(
            "/ws/nodes/web-2/echo?ticket=central-only&lines=5", headers=master
        ) as ws:
            first = json.loads(ws.receive_text())
            ws.send_text("hello")
            assert ws.receive_text() == "echo:hello"

        assert first == {"query": "lines=5"}
        (handshake,) = node.handshakes
        assert handshake["authorization"] == f"Bearer {FLEET_TOKEN}"
        # The socket held the tunnel for its whole life, and gave it back.
        assert manager.tunnels.leased == leased + 1
        assert manager.tunnels.leases == 0
        assert handshake["x-noust-actor"] == "master"
        assert "cookie" not in handshake

    def test_the_nodes_close_code_reaches_the_browser(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        with central.websocket_connect("/ws/nodes/web-2/echo", headers=master) as ws:
            ws.receive_text()
            ws.send_text("close-4003")
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()

        assert closed.value.code == 4003

    def test_the_subprotocol_is_answered_here(self, central: TestClient, node: FakeNode) -> None:
        token = get_token_manager().generate_master_token()
        with central.websocket_connect(
            "/ws/nodes/web-2/echo", subprotocols=["wasm.auth", f"wasm.token.{token}"]
        ) as ws:
            assert ws.accepted_subprotocol == "wasm.auth"
            ws.receive_text()

        assert "sec-websocket-protocol" not in node.handshakes[-1]

    def test_an_unknown_node(self, central: TestClient, master: dict[str, str]) -> None:
        with central.websocket_connect("/ws/nodes/nope/echo", headers=master) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()

        assert closed.value.code == 4404

    def test_an_unreachable_node(
        self, central: TestClient, master: dict[str, str], manager: FakeManager
    ) -> None:
        manager.tunnels.error = NodeUnreachableError(
            "The tunnel to web-2 failed", details="refused"
        )

        with central.websocket_connect("/ws/nodes/web-2/echo", headers=master) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()

        assert closed.value.code == 4502

    def test_anonymous_is_refused(self, central: TestClient) -> None:
        with pytest.raises(WebSocketDisconnect) as refused:
            with central.websocket_connect("/ws/nodes/web-2/echo"):
                pass

        assert refused.value.code == 4401

    def test_a_refused_handshake_says_so(
        self, central: TestClient, master: dict[str, str], node: FakeNode
    ) -> None:
        with central.websocket_connect("/ws/nodes/web-2/refuse", headers=master) as ws:
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()

        assert closed.value.code == 4403

    @pytest.mark.parametrize("revoked", [False, True])
    def test_a_handshake_answered_401_asks_the_admission(
        self,
        central: TestClient,
        master: dict[str, str],
        node: FakeNode,
        manager: FakeManager,
        monkeypatch: pytest.MonkeyPatch,
        revoked: bool,
    ) -> None:
        from websockets.exceptions import InvalidHandshake

        class Refused(InvalidHandshake):
            status_code = 401

        async def refuses(url: str, headers: dict[str, str]) -> Any:
            raise Refused()

        monkeypatch.setattr(node_proxy, "connect_node_websocket", refuses)
        node.revoked = revoked

        with pytest.raises(WebSocketDisconnect):
            with central.websocket_connect("/ws/nodes/web-2/echo", headers=master) as ws:
                ws.receive_text()

        assert node.admission_checks == 1
        assert manager.records["web-2"].status == ("refused" if revoked else "reachable")

    @pytest.mark.filterwarnings("ignore::DeprecationWarning")
    def test_the_legacy_client_debian_ships_relays_too(
        self,
        central: TestClient,
        master: dict[str, str],
        node: FakeNode,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # websockets 10.x, as Debian 12 and Ubuntu 24.04 ship it, has no
        # websockets.asyncio; a None entry makes the import fail the same way.
        monkeypatch.setitem(sys.modules, "websockets.asyncio.client", None)

        with central.websocket_connect("/ws/nodes/web-2/echo", headers=master) as ws:
            ws.receive_text()
            ws.send_text("old")
            assert ws.receive_text() == "echo:old"
            ws.send_text("close-4001")
            with pytest.raises(WebSocketDisconnect) as closed:
                ws.receive_text()

        assert closed.value.code == 4001
        assert node.handshakes[-1]["authorization"] == f"Bearer {FLEET_TOKEN}"

    def test_the_relay_maps_close_codes(self) -> None:
        assert node_proxy.relayable_close_code(4003) == 4003
        assert node_proxy.relayable_close_code(1000) == 1000
        assert node_proxy.relayable_close_code(1005) == 1000
        assert node_proxy.relayable_close_code(1006) == 1011
        assert node_proxy.relayable_close_code(None) == 1011

    def test_an_unexpected_relay_error_is_logged_not_swallowed(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """
        asyncio.gather(..., return_exceptions=True) in _pump's finally block
        collects every task's outcome so cancelling the others cannot raise
        past it; that must not mean a real bug in the relay (anything but
        the ConnectionClosed each task already handles, or the
        CancelledError cancelling its siblings causes) vanishes silently.
        """

        class BoomUpstream:
            close_code = None
            close_reason = None

            def __aiter__(self) -> BoomUpstream:
                return self

            async def __anext__(self) -> str:
                raise RuntimeError("boom from the node")

            async def send(self, message: str | bytes) -> None:
                pass

            async def close(self, code: int = 1000, reason: str = "") -> None:
                pass

        class _State:
            name = "CONNECTED"

        class HangingBrowserSocket:
            client_state = _State()

            async def receive(self) -> dict[str, Any]:
                await asyncio.sleep(60)
                raise AssertionError("never reached")

            async def accept(self) -> None:
                pass

            async def close(self, code: int = 1000, reason: str = "") -> None:
                pass

        async def exercise() -> None:
            await node_proxy._pump(
                cast(WebSocket, HangingBrowserSocket()),
                cast(node_proxy.NodeSocket, BoomUpstream()),
                {},
            )

        with caplog.at_level("WARNING", logger="noust.web.api.node_proxy"):
            asyncio.run(exercise())

        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        # Only the one genuine failure is logged, not the two siblings
        # asyncio.CancelledError leaves behind when it cancels them.
        assert len(warnings) == 1
        record = warnings[0]
        exc_text = str(record.exc_info[1]) if record.exc_info else ""
        assert "boom from the node" in (record.getMessage() + exc_text)


def test_stopping_the_server_closes_every_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    from noust.core import sealing
    from tests.support.web_shutdown import _quiet_lifespan

    _quiet_lifespan(monkeypatch)
    removed: list[Path] = []
    monkeypatch.setattr(sealing, "remove_plaintext_copies", removed.append)
    fake = FakeTunnels(1)
    tunnels_module.set_tunnels(fake)  # type: ignore[arg-type]
    try:

        async def exercise() -> None:
            async with server_module.lifespan(FastAPI()):
                assert fake.closed_all is False

        asyncio.run(exercise())
    finally:
        tunnels_module.set_tunnels(None)

    assert fake.closed_all is True
    # The decrypted copies a sealed store handed ssh go with the process.
    assert len(removed) == 1


class TestForwardedIdentityNeverWidens:
    """Security review 3.1, finding 4: a narrowed token is not its owner on a node."""

    def payload(self, permissions: frozenset[str], role: str = "admin") -> dict[str, Any]:
        from noust.web.permissions.roles import legacy_scope

        return {
            "type": "api_token",
            "sid": "token:ci",
            "token_name": "ci",
            "role": role,
            "owner_account_id": 1,
            "permissions": permissions,
            "scope": legacy_scope(permissions),
            "elevation_exempt": True,
            "ip": "127.0.0.1",
        }

    def test_a_viewer_token_of_an_admin_is_a_viewer_on_the_node(self) -> None:
        from noust.web.permissions.roles import VIEWER

        identity = node_proxy.forwarded_identity(self.payload(VIEWER))
        assert identity["actor_role"] == "viewer"
        assert identity["actor_scope"] == "read"

    def test_a_token_missing_one_admin_permission_is_not_admin(self) -> None:
        from noust.web.permissions.roles import ADMIN

        identity = node_proxy.forwarded_identity(self.payload(ADMIN - {"root_equivalent"}))
        assert identity["actor_role"] == "operator"

    def test_a_full_admin_is_still_admin(self) -> None:
        from noust.web.permissions.roles import permissions_for_role

        # What an administrator holds is this server's decision, so the token is the whole role.
        held = permissions_for_role("admin")
        assert node_proxy.forwarded_identity(self.payload(held))["actor_role"] == "admin"

    def test_where_the_administrator_is_saved_split_it_is_the_admin_of_that_matrix(self) -> None:
        from noust.core.access.role_manager import RoleManager
        from noust.web.permissions.roles import ADMIN

        RoleManager().update("admin", permissions=sorted(ADMIN))

        assert node_proxy.forwarded_identity(self.payload(ADMIN))["actor_role"] == "admin"

    def test_an_admin_without_the_governance_permissions_is_not_one_where_admin_holds_them(
        self,
    ) -> None:
        from noust.web.permissions.roles import ADMIN

        # The ENS matrix's administrator is short of what this server's administrator holds.
        assert node_proxy.forwarded_identity(self.payload(ADMIN))["actor_role"] == "operator"

    def test_the_permissions_a_person_holds_travel_with_the_name(self) -> None:
        from noust.web.permissions.roles import OPERATOR

        identity = node_proxy.forwarded_identity(self.payload(OPERATOR, role="operator"))

        # A role the operator edited means its own on the central: the node is told what it holds.
        assert identity["actor_permissions"] == sorted(OPERATOR)
        assert identity["actor_role"] == "operator"

    def test_a_narrowed_token_forwards_what_it_holds_and_not_what_its_owner_does(self) -> None:
        from noust.web.permissions.roles import VIEWER

        identity = node_proxy.forwarded_identity(self.payload(VIEWER | {"apps.deploy"}))

        assert identity["actor_permissions"] == sorted(VIEWER | {"apps.deploy"})

    def test_a_person_with_several_roles_is_the_widest_role_that_fits_and_all_they_hold(
        self,
    ) -> None:
        from noust.web.permissions.roles import OPERATOR

        held = OPERATOR | {"databases.write"}
        identity = node_proxy.forwarded_identity(self.payload(held, role="viewer"))

        # A node before 4.1 reads the name; the one that reads permissions gets the rest.
        assert identity["actor_role"] == "operator"
        assert "databases.write" in identity["actor_permissions"]

    def test_the_owner_is_forwarded_as_the_widest_role_a_node_before_4_1_knows(self) -> None:
        from noust.web.permissions import ALL_PERMISSIONS

        identity = node_proxy.forwarded_identity(self.payload(ALL_PERMISSIONS, role="viewer"))

        assert identity["actor_role"] == "admin"
        assert identity["actor_permissions"] == sorted(ALL_PERMISSIONS)

    def test_a_credential_that_is_no_account_forwards_no_permissions(self) -> None:
        payload = self.payload(frozenset({"apps.read"}))
        del payload["role"]

        identity = node_proxy.forwarded_identity(payload)

        assert identity["actor_role"] is None and identity["actor_permissions"] is None


def test_a_rehearsing_central_forwards_reads_and_no_change(
    central: TestClient, node: FakeNode, master: dict[str, str]
) -> None:
    from noust.core.fs import DryRunFileSystem, set_fs

    rehearsal = DryRunFileSystem()
    set_fs(rehearsal)
    try:
        read = proxied(central, "GET", "echo/x", headers=master)
        change = proxied(central, "POST", "echo/x", json={}, headers=master)
    finally:
        set_fs(None)

    assert read.status_code == 200
    assert [seen["method"] for seen in node.seen] == ["GET"]
    assert change.status_code >= 400
    assert change.json()["error"] == "rehearsal.withheld" or "was not sent" in change.text
    assert "would send POST to 127.0.0.1" in rehearsal.skipped


@pytest.mark.parametrize("name", ["", ".", "..", "shop\n", "shop\x00"])
def test_a_name_that_is_not_one_part_of_a_path_is_not_asked_about(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The node is asked only for one of its applications, never for what is beside them."""

    def nobody(_upstream: object) -> None:
        raise AssertionError("the node was asked")

    monkeypatch.setattr(node_proxy, "_new_client", nobody)

    assert asyncio.run(node_proxy._is_an_application(None, name)) is False  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("name", "asked"),
    [
        ("shop.example.com", b"/api/apps/shop.example.com"),
        ("../system", b"/api/apps/..%2Fsystem"),
    ],
)
def test_a_name_is_asked_about_as_one_part_of_the_path(
    name: str, asked: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slash in a name does not make two parts of it."""
    seen: list[bytes] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.raw_path)
        return httpx.Response(200)

    monkeypatch.setattr(
        node_proxy,
        "_new_client",
        lambda _upstream: httpx.AsyncClient(
            base_url="http://node", transport=httpx.MockTransport(answer)
        ),
    )
    upstream = node_proxy.Upstream(base_url="http://node", headers={})

    assert asyncio.run(node_proxy._is_an_application(upstream, name)) is True
    assert seen == [asked]
