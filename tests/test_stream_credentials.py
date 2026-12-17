# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A stream lasts while its credential holds what it held when the stream was opened.

What a stream shows is decided once. When whoever opened it holds less - a role taken away, a team
left, a permission gone from the role - the next re-check ends it and the browser opens another with
what it holds now. Holding more ends nothing, and neither does a change to somebody else.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.fleet.policy import FleetAccess, set_access
from noust.web import events
from noust.web.auth import credential_is_current
from noust.web.permissions.access import AccessManager
from noust.web.server import get_token_manager
from tests.support.teams_support import World, build_world, make_person, sign_in

APP = "shop.acme.example"


class FakeRequest:
    """The one thing the stream asks of its request: whether the client left."""

    client = None
    headers: dict[str, str] = {}

    async def is_disconnected(self) -> bool:
        return False


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sandbox: Path) -> Iterator[World]:
    built = build_world(tmp_path, monkeypatch)
    # Somebody else governs the team, so alice can leave it.
    built.teams.add_member("acme", "bob", "owner")
    yield built
    built.store.close()


def by_token(world: World, name: str) -> dict[str, Any]:
    payload = get_token_manager().verify_api_token(world.as_(name)["Authorization"][7:], "here")
    assert payload is not None
    return payload


def by_session(world: World, name: str) -> dict[str, Any]:
    """The payload of somebody signed in, as a WebSocket ticket builds it."""
    person = sign_in(world, name)
    issued = person.client.post("/api/auth/ws-ticket", headers=person.headers)
    assert issued.status_code == 200, issued.text
    payload = get_token_manager().consume_ws_ticket(issued.json()["ticket"], "testclient")
    assert payload is not None
    return payload


OPENED: dict[str, Callable[[World, str], dict[str, Any]]] = {
    "a token": by_token,
    "a session": by_session,
}

#: What takes something away from alice, admin of the team and reader of the server.
LESS: dict[str, Callable[[World], Any]] = {
    "she leaves the team": lambda world: world.teams.remove_member("acme", "alice"),
    "her role in the team is lowered": lambda world: world.teams.add_member(
        "acme", "alice", "viewer"
    ),
    "her account is disabled": lambda world: get_token_manager().accounts.disable("alice"),
}

MORE: dict[str, Callable[[World], Any]] = {
    "nothing changes": lambda world: None,
    "she joins another team": lambda world: world.teams.add_member("globex", "alice", "viewer"),
    "her role in the team is raised": lambda world: world.teams.add_member(
        "acme", "alice", "owner"
    ),
    "her role on the server is raised": lambda world: get_token_manager().accounts.set_role(
        "alice", "admin", by=None
    ),
    "somebody else leaves the team": lambda world: world.teams.remove_member("acme", "dana"),
}


@pytest.mark.parametrize("opened", OPENED)
@pytest.mark.parametrize("change", LESS)
def test_holding_less_ends_it(world: World, opened: str, change: str) -> None:
    payload = OPENED[opened](world, "alice")
    assert credential_is_current(payload)

    LESS[change](world)

    assert not credential_is_current(payload)


@pytest.mark.parametrize("opened", OPENED)
@pytest.mark.parametrize("change", MORE)
def test_holding_as_much_or_more_does_not(world: World, opened: str, change: str) -> None:
    payload = OPENED[opened](world, "alice")

    MORE[change](world)

    assert credential_is_current(payload)


@pytest.mark.parametrize("opened", OPENED)
def test_a_role_on_the_server_taken_away_ends_it(world: World, opened: str) -> None:
    payload = OPENED[opened](world, "omar")

    get_token_manager().accounts.set_role("omar", "viewer", by=None)

    assert not credential_is_current(payload)


def test_seeing_every_team_and_then_some_is_less(world: World) -> None:
    make_person(world.teams, "ana", "admin")
    payload = by_session(world, "ana")
    assert payload["sees_all_teams"]

    world.teams.add_member("acme", "ana", "owner")
    assert credential_is_current(payload)
    get_token_manager().accounts.set_role("ana", "operator", by=None)

    assert not credential_is_current(payload)


