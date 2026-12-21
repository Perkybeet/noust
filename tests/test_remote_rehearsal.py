# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``--dry-run`` against another Noust: the call that would change something is never sent.

The client asks the server for that call's plan (a read there) and prints it; when the call has no
plan, or the server is older than plans, it sends nothing and says so. It never falls back to the
call itself.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from noust.client import ApiClient, RemoteError
from noust.client.errors import RemoteRehearsal
from noust.core.fs import DryRunFileSystem, set_fs
from noust.core.plans.registry import PLANNED, plan_for_call
from noust.core.rehearsal_egress import reading
from tests.support.cli_remote import URL, home, run, token_file, wire  # noqa: F401  (fixtures)
from tests.support.client_support import Answer, Wire

PLAN = {
    "operation": "app.update",
    "subject": "shop.test",
    "effect": {
        "code": "x",
        "params": {},
        "text": "Updates shop.test to the newest commit",
        "hint": None,
    },
    "commands": [
        {
            "argv": ["git", "fetch"],
            "text": "git fetch",
            "probe": False,
            "check": False,
            "seconds": None,
        }
    ],
    "files": [],
    "steps": [],
    "findings": [{"code": "y", "params": {}, "text": "Two commits came in", "hint": None}],
    "unknown": [],
    "needs": {"elevation": False, "approval": False, "confirmations": []},
    "blocked": None,
    "asked_remote": True,
    "omitted": 0,
}

WRITES = ("POST", "PUT", "PATCH", "DELETE")


def sent_writes(scripted: Wire) -> list[str]:
    """The calls that would change something and reached the server, plans apart."""
    return [
        f"{method} {url.split('/api', 1)[-1]}"
        for method, url, *_ in scripted.seen
        if method in WRITES and not url.endswith("/plan")
    ]


def remote(token_file: Path, *args: str, code: int = 0) -> str:  # noqa: F811
    return run("--remote", URL, "--token-file", str(token_file), *args, code=code)


