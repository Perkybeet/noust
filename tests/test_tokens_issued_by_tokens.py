# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A token issued with another token holds no more than that one: its permissions, its networks, its life.

Asked for without networks or without an expiry, it takes the issuing token's; asked for with wider
networks or a longer life, it is refused. So a token that may issue tokens hands out nothing it does not
have, down any number of generations. A person issuing a token is not held to any of it.
"""

from __future__ import annotations

import ast
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import noust
from noust.web.auth import CSRF_HEADER_NAME
from noust.web.server import get_token_manager
from tests.support.web_accounts import (  # noqa: F401
    accounts,
    build,
    cheap_hashes,
    make_account,
    sign_in,
    store,
)

KEEPER = ["accounts.manage", "accounts.read", "apps.read"]


def keeper(**options: Any) -> dict[str, Any]:
    """A token of Maria's that may issue tokens, in sudo mode, from 127.0.0.0/8."""
    options.setdefault("allowed_cidrs", ["127.0.0.0/8"])
    return get_token_manager().create_api_token(
        "keeper",
        "admin",
        owner=accounts().require("maria"),
        permissions=KEEPER,
        allow_elevated=True,
        **options,
    )


def local(sandbox: Path) -> TestClient:
    client = build(sandbox)
    make_account("maria", "admin")
    return TestClient(client.app, client=("127.0.0.1", 50000))


def ask(client: TestClient, parent: dict[str, Any], name: str, **body: Any) -> Any:
    return client.post(
        "/api/auth/tokens",
        json={"name": name, "scope": "read", **body},
        headers={"Authorization": f"Bearer {parent['token']}"},
    )


def code_of(answer: Any) -> str | None:
    return (answer.json().get("coded") or {}).get("code")


class TestTheNetworks:
    def test_left_out_are_the_issuer_s(self, sandbox: Path) -> None:
        client = local(sandbox)

        child = ask(client, keeper(), "child")

        assert child.status_code == 201, child.text
        assert child.json()["allowed_cidrs"] == ["127.0.0.0/8"]

    def test_inside_the_issuer_s_are_given(self, sandbox: Path) -> None:
        client = local(sandbox)

        child = ask(client, keeper(), "child", allowed_cidrs=["127.0.0.1/32"])

        assert child.status_code == 201, child.text
        assert child.json()["allowed_cidrs"] == ["127.0.0.1/32"]

    def test_wider_than_the_issuer_s_are_refused(self, sandbox: Path) -> None:
        client = local(sandbox)
        parent = keeper()

        for wider in (["0.0.0.0/0"], ["127.0.0.1/32", "198.51.100.0/24"], ["::/0"]):
            answer = ask(client, parent, f"child-{len(wider)}-{wider[-1][:3]}", allowed_cidrs=wider)

            assert answer.status_code == 400, (wider, answer.text)
            assert code_of(answer) == "tokens.child_wider_networks"

    def test_an_issuer_from_anywhere_gives_any(self, sandbox: Path) -> None:
        client = local(sandbox)

        child = ask(client, keeper(allowed_cidrs=None), "child", allowed_cidrs=["10.0.0.0/8"])

        assert child.status_code == 201, child.text


class TestTheLife:
    def test_left_out_is_what_the_issuer_has_left(self, sandbox: Path) -> None:
        client = local(sandbox)
        parent = keeper(expires_hours=2)

        child = ask(client, parent, "child")

        assert child.status_code == 201, child.text
        record = get_token_manager().get_api_token(child.json()["id"])
        issuer = get_token_manager().get_api_token(parent["id"])
        assert record is not None and issuer is not None
        assert float(record["expires_at"]) <= float(issuer["expires_at"]) + 1

    def test_longer_than_the_issuer_s_is_refused(self, sandbox: Path) -> None:
        client = local(sandbox)

        answer = ask(client, keeper(expires_hours=2), "child", expires_hours=24)

        assert answer.status_code == 400, answer.text
        assert code_of(answer) == "tokens.child_outlives_parent"

    def test_an_issuer_that_does_not_expire_gives_one_that_does_not(self, sandbox: Path) -> None:
        client = local(sandbox)

        child = ask(client, keeper(), "child")

        assert child.status_code == 201, child.text
        assert child.json()["expires_at"] is None


