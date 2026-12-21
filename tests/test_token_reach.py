# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a token may do to tokens: to itself, narrow and revoke; to the rest, what managing tokens allows.

A token acts out of its owner's sight, so being the owner's is not enough for it to change the owner's
other tokens: that is what ``accounts.manage`` allows. And a token never widens the networks it is
accepted from, sudo mode or not: whoever holds it from elsewhere would be letting itself in.
"""

from __future__ import annotations

import ast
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


def issue(name: str, owner: str = "maria", **options: Any) -> dict[str, Any]:
    return get_token_manager().create_api_token(
        name, "deploy", owner=accounts().require(owner), **options
    )


def bearer(token: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {token['token']}"}


def from_address(client: TestClient, address: str) -> TestClient:
    return TestClient(client.app, client=(address, 50000))


def code_of(answer: Any) -> str | None:
    return (answer.json().get("coded") or {}).get("code")


class TestAToken:
    def test_does_not_revoke_another_of_its_owner(self, sandbox: Path) -> None:
        client = build(sandbox)
        make_account("maria", "operator")
        bot, other = issue("bot"), issue("other")

        answer = client.delete(f"/api/auth/tokens/{other['id']}", headers=bearer(bot))

        assert answer.status_code == 403, answer.text
        assert code_of(answer) == "tokens.token_acts_on_itself"
        assert client.get("/api/auth/verify", headers=bearer(other)).status_code == 200

    def test_does_not_change_the_networks_of_another(self, sandbox: Path) -> None:
        client = build(sandbox)
        make_account("maria", "operator")
        bot, other = issue("bot"), issue("other", allowed_cidrs=["10.0.0.0/8"])

        answer = client.patch(
            f"/api/auth/tokens/{other['id']}",
            json={"allowed_cidrs": ["10.1.0.0/16"]},
            headers=bearer(bot),
        )

        assert answer.status_code == 403, answer.text
        assert get_token_manager().get_api_token(other["id"])["allowed_cidrs"] == ["10.0.0.0/8"]

    def test_narrows_and_revokes_itself(self, sandbox: Path) -> None:
        client = from_address(build(sandbox), "10.1.2.3")
        make_account("maria", "operator")
        bot = issue("bot", allowed_cidrs=["0.0.0.0/0"])

        narrowed = client.patch(
            f"/api/auth/tokens/{bot['id']}",
            json={"allowed_cidrs": ["10.0.0.0/8"]},
            headers=bearer(bot),
        )
        revoked = client.delete(f"/api/auth/tokens/{bot['id']}", headers=bearer(bot))

        assert narrowed.status_code == 200, narrowed.text
        assert revoked.status_code == 200, revoked.text

    def test_never_widens_itself_even_in_sudo_mode(self, sandbox: Path) -> None:
        client = from_address(build(sandbox), "127.0.0.1")
        make_account("maria", "admin")
        bot = issue("bot", allow_elevated=True, allowed_cidrs=["0.0.0.0/0", "::/0"])
        get_token_manager().set_api_token_networks(bot["id"], ["127.0.0.0/8", "::1/128"])

        for wider in ([], ["127.0.0.0/8", "::1/128", "198.51.100.0/24"], ["0.0.0.0/0"]):
            answer = client.patch(
                f"/api/auth/tokens/{bot['id']}", json={"allowed_cidrs": wider}, headers=bearer(bot)
            )

            assert answer.status_code == 403, (wider, answer.text)
            assert code_of(answer) == "tokens.token_widens_itself"
        assert get_token_manager().get_api_token(bot["id"])["allowed_cidrs"] == [
            "127.0.0.0/8",
            "::1/128",
        ]

    def test_that_manages_tokens_revokes_another(self, sandbox: Path) -> None:
        client = build(sandbox)
        make_account("maria", "admin")
        keeper = issue("keeper", permissions=["accounts.manage", "accounts.read"])
        other = issue("other")

        answer = client.delete(f"/api/auth/tokens/{other['id']}", headers=bearer(keeper))

        assert answer.status_code == 200, answer.text


class TestAPerson:
    def test_still_changes_and_revokes_every_token_of_their_own(self, sandbox: Path) -> None:
        client = build(sandbox)
        codes = make_account("maria", "operator")
        bot = issue("bot", allowed_cidrs=["10.0.0.0/8"])
        csrf = {CSRF_HEADER_NAME: sign_in(client, "maria", codes[0])["csrf_token"]}

        narrowed = client.patch(
            f"/api/auth/tokens/{bot['id']}", json={"allowed_cidrs": ["10.1.0.0/16"]}, headers=csrf
        )
        revoked = client.delete(f"/api/auth/tokens/{bot['id']}", headers=csrf)

        assert narrowed.status_code == 200, narrowed.text
        assert revoked.status_code == 200, revoked.text


def test_every_route_that_changes_a_token_says_who_asks() -> None:
    """The token manager decides what a token may do to tokens; a route that does not say who asks asks as root."""
    root = Path(noust.__file__).parent / "web"
    silent = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"revoke_api_token", "set_api_token_networks"}
                and not any(keyword.arg == "by" for keyword in node.keywords)
                and path.name != "tokens.py"
            ):
                silent.append(f"{path.relative_to(root)}:{node.lineno}")
    assert silent == []