def test_an_update_rehearsed_against_another_server_prints_its_plan_and_sends_nothing(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    wire.on("POST", "/api/apps/shop.test/update/plan", Answer(200, PLAN))

    output = remote(token_file, "--dry-run", "update", "shop.test", "--no-wait")

    assert sent_writes(wire) == []
    asked = [(m, url.split("/api", 1)[-1], body) for m, url, _h, body in wire.seen]
    assert asked == [("POST", "/apps/shop.test/update/plan", {"force": False})]
    assert "Updates shop.test to the newest commit" in output
    assert "1. git fetch" in output and "Two commits came in" in output
    assert "nothing was sent to change it" in output


def test_a_server_without_plans_is_sent_nothing_and_the_rehearsal_says_so(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    wire.on("POST", "/api/apps/shop.test/update/plan", Answer(404, {"detail": "Not Found"}))

    output = remote(token_file, "--dry-run", "update", "shop.test", "--no-wait")

    assert sent_writes(wire) == []
    assert "gave no plan for app.update" in output and "A server before 4.3" in output


def test_a_call_without_a_plan_is_not_sent_either(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    output = remote(
        token_file, "--dry-run", "releases", "activate", "shop.test", "20261201T000000Z"
    )

    assert wire.seen == []
    assert "was not sent" in output and "has no plan to show instead" in output


def test_a_group_update_has_no_plan_and_is_sent_nothing(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    output = remote(token_file, "--dry-run", "update", "a.test", "b.test", "--no-wait")

    assert wire.seen == []
    assert "POST /api/jobs/update-many was not sent" in output


def test_a_serial_group_update_shows_the_first_plan_and_stops(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    wire.on("POST", "/api/apps/a.test/update/plan", Answer(200, PLAN))

    output = remote(token_file, "--dry-run", "update", "a.test", "b.test", "--serial")

    assert sent_writes(wire) == []
    assert [url.split("/api", 1)[-1] for _m, url, *_ in wire.seen] == ["/apps/a.test/update/plan"]
    assert "nothing was sent to change it" in output


def test_json_needs_no_consent_in_a_rehearsal_and_carries_the_plan(
    token_file: Path,  # noqa: F811
    wire: Wire,  # noqa: F811
) -> None:
    wire.on("POST", "/api/apps/shop.test/stop/plan", Answer(200, {**PLAN, "operation": "app.stop"}))

    output = remote(token_file, "--json", "--dry-run", "stop", "shop.test")

    assert sent_writes(wire) == []
    answer = json.loads(output.splitlines()[-1])
    assert answer["dry_run"] is True and answer["sent"] is False
    assert answer["plan"]["operation"] == "app.stop"
    assert answer["said"]["code"] == "rehearsal.remote.planned"


def test_without_dry_run_the_call_is_made(token_file: Path, wire: Wire) -> None:  # noqa: F811
    wire.on("POST", "/api/apps/shop.test/stop", Answer(200, {"message": "Stopped"}))

    remote(token_file, "stop", "shop.test")

    assert sent_writes(wire) == ["POST /apps/shop.test/stop"]


@pytest.fixture
def rehearsing() -> DryRunFileSystem:
    seam = DryRunFileSystem()
    set_fs(seam)
    yield seam
    set_fs(None)


def test_a_refusal_of_the_plan_is_the_servers_and_still_sends_nothing(
    rehearsing: DryRunFileSystem,
) -> None:
    scripted = Wire().on(
        "POST",
        "/api/apps/shop.test/restart/plan",
        Answer(403, {"error": "forbidden", "detail": "No"}),
    )
    client = ApiClient(URL, "noust_tok_" + "r" * 40, opener=scripted)

    with pytest.raises(RemoteError) as refused:
        client.post("/apps/shop.test/restart")

    assert refused.value.status == 403
    assert sent_writes(scripted) == []


def test_a_rehearsal_is_not_a_refusal_a_caller_may_tolerate(rehearsing: DryRunFileSystem) -> None:
    client = ApiClient(URL, "noust_tok_" + "r" * 40, opener=Wire())

    with pytest.raises(RemoteRehearsal) as stopped:
        client.post("/apps/shop.test/releases/x/activate")

    assert not isinstance(stopped.value, RemoteError)
    assert stopped.value.plan is None


def test_only_a_read_declared_at_its_call_is_sent_and_not_a_body_that_says_dry_run(
    rehearsing: DryRunFileSystem,
) -> None:
    scripted = Wire().on("PATCH", "/api/apps/shop.test/env", Answer(200, {"dry_run": True}))
    client = ApiClient(URL, "noust_tok_" + "r" * 40, opener=scripted)

    with pytest.raises(RemoteRehearsal):
        client.request("PATCH", "/apps/shop.test/env", body={"set": {}, "dry_run": True})
    with reading("noust.dry_run"):
        assert client.request("PATCH", "/apps/shop.test/env", body={"set": {}, "dry_run": True})

    assert [m for m, *_ in scripted.seen] == ["PATCH"]


@pytest.mark.parametrize("operation", PLANNED, ids=lambda item: f"{item.method} {item.path}")
def test_every_planned_operation_finds_its_plan_from_a_concrete_call(operation) -> None:
    values = {"domain": "shop.example.com", "deployment_id": "42", "name": "www.example.com"}
    path = operation.path
    for name, value in values.items():
        path = path.replace("{" + name + "}", value)

    found = plan_for_call(operation.method, path, {"domain": "shop.example.com", "force": True})

    assert found is not None and found.operation.key == operation.key
    assert "{" not in found.path and found.path.endswith("/plan")
    assert found.body.get("force") is True
    assert ("domain" in found.body) is ("{domain}" not in operation.plan_path)


def test_a_parameter_is_one_segment_of_the_plans_path() -> None:
    found = plan_for_call("POST", "/api/jobs/update", {"domain": "a/../../tokens"})

    assert found is not None
    assert found.path == "/api/apps/a%2F..%2F..%2Ftokens/update/plan"
    assert plan_for_call("POST", "/api/jobs/update", {"domain": 7}) is None
    assert plan_for_call("POST", "/api/apps/shop.example.com/env", {}) is None
