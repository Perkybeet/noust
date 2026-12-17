# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which address and which scheme the console sees, in every way of having one.

Each request goes through the server exactly as ``run_server`` composes it (uvicorn's own layers
included, which a ``TestClient`` over the application alone never sees), from the peer that way of
having a console has, with the headers the proxy in front of it sends. The headers of the two nginx
sites Noust writes are read from their templates, so a change there is a change here.
"""

from __future__ import annotations

import ast
import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import HTTPConnection

from noust.core.config import Config
from noust.web import server
from noust.web.auth import SecurityConfig, connection, get_client_ip
from noust.web.server import SecurityMiddleware, _uvicorn_kwargs, console_config_class

ROOT = Path(__file__).resolve().parent.parent

#: Whoever is at the other end, and the address they would rather be taken for.
CLIENT = "198.51.100.20"
PRETENDED = "203.0.113.7"

HOOK = "/hooks/deploy/shop.example.com"
PAGE = "/api/apps"


async def probe(scope: dict[str, Any], receive: Any, send: Any) -> None:
    """Answer with what the application behind the security layer sees of who called."""
    seen = HTTPConnection(scope)
    body = json.dumps({"address": get_client_ip(seen), "base": str(seen.base_url)}).encode()
    if scope["type"] == "websocket":
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send", "text": body.decode()})
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": body})


@dataclass
class Asked:
    """One request, and what came of it."""

    address: str
    scheme: str
    headers: dict[str, str]


@pytest.fixture
def ask(tmp_path: Path, real_config: Config, monkeypatch: pytest.MonkeyPatch) -> Any:
    """
    Send one request to a console, through everything between the socket and the application.

    Returns:
        A function of the peer, the headers, the path, whether the console serves TLS itself,
        whether it is a WebSocket, and the options the console was started with.
    """
    # A handshake needs a session, and who holds it is not what is asked here.
    monkeypatch.setattr(
        server, "authenticate_connection", lambda seen, ticket=None: {"sub": "someone"}
    )
    monkeypatch.setattr(server, "_websocket_refusal", lambda path, session: None)

    def go(
        peer: str,
        headers: dict[str, str] | None = None,
        *,
        path: str = PAGE,
        tls: bool = False,
        websocket: bool = False,
        **options: Any,
    ) -> Asked:
        config = SecurityConfig(state_dir=tmp_path / "state", rate_limit_enabled=False, **options)
        server.set_security_config(config)
        uvicorn_config = console_config_class()(
            **_uvicorn_kwargs(SecurityMiddleware(probe, config), "127.0.0.1", 8080, None, None)
        )
        uvicorn_config.load()
        sent: list[dict[str, Any]] = []
        scheme = {
            (False, False): "http",
            (False, True): "https",
            (True, False): "ws",
            (True, True): "wss",
        }[websocket, tls]
        scope = {
            "type": "websocket" if websocket else "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": scheme,
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [
                (name.lower().encode(), value.encode())
                for name, value in {"Host": "console.example.com", **(headers or {})}.items()
            ],
            "client": (peer, 51000),
            "server": ("127.0.0.1", 8080),
        }

        async def receive() -> dict[str, Any]:
            return {"type": "websocket.connect"} if websocket else {"type": "http.request"}

        async def send(message: dict[str, Any]) -> None:
            sent.append(dict(message))

        asyncio.run(uvicorn_config.loaded_app(scope, receive, send))
        if websocket:
            assert sent[0]["type"] == "websocket.accept", sent
            answer, answered = json.loads(sent[1]["text"]), {}
        else:
            answer = json.loads(b"".join(m.get("body", b"") for m in sent))
            answered = {k.decode().lower(): v.decode() for k, v in sent[0]["headers"]}
        return Asked(answer["address"], answer["base"].partition("://")[0], answered)

    return go


@pytest.fixture(autouse=True)
def forget_the_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    """The notice about an undeclared proxy is given once in the life of a process."""
    monkeypatch.setattr(connection, "_undeclared_proxy_noted", False)


def through(template: str, sent: dict[str, str] | None = None) -> dict[str, str]:
    """
    Say what nginx passes on, with one of the sites Noust writes over TLS.

    Args:
        template: The site's template.
        sent: The forwarding headers the client itself sent.

    Returns:
        The forwarding headers the console gets.
    """
    text = (ROOT / "src/noust/templates/nginx" / template).read_text()
    theirs = (sent or {}).get("X-Forwarded-For")
    values = {
        "$remote_addr": CLIENT,
        "$proxy_add_x_forwarded_for": f"{theirs}, {CLIENT}" if theirs else CLIENT,
        "$scheme": "https",
    }
    passed = dict(sent or {})
    for name, value in re.findall(r"proxy_set_header (X-[\w-]+) (\S+);", text):
        passed[name] = values[value]
    assert passed["X-Real-IP"] == CLIENT
    return passed


def own_proxy(sent: dict[str, str] | None = None) -> dict[str, str]:
    """What a reverse proxy an operator wrote passes on, with the usual three lines."""
    return through("hooks.conf.j2", sent)


PRETENDING = {
    "X-Forwarded-For": PRETENDED,
    "X-Real-IP": PRETENDED,
    "Forwarded": f"for={PRETENDED}",
}


@dataclass
class Way:
    """
    One way of having a console, and who it takes the caller for.

    Attributes:
        peer: The other end of the TCP connection.
        address: The address the console decides on.
        scheme: The scheme it sees.
        headers: What arrives with a request, whatever the client pretended already in it.
        options: How the console was started.
    """

    peer: str
    address: str
    scheme: str
    headers: dict[str, str] = field(default_factory=dict)
    options: dict[str, Any] = field(default_factory=dict)


NGINX_HERE = {"trusted_proxies": ["127.0.0.1"]}

WAYS = {
    "alone on loopback, or over ssh -L": Way("127.0.0.1", "127.0.0.1", "http"),
    "a program of this machine that pretends": Way("127.0.0.1", "127.0.0.1", "http", PRETENDING),
    "on the network, with its own TLS": Way(CLIENT, CLIENT, "https", options={"tls": True}),
    "on the network, and the client pretends": Way(
        CLIENT, CLIENT, "https", PRETENDING, {"tls": True}
    ),
    "behind the site of console expose": Way(
        "127.0.0.1", CLIENT, "https", through("console.conf.j2"), NGINX_HERE
    ),
    "behind it, and the client pretends": Way(
        "127.0.0.1", CLIENT, "https", through("console.conf.j2", PRETENDING), NGINX_HERE
    ),
    "behind an own proxy here, declared": Way(
        "127.0.0.1", CLIENT, "https", own_proxy(PRETENDING), NGINX_HERE
    ),
    "behind an own proxy elsewhere, declared": Way(
        "10.0.0.2", CLIENT, "https", own_proxy(PRETENDING), {"trusted_proxies": ["10.0.0.0/24"]}
    ),
    "behind an own proxy here, undeclared": Way(
        "127.0.0.1", "127.0.0.1", "https", own_proxy(PRETENDING)
    ),
    "behind an own proxy elsewhere, undeclared": Way(
        "10.0.0.2", "10.0.0.2", "http", own_proxy(PRETENDING)
    ),
    "the central's container, its own TLS": Way(
        "172.17.0.1", "172.17.0.1", "https", PRETENDING, {"tls": True}
    ),
    "a central over the tunnel of the fleet": Way("127.0.0.1", "127.0.0.1", "http"),
}


@pytest.mark.parametrize("websocket", [False, True], ids=["http", "websocket"])
@pytest.mark.parametrize("name", WAYS)
def test_who_is_calling_in_each_way_of_having_a_console(
    ask: Any, name: str, websocket: bool
) -> None:
    way = WAYS[name]

    asked = ask(way.peer, way.headers, websocket=websocket, **way.options)

    secure = {"http": "ws", "https": "wss"} if websocket else {"http": "http", "https": "https"}
    assert (asked.address, asked.scheme) == (way.address, secure[way.scheme])


class TestTheWebhooksSite:
    """``noust web expose-hooks``: nginx here, ``/hooks/`` only, whatever version wrote the site."""

    @pytest.fixture(autouse=True)
    def exposed(self, real_config: Config) -> None:
        # All that version 4.3 and before left for the console to know it by.
        real_config.set("web.hooks_url", "https://hooks.example.com/hooks")

    def test_each_forge_is_counted_by_its_own_address(self, ask: Any) -> None:
        asked = ask("127.0.0.1", through("hooks.conf.j2"), path=HOOK)
        assert (asked.address, asked.scheme) == (CLIENT, "https")

    def test_what_the_sender_says_of_itself_is_not_what_nginx_saw(self, ask: Any) -> None:
        asked = ask("127.0.0.1", through("hooks.conf.j2", PRETENDING), path=HOOK)
        assert asked.address == CLIENT

    @pytest.mark.parametrize(
        "path", [PAGE, "/api/auth/login", "/", "/hooks", "/hooksx/a", "/HOOKS/a", "/events"]
    )
    def test_it_is_believed_on_that_path_and_on_no_other(self, ask: Any, path: str) -> None:
        assert ask("127.0.0.1", through("hooks.conf.j2"), path=path).address == "127.0.0.1"

    def test_only_from_this_machine(self, ask: Any) -> None:
        assert ask("10.0.0.2", PRETENDING, path=HOOK).address == "10.0.0.2"

    def test_a_console_with_no_such_site_believes_nobody_there(
        self, ask: Any, real_config: Config
    ) -> None:
        real_config.set("web.hooks_url", None)
        assert ask("127.0.0.1", through("hooks.conf.j2"), path=HOOK).address == "127.0.0.1"


class TestWhatDependsOnIt:
    def test_the_list_of_addresses_is_not_opened_by_a_header(self, ask: Any) -> None:
        with pytest.raises((KeyError, json.JSONDecodeError)):
            # Refused before the application: the answer is the security layer's.
            ask("127.0.0.1", PRETENDING, ip_whitelist=[PRETENDED])

    def test_hsts_and_the_scheme_follow_a_proxy_here_that_ends_tls(
        self, ask: Any, real_config: Config
    ) -> None:
        real_config.set("web.hsts", "always")
        assert "strict-transport-security" in ask("127.0.0.1", own_proxy()).headers
        assert "strict-transport-security" not in ask("10.0.0.2", own_proxy()).headers
        assert "strict-transport-security" not in ask("127.0.0.1").headers


class TestTheNoticeOfAnUndeclaredProxy:
    def test_it_is_given_once_and_says_what_to_run(
        self, ask: Any, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="noust.web.auth"):
            ask("127.0.0.1", own_proxy())
            ask("127.0.0.1", own_proxy())

        said = [r.getMessage() for r in caplog.records if "--trusted-proxy" in r.getMessage()]
        assert len(said) == 1
        assert "--trusted-proxy 127.0.0.1" in said[0]
        assert CLIENT not in said[0]

    @pytest.mark.parametrize(
        ("peer", "headers", "options"),
        [
            ("127.0.0.1", {}, {}),
            ("127.0.0.1", through("console.conf.j2"), NGINX_HERE),
            (CLIENT, PRETENDING, {}),
        ],
    )
    def test_nobody_else_causes_it(
        self,
        ask: Any,
        caplog: pytest.LogCaptureFixture,
        peer: str,
        headers: dict[str, str],
        options: dict[str, Any],
    ) -> None:
        with caplog.at_level(logging.WARNING, logger="noust.web.auth"):
            ask(peer, headers, **options)
        assert "--trusted-proxy" not in caplog.text


#: Who reads the peer itself, and why that is not deciding who the client is.
READS_THE_PEER = {
    "web/auth/connection.py": "the one answer",
    "web/auth/fleet.py": "a fleet token is for the tunnel: a loopback peer and no forwarding header",
    "web/api/fleet.py": "replays the request in-process, peer and headers, to the same answer",
}

#: Names a request or a handshake goes by in the code of the console.
_REQUESTS = {"request", "connection", "websocket", "ws", "conn", "handshake"}


def test_nobody_else_reads_the_peer_of_a_connection() -> None:
    """``request.client`` is the proxy's address behind one: ask ``get_client_ip``."""
    found = set()
    for path in (ROOT / "src" / "noust" / "web").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            named = (
                isinstance(node, ast.Attribute)
                and node.attr == "client"
                and (
                    (isinstance(node.value, ast.Name) and node.value.id in _REQUESTS)
                    or (isinstance(node.value, ast.Attribute) and node.value.attr in _REQUESTS)
                )
            )
            keyed = (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == "scope"
                and isinstance(node.slice, ast.Constant)
                and node.slice.value == "client"
            )
            if named or keyed:
                found.add(str(path.relative_to(ROOT / "src" / "noust")))
    assert found == set(READS_THE_PEER)


def test_the_headers_that_say_who_the_client_is_are_read_in_one_place() -> None:
    readers = {
        str(path.relative_to(ROOT / "src" / "noust"))
        for path in (ROOT / "src" / "noust" / "web").rglob("*.py")
        if re.search(
            r"headers(?:\.get\(|\[)\s*[\"']x-(?:forwarded-(?:for|proto)|real-ip)[\"']",
            path.read_text(encoding="utf-8"),
            re.IGNORECASE,
        )
    }
    assert readers == {"web/auth/connection.py"}
