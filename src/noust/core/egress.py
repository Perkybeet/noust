# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The door a program Noust runs goes out through, when what it connects to was typed by somebody.

A request Noust makes itself is judged where it connects (:func:`noust.core.outbound.judged_opener`).
git is another program: it resolves the name again, follows a redirect, and reads from the repository
the addresses of its submodules and of its large files. :class:`EgressGate` is an HTTP proxy on
loopback that lives as long as one command: the command is given its address in the environment every
HTTP client reads, and each connection it asks for is judged and goes to the addresses that were
judged, whoever named the host.

TLS is the program's: a ``https`` connection is a tunnel of bytes, and the certificate is checked by
the program against the name, as without the gate. The gate answers only to who has the password of its
address, which is made for it and is in the command's environment alone.

On a server that goes out through a proxy of its own (:func:`goes_through_a_proxy`) there is no gate:
the proxy resolves and connects, and what it lets through is its own configuration.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import logging
import os
import secrets
import selectors
import socket
import threading
from collections.abc import Mapping
from types import TracebackType
from urllib.parse import urlsplit

from noust.core.outbound import DestinationRefused, Judge, dial

__all__ = ["EgressGate", "goes_through_a_proxy"]

logger = logging.getLogger(__name__)

#: The variables an HTTP client reads its proxy from.
_PROXY_VARIABLES = ("http_proxy", "https_proxy", "HTTPS_PROXY", "ALL_PROXY", "all_proxy")

#: Longest request head read, in bytes.
_MAX_HEAD = 64 * 1024

#: Seconds a connection to a destination may take, and a client to say what it wants.
_CONNECT_TIMEOUT = 30.0

#: Seconds a tunnel with nothing to say is kept. The command has a deadline of its own.
_IDLE_TIMEOUT = 900.0

_CHUNK = 64 * 1024


def goes_through_a_proxy(environment: Mapping[str, str] | None = None) -> bool:
    """
    Args:
        environment: The variables; the process's own when omitted.

    Returns:
        Whether this server's HTTP requests leave through a proxy named in its environment.
    """
    found = os.environ if environment is None else environment
    return any(found.get(name) for name in _PROXY_VARIABLES)


class _Refused(Exception):
    """A request the gate answers itself, with the status and reason it says."""

    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


def _relay(one: socket.socket, other: socket.socket) -> None:
    """
    Carry bytes both ways until neither side has more.

    Args:
        one: A connected socket.
        other: The one it talks to.
    """
    one.settimeout(_IDLE_TIMEOUT)
    other.settimeout(_IDLE_TIMEOUT)
    peers = {one: other, other: one}
    with selectors.DefaultSelector() as ready:
        for end in peers:
            ready.register(end, selectors.EVENT_READ, end)
        while ready.get_map():
            events = ready.select(_IDLE_TIMEOUT)
            if not events:
                return
            for key, _ in events:
                source: socket.socket = key.data
                data = source.recv(_CHUNK)
                if data:
                    peers[source].sendall(data)
                    continue
                ready.unregister(source)
                with contextlib.suppress(OSError):
                    peers[source].shutdown(socket.SHUT_WR)


