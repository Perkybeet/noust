# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A request to a host somebody typed goes to the addresses the host was judged by.

The resolver of these tests answers with something else each time it is asked, as a name server
may, and what is asserted is the address that was dialled. The servers are this test's own, on
loopback, behind a ``create_connection`` that takes a public address to them.
"""

from __future__ import annotations

import ast
import http.server
import socket
import ssl
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.core import notifier, outbound, package_index
from noust.core.config import Config
from noust.core.exceptions import SourceError
from noust.managers import domain_registration
from noust.managers import source_manager as sm

pytestmark = pytest.mark.allow_sockets

PUBLIC = "93.184.216.34"
OTHER_PUBLIC = "93.184.216.35"

SRC = Path(__file__).resolve().parent.parent / "src" / "noust"


class Net:
    """What the resolver answers and where the connections went."""

    def __init__(self) -> None:
        self.answers: dict[str, list[str]] = {}
        self.asked: list[str] = []
        self.dialled: list[tuple[str, int]] = []
        self.port = 0

    def says(self, host: str, *addresses: str) -> None:
        """Answer these, one look after another, and the last one from then on."""
        self.answers[host] = list(addresses)

    def resolve(self, host: str) -> tuple[str, ...]:
        self.asked.append(host)
        told = self.answers.get(host)
        if told is None:
            return (host,)
        return (told.pop(0) if len(told) > 1 else told[0],)


class Site(http.server.BaseHTTPRequestHandler):
    """Answers what its server was told, and remembers the Host it was asked for."""

    def _answer(self) -> None:
        self.server.hosts.append(self.headers.get("Host"))  # type: ignore[attr-defined]
        location = self.server.redirects.get(self.path)  # type: ignore[attr-defined]
        self.send_response(302 if location else 200)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    do_GET = do_POST = _answer

    def log_message(self, *args: object) -> None:
        return


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    found = Net()
    real = socket.create_connection

    def create(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        found.dialled.append(address)
        return real(("127.0.0.1", found.port), *args, **kwargs)

    monkeypatch.setattr(outbound, "resolve_host", found.resolve)
    monkeypatch.setattr(socket, "create_connection", create)
    for name in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
    return found


@pytest.fixture
def site(net: Net) -> Iterator[http.server.HTTPServer]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    server.hosts = []  # type: ignore[attr-defined]
    server.redirects = {}  # type: ignore[attr-defined]
    net.port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Config]:
    monkeypatch.setattr("noust.core.config.DEFAULT_CONFIG_PATH", tmp_path / "config.yaml")
    Config.reset_instance()
    yield Config()
    Config.reset_instance()


def notify(url: str) -> bytes:
    return notifier.send_guarded(urllib.request.Request(url, data=b"{}"), Config())


def download(url: str) -> bytes:
    with sm._open_url(url) as response:
        return response.read()


#: Every feature that sends a request of its own to a host that is judged, over plain http.
SENDERS: dict[str, Callable[[str], bytes]] = {"notifier": notify, "archive": download}


@pytest.mark.parametrize("sender", SENDERS)
class TestWhereTheConnectionGoes:
    def test_a_public_name_is_reached_under_its_own_name(
        self, sender: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("hooks.example.com", PUBLIC)

        assert SENDERS[sender]("http://hooks.example.com/x") == b"ok"

        assert net.dialled == [(PUBLIC, 80)]
        assert site.hosts == ["hooks.example.com"]

    @pytest.mark.parametrize("inside", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"])
    def test_a_name_that_answers_something_else_the_second_time_is_not_connected_to(
        self, sender: str, inside: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("hooks.example.com", PUBLIC, inside)

        with pytest.raises((ValueError, SourceError), match="Refusing"):
            SENDERS[sender]("http://hooks.example.com/x")

        assert net.dialled == []
        assert site.hosts == []

    def test_what_is_dialled_is_what_the_last_look_was_told(
        self, sender: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("hooks.example.com", PUBLIC, OTHER_PUBLIC, "127.0.0.1")

        SENDERS[sender]("http://hooks.example.com:8080/x")

        assert net.dialled == [(OTHER_PUBLIC, 8080)]

    def test_each_redirect_is_judged_when_it_is_connected_to(
        self, sender: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("hooks.example.com", PUBLIC)
        net.says("moved.example.com", PUBLIC, "10.0.0.5")
        site.redirects["/x"] = "http://moved.example.com/y"

        with pytest.raises((ValueError, SourceError), match=r"10\.0\.0\.5"):
            SENDERS[sender]("http://hooks.example.com/x")

        assert net.dialled == [(PUBLIC, 80)]

    def test_a_redirect_to_another_public_host_is_followed(
        self, sender: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("hooks.example.com", PUBLIC)
        net.says("moved.example.com", OTHER_PUBLIC)
        site.redirects["/x"] = "http://moved.example.com/y"

        SENDERS[sender]("http://hooks.example.com/x")

        assert net.dialled == [(PUBLIC, 80), (OTHER_PUBLIC, 80)]
        assert site.hosts == ["hooks.example.com", "moved.example.com"]

    def test_a_host_the_operator_named_is_reached_inside(
        self, sender: str, net: Net, site: Any, config: Config
    ) -> None:
        net.says("nas.lan", "192.168.1.5")
        config.set("security.allow_private_hosts", ["nas.lan"])

        SENDERS[sender]("http://nas.lan:9000/x")

        assert net.dialled == [("192.168.1.5", 9000)]

    def test_a_server_behind_a_proxy_goes_out_through_it(
        self,
        sender: str,
        net: Net,
        site: Any,
        config: Config,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        net.says("hooks.example.com", PUBLIC)
        monkeypatch.setenv("http_proxy", "http://10.0.0.1:3128")

        SENDERS[sender]("http://hooks.example.com/x")

        assert net.dialled == [("10.0.0.1", 3128)]


def test_another_address_of_the_name_is_tried_when_the_first_does_not_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tried: list[str] = []

    def create(address: tuple[str, int], *args: Any) -> Any:
        tried.append(address[0])
        if address[0] == "2001:db8::1":
            raise OSError("Network is unreachable")
        return "socket"

    monkeypatch.setattr(socket, "create_connection", create)

    assert outbound.dial(("2001:db8::1", PUBLIC), 443, 5) == "socket"
    assert tried == ["2001:db8::1", PUBLIC]


def test_the_addresses_keep_the_order_the_system_prefers(monkeypatch: pytest.MonkeyPatch) -> None:
    infos = [(0, 0, 0, "", (a, 0)) for a in (PUBLIC, "2001:db8::1", PUBLIC, "1.2.3.4")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: infos)

    assert outbound.resolve_host("example.com") == (PUBLIC, "2001:db8::1", "1.2.3.4")


@pytest.fixture
def certificate(tmp_path: Path) -> Path:
    """A certificate of ``index.example.com`` that is its own authority."""
    target = tmp_path / "site.pem"
    subprocess.run(
        [
            *("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"),
            *("-subj", "/CN=index.example.com"),
            *("-addext", "subjectAltName=DNS:index.example.com"),
            *("-keyout", str(target), "-out", str(tmp_path / "cert.pem")),
        ],
        check=True,
        capture_output=True,
    )
    target.write_bytes(target.read_bytes() + (tmp_path / "cert.pem").read_bytes())
    return target


def ask_registry(url: str) -> bytes:
    with domain_registration._real_opener(urllib.request.Request(url), 5) as response:
        return response.read(100)


@pytest.mark.allow_subprocess
@pytest.mark.parametrize("ask", [package_index.fetch, ask_registry, download, notify])
class TestOverTls:
    @pytest.fixture(autouse=True)
    def secure(
        self, net: Net, site: Any, certificate: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(certificate)
        site.socket = server.wrap_socket(site.socket, server_side=True)
        trusting = ssl.create_default_context

        def trust(*args: Any, **kwargs: Any) -> ssl.SSLContext:
            return trusting(cafile=str(certificate))

        monkeypatch.setattr(ssl, "create_default_context", trust)

    def test_the_certificate_is_the_names_and_the_address_the_judged_one(
        self, ask: Callable[[str], bytes], net: Net, config: Config
    ) -> None:
        net.says("index.example.com", PUBLIC)

        assert ask("https://index.example.com/x") == b"ok"
        assert net.dialled == [(PUBLIC, 443)]

    def test_a_certificate_of_another_name_is_refused(
        self, ask: Callable[[str], bytes], net: Net, config: Config
    ) -> None:
        net.says("other.example.com", PUBLIC)

        with pytest.raises((urllib.error.URLError, SourceError, OSError)) as raised:
            ask("https://other.example.com/x")
        assert "certificate" in str(getattr(raised.value, "reason", raised.value)).lower()

    def test_a_name_that_moves_inside_is_not_connected_to(
        self, ask: Callable[[str], bytes], net: Net, config: Config
    ) -> None:
        net.says("index.example.com", PUBLIC, "127.0.0.1")
        if ask is ask_registry:
            net.resolve("index.example.com")  # what DomainRegistrations asks before it opens

        with pytest.raises((ValueError, SourceError)):
            ask("https://index.example.com/x")
        assert net.dialled == []


#: The modules that open a request with urllib's own opener, and why its host is not judged by
#: ``core/outbound.py``. A new one goes through ``outbound.judged_opener``.
OWN_OPENERS = {
    "client/api.py": "a laptop's client of the server its user names",
    "core/accounts/oidc_client.py": "the identity provider the server's administrator configured",
    "core/variables/providers.py": "the secret manager the server's administrator configured",
    "deployers/helpers/health.py": "an application of this server",
    "deployers/importers/remote.py": "the platform the server's administrator imports from",
    "managers/diagnose.py": "an application of this server",
}


def test_a_new_request_goes_out_through_the_judged_opener() -> None:
    found = set()
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("build_opener", "urlopen", "OpenerDirector"):
                found.add(path.relative_to(SRC).as_posix())

    # The door every opener is built on (core/rehearsal_egress.py) builds urllib's openers too.
    assert found - {"core/outbound.py", "core/rehearsal_egress.py"} == set(OWN_OPENERS)
