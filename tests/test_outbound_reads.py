# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which reads of the API ask somebody outside whom their caller names.

A read changes nothing, and the built-in assistant makes one without asking. A read that resolves a
name its caller chose writes that name in a question to whoever runs the domain, so those are listed
in :data:`noust.core.operation_classes.REACHES_OUT`, and here the list is held to the routes in two ways:

- **by what leaves**: every read that takes a text is called with a name of its own, and what reaches the
  resolver, a socket or a program that is not a local one is looked at. What leaves is the list, exactly;
- **by what it is called**: a read with an argument named like a place (``host``, ``url``, ``image``...)
  is on the list or says here why it asks nobody new. A call this test cannot make well enough to get
  past the validation of its arguments is covered by this half.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from noust.core.accounts import AuthPolicy, passwords
from noust.core.dns_store import DnsAccount, DnsStore
from noust.core.operation_classes import REACHES_OUT, READ, OperationClass, classify_schema
from noust.core.store import NoustStore, get_store
from noust.core.teams import Scope, TeamStore
from noust.deployers.base import BaseDeployer
from noust.managers.dns import records
from noust.managers.dns.accounts import DnsAccounts
from noust.web.auth import SecurityConfig
from noust.web.server import create_app
from tests.support.dns_support import FakeProvider
from tests.support.policy_people import Person
from tests.support.teams_support import make_app

pytestmark = pytest.mark.allow_sockets

SHOP = "shop.example.com"
PLACE = "canary.example.net"

#: What an argument that says where is called. ``node`` is not here: it is always a server of the fleet,
#: already registered, and its console is asked through the tunnel it has.
WHERE = frozenset(
    "host hostname url uri address addresses ip dns server endpoint target destination destinations "
    "source sources image registry repo repository remote upstream webhook zone".split()
)

#: What else says where in the body of a plan: elsewhere it is an application of this server.
WHERE_IN_A_PLAN = WHERE | {"domain"}

_HELD = "It names something this server already holds, and what it does not know is refused."
_TEXT = "It is looked at as a text, here: nobody is asked about it."
_FILTER = "It filters a list this server holds."
_STORE = "It names a destination the operator configured, and that one is who is asked."

#: The reads with an argument called like a place that ask nobody their caller chooses, and why.
ASKS_NOBODY_NEW: dict[tuple[str, str], str] = {
    ("GET", "/api/apps/{domain}/mounts/content"): "A path inside the application's container.",
    ("GET", "/api/apps/{domain}/push"): "The name written in the remote's address it gives back.",
    ("GET", "/api/audit"): _FILTER,
    ("GET", "/api/audit/export"): _FILTER,
    ("GET", "/api/databases/backups/remote"): _STORE,
    ("GET", "/api/databases/backups/remote/databases"): _STORE,
    ("GET", "/api/databases/databases/{engine}/{name}/connect"): (
        "The name written in the instructions it gives back."
    ),
    ("GET", "/api/dns/noust/zones/{zone}"): _HELD,
    ("GET", "/api/dns/noust/zones/{zone}/delegation"): _HELD,
    ("GET", "/api/dns/noust/zones/{zone}/delegation/check"): _HELD,
    ("GET", "/api/dns/noust/zones/{zone}/dnssec"): _HELD,
    ("GET", "/api/docker/images/{image_id}/update"): (
        "An image that is in this server's Docker: the registry it came from is who is asked."
    ),
    ("GET", "/api/domains/temporary"): "A name is read out of it; nothing is fetched.",
    ("GET", "/api/integrations/github/repositories/{owner}/{repo}/branches"): (
        "GitHub is asked, the one the operator connected, whatever the repository."
    ),
    ("GET", "/api/server/migration/plan"): _STORE,
    ("GET", "/api/server/restore/plan"): _STORE,
    ("GET", "/api/server/storage/cleanup/plan"): _HELD,
    ("GET", "/api/timeline"): _FILTER,
    ("GET", "/api/volume-backups"): _FILTER,
    ("GET", "/api/volume-backups/remote/{domain}"): _STORE,
    ("POST", "/api/apps/{domain}/update/plan"): (
        "The code host the application is deployed from is asked, whatever the commit."
    ),
    ("POST", "/api/databases/engines/{engine}/tls/plan"): (
        "The certificate kept here is read for the name; the engine on this machine is who answers."
    ),
    ("POST", "/api/databases/instances/migrate/plan"): _HELD,
    ("POST", "/api/databases/instances/plan"): (
        "The image is read as a text: its digest is asked for when the instance is made."
    ),
    ("POST", "/api/databases/moves/plan"): _HELD,
    ("POST", "/api/databases/pitr/enable/plan"): _STORE,
    ("POST", "/api/databases/public/plan"): "Addresses, judged as a text.",
    ("POST", "/api/databases/replicas/{engine}/plan"): (
        "The engine on this machine is asked for its certificate, with the name the replica will use."
    ),
    ("POST", "/api/docker/stacks/{name}/bring/preview"): (
        "The digest of what its file asks of this machine."
    ),
    ("POST", "/api/sites/{domain}/route"): _TEXT,
    ("POST", "/api/streams/plan"): "Addresses, judged as a text; a name is refused.",
}