class EgressGate:
    """
    An HTTP proxy on loopback for one command, whose connections are judged.

    Attributes:
        refused: The refusals, in order: what the command was told it may not reach.
        failed: ``host: reason`` of each destination that did not answer, which a client of a
            proxy is not told by its own system.
    """

    def __init__(self, judge: Judge) -> None:
        """
        Args:
            judge: Resolves and judges a host, as :func:`noust.core.outbound.judged_addresses`.
        """
        self._judge = judge
        self._password = secrets.token_urlsafe(24)
        self._listener: socket.socket | None = None
        self.refused: list[DestinationRefused] = []
        self.failed: list[str] = []

    def __enter__(self) -> EgressGate:
        """Start answering."""
        self._listener = socket.create_server(("127.0.0.1", 0))
        threading.Thread(target=self._accept, name="noust-egress", daemon=True).start()
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        """Stop answering. A connection that is still open ends with the command that opened it."""
        listener, self._listener = self._listener, None
        if listener is not None:
            # A thread waiting in accept() is woken by the shutdown and not by the close.
            with contextlib.suppress(OSError):
                listener.shutdown(socket.SHUT_RDWR)
            listener.close()

    def environment(self) -> dict[str, str]:
        """
        Returns:
            The variables that send a program's HTTP through the gate, with nothing left out of it.
        """
        if self._listener is None:
            raise RuntimeError("The gate is not open")
        port = self._listener.getsockname()[1]
        address = f"http://noust:{self._password}@127.0.0.1:{port}"
        names = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY")
        return {
            **dict.fromkeys(names, address),
            "no_proxy": "",
            "NO_PROXY": "",
            # Say the password with the first request, instead of after a refusal.
            "GIT_HTTP_PROXY_AUTHMETHOD": "basic",
        }

    def _accept(self) -> None:
        """Answer each connection in a thread of its own."""
        listener = self._listener
        while listener is not None:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            threading.Thread(
                target=self._serve, args=(client,), name="noust-egress-client", daemon=True
            ).start()

    def _serve(self, client: socket.socket) -> None:
        """
        Args:
            client: A connection of the command.
        """
        with client:
            try:
                client.settimeout(_CONNECT_TIMEOUT)
                head, rest = self._read_head(client)
                host, port, first = self._destination(head)
                with self._connect(host, port) as upstream:
                    if first is None:
                        client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                    else:
                        upstream.sendall(first)
                    if rest:
                        upstream.sendall(rest)
                    _relay(client, upstream)
            except _Refused as answer:
                with contextlib.suppress(OSError):
                    client.sendall(
                        f"HTTP/1.1 {answer.status}\r\nContent-Length: 0\r\n"
                        "Connection: close\r\n\r\n".encode("latin-1", "replace")
                    )
            except OSError as exc:
                logger.debug("A connection through the gate ended: %s", exc)

    def _read_head(self, client: socket.socket) -> tuple[list[bytes], bytes]:
        """
        Args:
            client: A connection of the command.

        Returns:
            The lines of the request's head, and what came after it.

        Raises:
            _Refused: The head is longer than one is.
        """
        data = b""
        while b"\r\n\r\n" not in data:
            if len(data) > _MAX_HEAD:
                raise _Refused("431 Request Header Fields Too Large")
            chunk = client.recv(_CHUNK)
            if not chunk:
                raise _Refused("400 Bad Request")
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        return head.split(b"\r\n"), rest

    def _destination(self, head: list[bytes]) -> tuple[str, int, bytes | None]:
        """
        Args:
            head: The lines of a request's head.

        Returns:
            The host, the port, and the head to send there; None for a tunnel.

        Raises:
            _Refused: It does not say the password, or is not a request of a proxy's client.
        """
        fields = [(line.split(b":", 1)[0].strip().lower(), line) for line in head[1:]]
        expected = b"basic " + base64.b64encode(f"noust:{self._password}".encode())
        given = next((line for name, line in fields if name == b"proxy-authorization"), b":")
        scheme, _, said = given.split(b":", 1)[1].strip().partition(b" ")
        if not hmac.compare_digest(scheme.lower() + b" " + said.strip(), expected):
            raise _Refused(
                '407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="noust"'
            )
        try:
            method, target, version = head[0].decode("ascii").split(" ")
            parts = urlsplit(f"//{target}" if method == "CONNECT" else target)
            host, port = parts.hostname, parts.port
        except ValueError:
            raise _Refused("400 Bad Request") from None
        if not host or (method == "CONNECT" and port is None):
            raise _Refused("400 Bad Request")
        if method == "CONNECT":
            return host, port or 443, None
        if parts.scheme != "http":
            raise _Refused("400 Bad Request")
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        dropped = (b"proxy-authorization", b"proxy-connection", b"connection")
        lines = [f"{method} {path} {version}".encode("ascii")]
        lines += [line for name, line in fields if name not in dropped]
        # One request for each connection: the next may be for another host.
        lines += [b"Connection: close", b"", b""]
        return host, port or 80, b"\r\n".join(lines)

    def _connect(self, host: str, port: int) -> socket.socket:
        """
        Args:
            host: The host asked for.
            port: The port.

        Returns:
            A connection to one of the addresses the host was judged by.

        Raises:
            _Refused: It may not be reached, does not resolve or does not answer.
        """
        try:
            return dial(self._judge(host), port, _CONNECT_TIMEOUT)
        except DestinationRefused as exc:
            if exc.reason == "internal":
                self.refused.append(exc)
                raise _Refused("403 Forbidden") from None
            self.failed.append(f"Could not resolve host: {host}")
        except OSError as exc:
            self.failed.append(f"Failed to connect to {host} port {port}: {exc.strerror or exc}")
        raise _Refused("502 Bad Gateway")