def test_a_permission_gone_from_the_role_ends_it(world: World) -> None:
    access = AccessManager(world.store)
    access.create_role("releaser", permissions=["apps.read", "apps.deploy"])
    binding = access.bind("dana", "releaser", team="acme")
    payload = by_session(world, "dana")
    assert credential_is_current(payload)

    access.update_role("releaser", permissions=["apps.read", "apps.deploy", "backups.read"])
    assert credential_is_current(payload)
    access.update_role("releaser", permissions=["apps.read"])

    assert not credential_is_current(payload)
    assert binding


def test_a_token_held_to_other_networks_ends_what_it_opened_elsewhere(world: World) -> None:
    tokens = get_token_manager()
    payload = tokens.verify_api_token(world.as_("alice")["Authorization"][7:], "203.0.113.7")
    assert payload is not None and credential_is_current(payload)

    tokens.set_api_token_networks(payload["token_id"], ["203.0.113.0/24"])
    assert credential_is_current(payload)
    tokens.set_api_token_networks(payload["token_id"], ["198.51.100.0/24"])

    assert not credential_is_current(payload)


def test_the_master_token_goes_on_while_it_holds_the_same(world: World) -> None:
    tokens = get_token_manager()
    token = tokens.generate_master_token()
    from noust.web.auth import master_payload

    payload = master_payload(
        "here", tokens.master_token_generation(token), grant=tokens.master_grant()
    )

    assert credential_is_current(payload)
    make_person(world.teams, "ana", "admin")
    assert credential_is_current(payload)


def test_a_central_is_held_to_the_ceiling_of_now(world: World) -> None:
    tokens = get_token_manager()
    issued = tokens.create_fleet_token("fleet-hub")
    payload = tokens.verify_api_token(issued["token"], "127.0.0.1")
    assert payload is not None
    payload["permissions"] = frozenset({"self", "apps.read", "apps.manage"})

    set_access(FleetAccess("admin", False), store=world.store)
    assert credential_is_current(payload)
    set_access(FleetAccess("read", False), store=world.store)

    assert not credential_is_current(payload)


def test_a_payload_that_does_not_say_what_it_held_is_judged_as_before(world: World) -> None:
    payload = by_token(world, "alice")
    for key in ("permissions", "team_roles", "scope_permissions"):
        payload.pop(key)
    world.teams.remove_member("acme", "alice")

    assert credential_is_current(payload)


def test_a_payload_that_went_through_json_is_the_same_one(world: World) -> None:
    payload = json.loads(json.dumps(by_token(world, "alice"), default=sorted))

    assert credential_is_current(payload)
    world.teams.remove_member("acme", "alice")
    assert not credential_is_current(payload)


@pytest.mark.parametrize(
    ("change", "ends"), [("she leaves the team", True), ("nothing changes", False)]
)
def test_the_event_stream_stops_telling_what_is_not_hers_any_more(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str, ends: bool
) -> None:
    monkeypatch.setattr(events, "CREDENTIAL_RECHECK_SECONDS", 0.05)
    payload = by_token(world, "alice")

    async def follow() -> tuple[bool, list[str]]:
        stream = events._stream(FakeRequest(), payload)
        await stream.__anext__()
        {**LESS, **MORE}[change](world)
        told: list[str] = []

        async def read() -> None:
            async for frame in stream:
                told.append(frame)

        reading = asyncio.ensure_future(read())
        if ends:
            await asyncio.wait_for(asyncio.wait({reading}), timeout=20)
        else:
            await asyncio.sleep(0.3)
        events.hub.publish("app", {"domain": APP, "status": "stopped"})
        for _ in range(100):
            if ends or any(APP in frame for frame in told):
                break
            await asyncio.sleep(0.05)
        ended = reading.done()
        reading.cancel()
        return ended, told

    ended, told = asyncio.run(follow())

    assert ended is ends
    assert any(APP in frame for frame in told) is not ends


def test_the_re_check_is_a_handful_of_reads(world: World) -> None:
    # Every open stream asks this every 25 or 30 seconds: it reads rows by their key and never grows
    # with what the server has.
    payload = by_session(world, "alice")
    statements: list[str] = []
    connection = world.store._get_connection()
    connection.set_trace_callback(statements.append)
    try:
        started = time.perf_counter()
        assert credential_is_current(payload)
        assert time.perf_counter() - started < 1.0
    finally:
        connection.set_trace_callback(None)

    assert 0 < len(statements) <= 25, statements
