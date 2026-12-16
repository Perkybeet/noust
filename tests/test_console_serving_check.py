# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A console that listens is not yet a console that works.

On Debian 12 the service started, held its port, and answered 422 to every route: ``noust web
enable`` said "running" and printed a token for it. Starting the console now waits for the
sign-in request the page itself makes (``GET /api/auth/session``) to answer. Down is no
connection, 422 and 5xx; 401, 403 and 404 are a console that answers, and a console that cannot be
spoken to in plain HTTP (the one that serves TLS) is not judged here.
"""

from __future__ import annotations

import http.client
import http.server
import socket
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from noust.core.exceptions import ServiceError
from noust.core.net import ALL_INTERFACES
from noust.core.server_text import ServerText, say
from noust.managers import console_service
from tests.support.console_patch_support import patch_console


def _problem(kind: str, **values: Any) -> ServerText:
    return say(f"web_stack.not_answering_{kind}", unit=console_service.WEB_UNIT_FILE, **values)


class _Manager:
    """The service manager, with a unit that is active and a journal."""

    def __init__(self, journal: str = "Dec 16 uvicorn[1]: started") -> None:
        self.journal = journal

    def get_status(self, unit: str) -> dict[str, Any]:
        return {"active": True, "active_state": "active", "sub_state": "running"}

    def logs(self, unit: str, lines: int = 30) -> str:
        return self.journal


@pytest.fixture
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the wait short and the port held, so a test judges only the request."""
    patch_console(monkeypatch, "SERVICE_START_TIMEOUT", 0.2)
    patch_console(monkeypatch, "SERVICE_POLL_INTERVAL", 0.01)
    patch_console(monkeypatch, "_port_in_use", lambda host, port: True)


def test_a_slow_cold_start_is_waited_for() -> None:
    """
    On a server of the size the requirements recommend (one processor, 2 GB) the console took
    24 seconds to answer after a restart and 36 on the first start after boot, with the machine
    still busy: a wait of 30 reported a console that was only starting as one that had failed.
    """
    from noust.managers import console_service

    assert console_service.SERVICE_START_TIMEOUT >= 90


class TestWaitingForTheSession:
    def test_a_console_that_answers_the_session_is_serving(
        self, quick: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        patch_console(monkeypatch, "_session_problem", lambda host, port: None)

        console_service._wait_until_serving(_Manager(), "127.0.0.1", 8080)

    def test_a_console_that_is_still_loading_is_waited_for(
        self, quick: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answers = iter([_problem("silent"), _problem("status", status=503), None])
        patch_console(monkeypatch, "_session_problem", lambda host, port: next(answers, None))

        console_service._wait_until_serving(_Manager(), "127.0.0.1", 8080)

    def test_one_that_listens_and_answers_422_is_not_serving_and_says_what_to_run(
        self, quick: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        patch_console(
            monkeypatch, "_session_problem", lambda host, port: _problem("status", status=422)
        )

        with pytest.raises(ServiceError) as raised:
            console_service._wait_until_serving(
                _Manager("the journal, verbatim"), "127.0.0.1", 8080
            )

        error = raised.value
        assert error.coded is not None and error.coded.code == "web_stack.not_answering_status"
        assert "answered with 422" in error.message
        assert "noust web install" in error.details
        assert error.output is not None and "the journal, verbatim" in error.output

    def test_the_port_that_is_not_held_still_fails_as_it_did(
        self, quick: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        patch_console(monkeypatch, "_port_in_use", lambda host, port: False)
        patch_console(monkeypatch, "_session_problem", lambda host, port: None)

        with pytest.raises(ServiceError) as raised:
            console_service._wait_until_serving(_Manager(), "127.0.0.1", 8080)

        assert "is not listening after" in raised.value.message


class _Handler(http.server.BaseHTTPRequestHandler):
    status = 200

    def do_GET(self) -> None:
        self.send_response(type(self).status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        return None


@pytest.fixture
def server() -> Iterator[tuple[type[_Handler], int]]:
    """A console that answers the status a test sets, on a free loopback port."""
    handler = type("Handler", (_Handler,), {"status": 200})
    httpd = http.server.HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield handler, httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.allow_sockets
class TestWhatIsDown:
    @pytest.mark.parametrize("status", [200, 204, 301, 401, 403, 404])
    def test_what_answers_is_serving(self, server: tuple[Any, int], status: int) -> None:
        handler, port = server
        handler.status = status

        assert console_service._session_problem("127.0.0.1", port) is None

    @pytest.mark.parametrize("status", [422, 500, 502, 503])
    def test_422_and_the_server_errors_are_down(self, server: tuple[Any, int], status: int) -> None:
        handler, port = server
        handler.status = status

        problem = console_service._session_problem("127.0.0.1", port)

        assert problem is not None and problem.code == "web_stack.not_answering_status"
        assert problem.params["status"] == status

    def test_no_connection_is_down(self) -> None:
        with socket.socket() as taken:
            taken.bind(("127.0.0.1", 0))
            port = taken.getsockname()[1]

        problem = console_service._session_problem("127.0.0.1", port)

        assert problem is not None and problem.code == "web_stack.not_answering_refused"

    def test_a_console_that_does_not_speak_plain_http_is_not_judged(self) -> None:
        # What a console serving TLS does with a plain request: it hangs up.
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)

        def hang_up() -> None:
            connection, _ = listener.accept()
            connection.recv(64)
            connection.close()

        threading.Thread(target=hang_up, daemon=True).start()
        try:
            assert console_service._session_problem("127.0.0.1", listener.getsockname()[1]) is None
        finally:
            listener.close()

    def test_the_request_is_the_one_the_page_makes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[tuple[str, str, str]] = []

        class Recorder:
            def __init__(self, host: str, port: int, timeout: float) -> None:
                self.host = host

            def request(
                self, method: str, path: str, headers: dict[str, str] | None = None
            ) -> None:
                seen.append((self.host, method, path))
                raise ConnectionRefusedError

            def close(self) -> None:
                return None

        monkeypatch.setattr(http.client, "HTTPConnection", Recorder)

        for bound in (ALL_INTERFACES, "::", "[::1]", "10.0.0.5", "127.0.0.1"):
            console_service._session_problem(bound, 8080)

        assert [item[1:] for item in seen] == [("GET", "/api/auth/session")] * 5
        # A wildcard is reached on loopback; an address the console is bound to is reached on it,
        # because a console bound only there does not listen on loopback.
        assert [item[0] for item in seen] == ["127.0.0.1", "::1", "::1", "10.0.0.5", "127.0.0.1"]