def test_a_grandchild_holds_to_the_child(sandbox: Path) -> None:
    """Asked of the manager directly: each generation is held to the one that issued it."""
    build(sandbox)
    manager = get_token_manager()
    make_account("maria", "admin")
    maria = accounts().require("maria")
    parent = keeper(expires_hours=2)
    child = manager.create_api_token(
        "child",
        "admin",
        owner=maria,
        permissions=KEEPER,
        allowed_cidrs=["127.0.0.1/32"],
        issued_with=parent["id"],
    )

    grandchild = manager.create_api_token(
        "grandchild", "read", owner=maria, issued_with=child["id"]
    )

    assert grandchild["allowed_cidrs"] == ["127.0.0.1/32"]
    assert grandchild["expires_at"] is not None
    assert float(grandchild["expires_at"]) <= time.time() + 2 * 3600 + 1


class TestChangingAnotherToken:
    """What a token may not issue, it may not give either, by changing a token it already issued."""

    def test_no_network_outside_its_own_is_given(self, sandbox: Path) -> None:
        client = local(sandbox)
        parent = keeper()
        child = ask(client, parent, "child").json()

        for wider in ([], ["0.0.0.0/0"], ["127.0.0.1/32", "198.51.100.0/24"]):
            answer = client.patch(
                f"/api/auth/tokens/{child['id']}",
                json={"allowed_cidrs": wider},
                headers={"Authorization": f"Bearer {parent['token']}"},
            )

            assert answer.status_code == 403, (wider, answer.text)
            assert code_of(answer) == "tokens.token_gives_beyond_itself"
        assert get_token_manager().get_api_token(child["id"])["allowed_cidrs"] == ["127.0.0.0/8"]

    def test_networks_inside_its_own_are_given(self, sandbox: Path) -> None:
        client = local(sandbox)
        parent = keeper()
        child = ask(client, parent, "child").json()

        answer = client.patch(
            f"/api/auth/tokens/{child['id']}",
            json={"allowed_cidrs": ["127.0.0.1/32"]},
            headers={"Authorization": f"Bearer {parent['token']}"},
        )

        assert answer.status_code == 200, answer.text


def test_every_web_issuer_of_a_token_says_which_token_asks() -> None:
    """
    A token issued on a request is held to the token that asked; a call that does not say leaves it free.

    The assistant's token is issued for a person's conversation and used by the server itself, never
    handed to whoever asked, and lives a few hours (``TOKEN_HOURS``).
    """
    root = Path(noust.__file__).parent / "web"
    allowed = {"assistant/identity.py"}
    silent = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "create_api_token"
                and not any(keyword.arg == "issued_with" for keyword in node.keywords)
                and path.name != "tokens.py"
                and str(path.relative_to(root)) not in allowed
            ):
                silent.append(f"{path.relative_to(root)}:{node.lineno}")
    assert silent == []


class TestAPerson:
    def test_is_not_held_to_any_token(self, sandbox: Path) -> None:
        client = build(sandbox)
        codes = make_account("maria", "operator")
        keeper_of_nothing = TestClient(client.app, client=("testclient", 50000))
        csrf = sign_in(keeper_of_nothing, "maria", codes[0])["csrf_token"]
        keeper_of_nothing.post(
            "/api/auth/elevate",
            json={"code": codes[1]},
            headers={CSRF_HEADER_NAME: csrf},
        )

        answer = keeper_of_nothing.post(
            "/api/auth/tokens",
            json={"name": "ci", "scope": "read", "expires_hours": 720},
            headers={CSRF_HEADER_NAME: csrf},
        )

        assert answer.status_code == 201, answer.text
        assert answer.json()["allowed_cidrs"] is None
