# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Every HTTP request leaves by one door, and a rehearsal sends no change through it.

A plan or ``--dry-run`` reads the services outside the server and changes nothing there: a request that
reads goes, one declared to read by POST goes, and any other is not sent, said, and refused. The door is
:mod:`noust.core.rehearsal_egress`; the syntax tree of the package is read to find the next module that
opens a request another way.
"""

# The fixtures are imported rather than replicated, so there stays one definition of them.
# ruff: noqa: F811

from __future__ import annotations

import ast
import functools
import io
import urllib.request
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from noust.core import rehearsal_egress
from noust.core.fs import DryRunFileSystem, set_fs
from noust.core.plans import engine
from noust.core.rehearsal_egress import (
    READS_BY_POST,
    WithheldInRehearsal,
    admit,
    build_opener,
    reading,
)
from tests.support.notifier import (  # noqa: F401  (fixtures, found by name)
    config,
    make_event,
    public_dns,
)

SOURCE = Path(__file__).resolve().parents[1] / "src" / "noust"

#: The door itself.
DOOR = "core/rehearsal_egress.py"

#: Modules that open a request without urllib and ask the door themselves, with why.
ADMITS_ITSELF: dict[str, str] = {
    "core/assistant/client.py": "streams a language model's answer over http.client, a read by POST",
    "deployers/helpers/served_probe.py": "asks nginx on loopback over TLS it wraps itself",
    "fleet/client.py": "calls a node's API over its tunnel with httpx",
    "web/api/node_proxy.py": "forwards a call to a node over its tunnel with httpx",
}

#: Modules whose connections are only ever made by an opener that has the door in front, with why.
BEHIND_THE_DOOR: dict[str, str] = {
    "core/outbound.py": "its connections are made by the handlers of judged_opener, built on the door",
}

#: Modules that open a connection to this console in the process, or to a port of this machine, with
#: a method that reads, and send nothing outside it.
THIS_MACHINE: dict[str, str] = {
    "managers/console_service.py": "asks the console it runs here for a session with GET",
    "web/api/fleet.py": "calls the console's own API in the process, over an ASGI transport",
}

#: Modules that still open requests by themselves. The list only gets shorter: a module is taken off
#: when it goes through the door, and a test fails while one that no longer needs it is listed.
STILL_ALONE: frozenset[str] = frozenset(
    {
        "client/api.py",
    }
)

_URLLIB = {"urlopen", "build_opener", "OpenerDirector"}
_HTTP_CLIENT = {"HTTPConnection", "HTTPSConnection"}
_HTTPX = {"Client", "AsyncClient"}


def _annotations(tree: ast.AST) -> set[int]:
    """
    Args:
        tree: A module.

    Returns:
        The nodes that are part of an annotation, which open nothing.
    """
    roots: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.arg | ast.AnnAssign) and node.annotation is not None:
            roots.append(node.annotation)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.returns is not None:
            roots.append(node.returns)
    return {id(inner) for root in roots for inner in ast.walk(root)}


def opens_requests(tree: ast.AST) -> list[str]:
    """
    Find where a module opens an HTTP request by itself.

    Args:
        tree: The module.

    Returns:
        ``line: what`` for each place: urllib's openers, http.client's connections (a subclass
        included) and httpx's clients.
    """
    found: list[str] = []
    skip = _annotations(tree)
    for node in ast.walk(tree):
        if id(node) in skip:  # an annotation opens nothing
            continue
        if isinstance(node, ast.ImportFrom) and node.module in ("urllib.request", "http.client"):
            names = {alias.name for alias in node.names} & (_URLLIB | _HTTP_CLIENT)
            found.extend(f"{node.lineno}: from {node.module} import {name}" for name in names)
        if isinstance(node, ast.Attribute) and node.attr in _URLLIB | _HTTP_CLIENT | _HTTPX:
            owner = ast.unparse(node.value)
            if (
                (owner == "urllib.request" and node.attr in _URLLIB)
                or (owner == "http.client" and node.attr in _HTTP_CLIENT)
                or (owner in ("httpx", "http") and node.attr in _HTTPX)
            ):
                found.append(f"{node.lineno}: {owner}.{node.attr}")
    return found


#: Words a module that opens a request, or declares a read, must contain; the rest is not parsed.
_WORDS = (
    "urlopen",
    "build_opener",
    "OpenerDirector",
    "HTTPConnection",
    "HTTPSConnection",
    "Client",
    "reading(",
)


@functools.cache
def _modules() -> tuple[tuple[str, ast.AST], ...]:
    """
    Returns:
        Every module of the package that names one of :data:`_WORDS`, by its path below it, parsed
        once.
    """
    found = []
    for path in sorted(SOURCE.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if any(word in text for word in _WORDS):
            found.append((path.relative_to(SOURCE).as_posix(), ast.parse(text)))
    return tuple(found)


def _calls_admit(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Call) and ast.unparse(node.func).split(".")[-1] == "admit"
        for node in ast.walk(tree)
    )


def test_every_request_leaves_by_the_door() -> None:
    """The next client that opens a request by itself fails here, until it goes through the door."""
    allowed = {DOOR} | set(ADMITS_ITSELF) | set(BEHIND_THE_DOOR) | set(THIS_MACHINE) | STILL_ALONE
    loose = {
        name: places
        for name, tree in _modules()
        if (places := opens_requests(tree)) and name not in allowed
    }
    assert loose == {}, (
        "Open requests through noust.core.rehearsal_egress (build_opener, urlopen, or admit before "
        f"a request that is not urllib's), so a rehearsal sends no change: {loose}"
    )


def test_the_lists_name_only_modules_that_need_it() -> None:
    opening = {name for name, tree in _modules() if opens_requests(tree)}
    listed = set(ADMITS_ITSELF) | set(BEHIND_THE_DOOR) | set(THIS_MACHINE) | STILL_ALONE
    assert listed - opening == set(), "Take off the lists the modules that no longer open requests"
    assert not (set(ADMITS_ITSELF) & STILL_ALONE)


def test_a_module_that_admits_itself_asks_the_door() -> None:
    trees = dict(_modules())
    assert [name for name in ADMITS_ITSELF if not _calls_admit(trees[name])] == []


def test_the_requests_declared_to_read_are_listed_with_a_reason_and_used() -> None:
    used: set[str] = set()
    for name, tree in _modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or name == DOOR:
                continue
            called = ast.unparse(node.func).split(".")[-1]
            if called == "reading" and node.args and isinstance(node.args[0], ast.Constant):
                used.add(node.args[0].value)
            if called == "admit":
                used.update(
                    keyword.value.value
                    for keyword in node.keywords
                    if keyword.arg == "reads" and isinstance(keyword.value, ast.Constant)
                )
    assert used <= set(READS_BY_POST)
    assert all(len(reason) > 40 for reason in READS_BY_POST.values())


class Answering(urllib.request.BaseHandler):
    """A server behind the opener: it answers 200 and keeps what reached it."""

    # Before urllib's own handlers, so no request reaches the network.
    handler_order = 100

    def __init__(self) -> None:
        self.reached: list[tuple[str, str]] = []

    def https_open(self, request: urllib.request.Request) -> Any:
        self.reached.append((request.get_method(), request.full_url))
        response = urllib.request.addinfourl(io.BytesIO(b"{}"), Message(), request.full_url, 200)
        response.msg = "OK"
        return response

    http_open = https_open


@pytest.fixture
def dry_run() -> Iterator[DryRunFileSystem]:
    filesystem = DryRunFileSystem()
    set_fs(filesystem)
    yield filesystem
    set_fs(None)


def _post(server: Answering, url: str = "https://hooks.example.net/secret-path") -> Any:
    request = urllib.request.Request(url, data=b"{}", method="POST")
    return build_opener(server).open(request, timeout=5)


def test_outside_a_rehearsal_every_request_goes() -> None:
    server = Answering()
    _post(server)
    assert server.reached == [("POST", "https://hooks.example.net/secret-path")]


def test_a_dry_run_reads_and_sends_no_change(dry_run: DryRunFileSystem) -> None:
    server = Answering()
    build_opener(server).open("https://api.example.net/zones", timeout=5)

    with pytest.raises(WithheldInRehearsal) as refused:
        _post(server)

    assert server.reached == [("GET", "https://api.example.net/zones")]
    assert refused.value.coded is not None and refused.value.coded.code == "rehearsal.withheld"
    assert dry_run.skipped == ["would send POST to hooks.example.net"]
    assert "secret-path" not in str(refused.value)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_no_method_that_changes_leaves_a_plan(method: str) -> None:
    server = Answering()
    request = urllib.request.Request("https://api.example.net/servers", data=b"{}", method=method)

    attempt = engine.rehearse(
        lambda: build_opener(server).open(request, timeout=5), scrub=lambda text: text
    )

    assert server.reached == []
    assert attempt.error is not None and attempt.error.coded is not None
    assert attempt.error.coded.code == "rehearsal.withheld"
    assert [said.code for said in attempt.outside] == ["plans.outside.request"]
    assert attempt.outside[0].params["host"] == "api.example.net"


def test_a_request_declared_to_read_goes_in_a_rehearsal(dry_run: DryRunFileSystem) -> None:
    server = Answering()
    with reading("github.installation_token"):
        _post(server, "https://api.github.com/app/installations/1/access_tokens")
    assert len(server.reached) == 1


def test_a_request_not_declared_cannot_be_read() -> None:
    with pytest.raises(ValueError, match="not a request declared"), reading("anything.else"):
        pass


def test_urlopen_goes_through_the_door(
    dry_run: DryRunFileSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[object] = []
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: sent.append(a))

    rehearsal_egress.urlopen("https://api.example.net/zones", timeout=5)
    with pytest.raises(WithheldInRehearsal):
        rehearsal_egress.urlopen("https://hooks.example.net/x", b"{}", timeout=5)
    with pytest.raises(WithheldInRehearsal):
        rehearsal_egress.urlopen(urllib.request.Request("https://h.example.net", method="DELETE"))

    assert len(sent) == 1


def test_a_notice_is_not_sent_by_a_rehearsal_and_the_plan_says_through_which_channel(
    config: Any, public_dns: Any
) -> None:
    from noust.core.notifier import Notifier

    config.set("notifications.channels.webhook.webhook_url", "https://hooks.example.net/x")
    server = Answering()
    notifier = Notifier(
        config, opener=lambda request, timeout=None: build_opener(server).open(request, timeout=5)
    )
    answers: list[str | None] = []

    attempt = engine.rehearse(
        lambda: answers.append(notifier.test_channel("webhook")), scrub=lambda text: text
    )

    assert server.reached == []
    assert answers and answers[0] is not None and "was not sent" in answers[0]
    assert [said.code for said in attempt.outside] == ["plans.outside.notify"]
    assert attempt.outside[0].params == {"kind": "webhook", "channel": "webhook"}


def test_a_request_to_a_typed_host_passes_the_door_too(dry_run: DryRunFileSystem) -> None:
    from noust.core.outbound import judged_opener

    opener = judged_opener(lambda host: ("203.0.113.7",), urllib.request.HTTPRedirectHandler())
    request = urllib.request.Request("https://hooks.example.net/x", data=b"{}", method="POST")

    with pytest.raises(WithheldInRehearsal):
        opener.open(request, timeout=5)

    assert dry_run.skipped == ["would send POST to hooks.example.net"]


def test_github_gives_an_installation_token_in_a_rehearsal_and_nothing_else(
    dry_run: DryRunFileSystem,
) -> None:
    from noust.integrations.github.client import GitHubClient

    server = Answering()
    client = GitHubClient(
        opener=lambda request, timeout=None: build_opener(server).open(request, timeout=5)
    )
    with reading("github.installation_token"):
        client.request("POST", "/app/installations/1/access_tokens", authorization="Bearer x")
    with pytest.raises(WithheldInRehearsal):
        client.request("POST", "/repos/acme/shop/statuses/abc", authorization="Bearer x", body={})

    assert [method for method, _url in server.reached] == ["POST"]


def test_a_cloud_server_is_not_created_by_a_rehearsal_and_the_plan_says_which(
    dry_run: DryRunFileSystem,
) -> None:
    from noust.fleet.cloud.models import CreateSpec
    from noust.fleet.cloud.providers.hetzner import HetznerCloud

    server = Answering()
    provider = HetznerCloud(
        "token", opener=lambda request, timeout=None: build_opener(server).open(request, timeout=5)
    )
    spec = CreateSpec(name="web-1", location="fsn1", plan="cx22", image="debian-12")

    with pytest.raises(WithheldInRehearsal):
        provider.create_server(spec)

    assert server.reached == []
    assert dry_run.skipped == [
        f"would create the server web-1 at {HetznerCloud.display_name} (POST to api.hetzner.cloud)"
    ]


def test_a_node_is_sent_no_change_by_a_rehearsal(
    dry_run: DryRunFileSystem, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from noust.fleet.client import NodeClient

    reached: list[str] = []

    def node(request: httpx.Request) -> httpx.Response:
        reached.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    client = NodeClient("web-2", transport=httpx.MockTransport(node))
    monkeypatch.setattr(client, "auth_headers", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "base_url", lambda: "http://127.0.0.1:41001")

    client.request("GET", "/api/apps")
    with pytest.raises(WithheldInRehearsal):
        client.request("POST", "/api/apps/shop.example.com/restart")

    assert reached == ["GET /api/apps"]
    assert dry_run.skipped == ["would send POST to 127.0.0.1"]


def test_a_language_model_is_asked_in_a_rehearsal(dry_run: DryRunFileSystem) -> None:
    admit("POST", "https://api.example.net/v1/messages", reads="assistant.model")
    with pytest.raises(ValueError, match="not a request declared"):
        admit("POST", "https://api.example.net/v1/messages", reads="anything.else")


def test_a_task_a_plan_queues_runs_in_the_plan_and_sends_nothing() -> None:
    from noust.core.background import BackgroundQueue
    from noust.core.fs import is_rehearsal

    queue = BackgroundQueue("noust-test-rehearsal")
    seen: list[bool] = []
    server = Answering()

    def notice() -> None:
        seen.append(is_rehearsal())
        request = urllib.request.Request("https://hooks.example.net/x", data=b"{}", method="POST")
        try:
            build_opener(server).open(request, timeout=5)
        except WithheldInRehearsal:
            pass

    engine.rehearse(lambda: queue.submit(notice), scrub=lambda text: text)
    assert queue.drain(timeout=10)
    queue.submit(lambda: seen.append(is_rehearsal()))
    assert queue.drain(timeout=10)

    assert seen == [True, False]
    assert server.reached == []


def test_a_notice_a_plan_hands_to_the_notification_worker_is_not_sent_and_leaves_no_record(
    config: Any, public_dns: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from noust.core import notifier as notifier_module
    from noust.core.notifier import NOTIFICATION_QUEUE, notify_in_background
    from noust.core.store import get_store

    config.set("notifications.enabled", True)
    config.set("notifications.channels.webhook.webhook_url", "https://hooks.example.net/x")
    server = Answering()
    monkeypatch.setattr(notifier_module, "fresh_config", lambda: config)
    monkeypatch.setattr(
        notifier_module,
        "guarded_opener",
        lambda _config: lambda request, timeout=None: build_opener(server).open(request, timeout=5),
    )

    def deliveries() -> int:
        with get_store()._transaction() as cursor:
            return int(cursor.execute("SELECT COUNT(*) FROM notification_deliveries").fetchone()[0])

    before = deliveries()
    engine.rehearse(
        lambda: notify_in_background(make_event(kind="deploy_failed")),
        scrub=lambda text: text,
    )
    assert NOTIFICATION_QUEUE.drain(timeout=10)

    assert server.reached == []
    assert deliveries() == before

    notify_in_background(make_event(kind="deploy_failed"))
    assert NOTIFICATION_QUEUE.drain(timeout=10)
    assert [method for method, _url in server.reached] == ["POST"]