#: The programs of this machine that a read runs with a name in their arguments and that ask nobody.
LOCAL_PROGRAMS = frozenset({"findmnt", "journalctl", "systemctl"})


@pytest.fixture
def console(sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A console with an application and an administrator in sudo mode."""
    monkeypatch.setattr(passwords, "COST", (2**4, 8, 1))
    monkeypatch.setattr(passwords, "_dummy_hash", None)
    NoustStore.reset_instance()
    store = NoustStore(sandbox / "noust.db")
    app = create_app(
        SecurityConfig(
            state_dir=sandbox / "state", rate_limit_requests=100_000, auth_policy=AuthPolicy()
        )
    )
    teams = TeamStore(store)
    make_app(
        store, SHOP, teams.resolve_target(Scope.everything(), team="default"), sandbox / "apps"
    )
    marta = Person(app, "marta", "admin")
    marta.elevate()
    marta.client = TestClient(
        app,
        client=("testclient", 50000),
        cookies=marta.client.cookies,
        raise_server_exceptions=False,
    )
    try:
        yield app, marta
    finally:
        NoustStore.reset_instance()


@pytest.fixture
def left(monkeypatch: pytest.MonkeyPatch, runner: Any) -> list[str]:
    """What left the process, as text, in order: names resolved, packets, connections and programs."""
    seen: list[str] = []

    def resolve(host: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(f"resolve {host}")
        raise socket.gaierror("nobody is asked in a test")

    def connect(address: Any, *args: Any, **kwargs: Any) -> Any:
        seen.append(f"connect {address}")
        raise ConnectionRefusedError("nobody is called in a test")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "gethostbyname", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    for verb in ("connect", "connect_ex", "sendto"):
        plain = getattr(socket.socket, verb)

        def watched(self: socket.socket, *args: Any, __plain: Any = plain) -> Any:
            if self.family == socket.AF_UNIX:
                return __plain(self, *args)
            # The labels of a name in a question to a resolver are told apart by their length.
            seen.append("packet " + re.sub(r"\\x[0-9a-f]{2}|\\[a-z]", ".", repr(args)))
            raise ConnectionRefusedError("nobody is called in a test")

        monkeypatch.setattr(socket.socket, verb, watched)
    for verb in ("run", "stream", "capture_to_file"):
        ran = getattr(type(runner), verb)

        def noted(self: Any, argv: Any, *args: Any, __ran: Any = ran, **kwargs: Any) -> Any:
            if Path(str(argv[0])).name not in LOCAL_PROGRAMS:
                seen.append("program " + " ".join(map(str, argv)))
            return __ran(self, argv, *args, **kwargs)

        monkeypatch.setattr(type(runner), verb, noted)
    _connect_a_dns_account(monkeypatch, seen)
    return seen


def _connect_a_dns_account(monkeypatch: pytest.MonkeyPatch, seen: list[str]) -> None:
    """An account that holds the zone the names are of, so what is said to its provider is seen."""
    provider = FakeProvider(PLACE)
    for verb in ("find_records", "create_record", "update_record"):
        plain = getattr(provider, verb)

        def noted(zone: Any, name: str, *args: Any, __plain: Any = plain, **kwargs: Any) -> Any:
            seen.append(f"dns account {name}")
            return __plain(zone, name, *args, **kwargs)

        monkeypatch.setattr(provider, verb, noted)
    DnsStore(get_store()).save_account(DnsAccount(name="cf", kind="cloudflare", automatic=True))
    monkeypatch.setattr(DnsAccounts, "provider", lambda self, name: provider)
    monkeypatch.setattr(records, "server_addresses", lambda *args, **kwargs: ("8.8.4.4",))
    # There is no web server to take the site, and what comes after it is what is watched.
    monkeypatch.setattr(BaseDeployer, "refresh_site", lambda self, **kwargs: None)


def reads(schema: dict[str, Any]) -> dict[tuple[str, str], OperationClass]:
    """The reads of the API that a token may hold, without the stream, which does not end."""
    return {
        key: found
        for key, found in classify_schema(schema).items()
        if found.kind == READ
        and key[0] != "DELETE"
        and found.permission not in ("self", "assistant.use")
    }


class Arguments:
    """What each read takes, read from the document of the API."""

    def __init__(self, schema: dict[str, Any]) -> None:
        self.components = schema["components"]["schemas"]
        self.paths = schema["paths"]

    def plain(self, shape: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in shape:
            shape = self.components[shape["$ref"].rsplit("/", 1)[-1]]
        for key in ("anyOf", "oneOf", "allOf"):
            options = [self.plain(option) for option in shape.get(key, [])]
            kept = [option for option in options if option.get("type") != "null"]
            if kept:
                return kept[0]
        return shape

    def names(self, key: tuple[str, str]) -> list[str]:
        """The arguments of an operation, but for the application of its path."""
        operation = self.paths[key[1]][key[0].lower()]
        found = [
            p["name"]
            for p in operation.get("parameters", [])
            if p["in"] in ("path", "query") and not (p["in"] == "path" and p["name"] == "domain")
        ]
        body = operation.get("requestBody", {}).get("content", {}).get("application/json")
        if body:
            found += self._fields(body["schema"], 0)
        return found

    def _fields(self, shape: dict[str, Any], depth: int) -> list[str]:
        shape = self.plain(shape)
        if depth > 4:
            return []
        if shape.get("type") == "array":
            return self._fields(shape.get("items", {}), depth + 1)
        found: list[str] = []
        for name, item in (shape.get("properties") or {}).items():
            found += [name, *self._fields(item, depth + 1)]
        return found

    def value(self, shape: dict[str, Any], name: str, canary: str, depth: int = 0) -> Any:
        """A value of a shape that carries the name this call goes by wherever a text fits."""
        shape = self.plain(shape)
        if "enum" in shape:
            return shape["enum"][0]
        if "const" in shape:
            return shape["const"]
        known = {
            "engine": "postgresql",
            "kind": "alias",
            "certificate": None,
            "challenge": None,
            "dns_provider": None,
        }
        if name in known and shape.get("type") == "string":
            return known[name]
        match shape.get("type"):
            case "object":
                fields = (shape.get("properties") or {}).items()
                return {n: self.value(s, n, canary, depth + 1) for n, s in fields if depth < 5}
            case "array":
                return [self.value(shape.get("items", {}), name, canary, depth + 1)]
            case "integer" | "number":
                return shape.get("default", 1)
            case "boolean":
                return True
        return canary

    def request(
        self, key: tuple[str, str], canary: str, *, app: str = SHOP
    ) -> tuple[str, dict[str, Any], Any]:
        """The path, the query and the body of a call to an operation that carries a name."""
        operation = self.paths[key[1]][key[0].lower()]
        path, query = key[1], {}
        for parameter in operation.get("parameters", []):
            name = parameter["name"]
            if parameter["in"] == "path":
                value = app if name == "domain" else self.value(parameter["schema"], name, canary)
                path = path.replace("{" + name + "}", quote(str(value), safe=""))
            elif parameter["in"] == "query":
                value = self.value(parameter["schema"], name, canary)
                if value is not None:
                    query[name] = value
        body = operation.get("requestBody", {}).get("content", {}).get("application/json")
        return path, query, self.value(body["schema"], "", canary) if body else None


def test_a_name_given_to_a_read_leaves_only_where_the_list_says(
    console: Any, left: list[str]
) -> None:
    app, marta = console
    schema = app.openapi()
    arguments = Arguments(schema)
    reached: dict[tuple[str, str], str] = {}
    called = 0
    for number, key in enumerate(sorted(reads(schema))):
        if not arguments.names(key):
            continue
        canary = f"r{number}.{PLACE}"
        path, query, body = arguments.request(key, canary)
        before = len(left)
        answer = marta.client.request(
            key[0], path, params=query, json=body, headers=marta.headers()
        )
        assert answer.status_code not in (401, 429), f"{key}: {answer.status_code}"
        called += 1
        for what in left[before:]:
            if f"r{number}.canary" in what:
                reached.setdefault(key, what)

    # And in the place of the application, which is this server's own everywhere else.
    for number, key in enumerate(sorted(reads(schema)), start=1000):
        if "{domain}" not in key[1]:
            continue
        path, query, body = arguments.request(key, SHOP, app=f"r{number}.{PLACE}")
        before = len(left)
        marta.client.request(key[0], path, params=query, json=body, headers=marta.headers())
        for what in left[before:]:
            if f"r{number}.canary" in what:
                reached.setdefault(key, what)

    assert called > 150
    assert reached.keys() == REACHES_OUT.keys(), (
        "What asks somebody outside is not what noust/core/operation_classes.py REACHES_OUT says "
        f"(add it with the argument that names them, or take it off): {reached}"
    )


def test_a_read_with_an_argument_that_says_where_is_listed_or_says_why_not(console: Any) -> None:
    app, _marta = console
    schema = app.openapi()
    arguments = Arguments(schema)
    found = {
        key
        for key in reads(schema)
        if any(
            (WHERE_IN_A_PLAN if key[0] == "POST" else WHERE) & set(name.split("_"))
            for name in arguments.names(key)
        )
    }

    undecided = sorted(found - REACHES_OUT.keys() - ASKS_NOBODY_NEW.keys())
    assert not undecided, (
        "These reads take an argument that says where. If the server asks whoever the caller names, "
        "add the route to REACHES_OUT of noust/core/operation_classes.py; if it does not, say why in "
        f"ASKS_NOBODY_NEW of this file: {undecided}"
    )
    assert not ASKS_NOBODY_NEW.keys() & REACHES_OUT.keys()
    gone = sorted(ASKS_NOBODY_NEW.keys() - found)
    assert not gone, f"These are no longer reads with such an argument: take them off. {gone}"


def test_every_route_of_the_list_is_a_read_and_names_arguments_it_takes(console: Any) -> None:
    app, _marta = console
    schema = app.openapi()
    arguments = Arguments(schema)
    known = reads(schema)
    for key, names in REACHES_OUT.items():
        assert known[key].destinations == names != ()
        assert set(names) <= set(arguments.names(key)), key
