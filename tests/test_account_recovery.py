# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Recovering an account with an invitation ends every way into it there was.

An account is recovered because somebody else may hold it: its sessions are signed out, its tokens
revoked and its passkeys removed when the invitation is finished, and the person recovering it is told
which before finishing. A new account has nothing to end and is told nothing.
"""

from __future__ import annotations

import ast
import inspect
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

import noust
from noust.core import totp
from noust.web.auth import CSRF_HEADER_NAME
from noust.web.server import get_token_manager
from tests.support.web_accounts import (  # noqa: F401
    PASSWORD,
    accounts,
    build,
    cheap_hashes,
    elevate_master,
    make_account,
    master_sign_in,
    sign_in,
    store,
)

NEW_PASSWORD = "a different horse, battery staple"


def invite(client: TestClient, username: str, role: str = "operator") -> str:
    token, csrf = master_sign_in(client)
    elevate_master(client, token, csrf)
    issued = client.post(
        "/api/auth/invitations",
        json={"username": username, "role": role},
        headers={CSRF_HEADER_NAME: csrf},
    )
    assert issued.status_code == 201, issued.text
    return str(issued.json()["code"])


def add_passkey(account_id: int) -> None:
    with accounts()._write() as cursor:
        cursor.execute(
            "INSERT INTO account_passkeys (account_id, credential_id, user_handle, rp_id, "
            "public_key, alg, name, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (account_id, b"cred", b"handle", "localhost", b"key", -7, "a key", time.time()),
        )


def held_by_somebody(client: TestClient) -> dict[str, Any]:
    """Maria's account, signed in elsewhere, with a token and a passkey of whoever holds it."""
    codes = make_account("maria", "operator")
    elsewhere = TestClient(client.app, client=("203.0.113.9", 50000))
    sign_in(elsewhere, "maria", codes[0])
    account = accounts().require("maria")
    issued = get_token_manager().create_api_token("deploy-bot", "deploy", owner=account)
    add_passkey(int(account.id))  # type: ignore[arg-type]
    return {"browser": elsewhere, "token": issued["token"], "id": account.id}


def recover(client: TestClient, code: str) -> tuple[dict[str, Any], Any]:
    stranger = TestClient(client.app, client=("198.51.100.7", 50000))
    opened = stranger.post("/api/auth/invitations/open", json={"code": code})
    assert opened.status_code == 200, opened.text
    accepted = stranger.post(
        "/api/auth/invitations/accept",
        json={
            "code": code,
            "password": NEW_PASSWORD,
            "totp_code": totp.totp_now(opened.json()["totp_secret"]),
        },
    )
    return opened.json(), accepted


class TestARecovery:
    def test_tells_what_it_ends_before_it_is_finished(self, sandbox: Path) -> None:
        client = build(sandbox)
        held_by_somebody(client)
        code = invite(client, "maria")

        opened, _ = recover(client, code)

        assert opened["recovery"] == {"sessions": 1, "tokens": ["deploy-bot"], "passkeys": 1}

    def test_ends_the_sessions_the_tokens_and_the_passkeys(self, sandbox: Path) -> None:
        client = build(sandbox)
        held = held_by_somebody(client)
        code = invite(client, "maria")

        _, accepted = recover(client, code)

        assert accepted.status_code == 200, accepted.text
        assert held["browser"].get("/api/auth/session").json()["authenticated"] is False
        bearer = {"Authorization": f"Bearer {held['token']}"}
        assert client.get("/api/auth/verify", headers=bearer).status_code == 401
        assert accounts().require("maria").passkeys == 0

    def test_a_refused_attempt_ends_nothing(self, sandbox: Path) -> None:
        client = build(sandbox)
        held = held_by_somebody(client)
        code = invite(client, "maria")
        stranger = TestClient(client.app, client=("198.51.100.7", 50000))
        stranger.post("/api/auth/invitations/open", json={"code": code})

        refused = stranger.post(
            "/api/auth/invitations/accept",
            json={"code": code, "password": NEW_PASSWORD, "totp_code": "000000"},
        )

        assert refused.status_code == 400, refused.text
        assert held["browser"].get("/api/auth/session").json()["authenticated"] is True
        assert accounts().require("maria").passkeys == 1


class TestANewAccount:
    def test_is_told_nothing_ends_and_others_keep_theirs(self, sandbox: Path) -> None:
        client = build(sandbox)
        held = held_by_somebody(client)
        code = invite(client, "lucia")

        opened, accepted = recover(client, code)

        assert opened["recovery"] is None
        assert accepted.status_code == 200, accepted.text
        assert held["browser"].get("/api/auth/session").json()["authenticated"] is True


def test_an_invitation_is_finished_only_where_a_recovery_ends_the_way_in() -> None:
    """The account manager sets the credentials; only the token manager, which ends the rest, calls it."""
    root = Path(noust.__file__).parent
    callers = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "accept_invitation"
                and isinstance(node.func.value, ast.Attribute)
                and node.func.value.attr == "accounts"
            ):
                callers.add(path.relative_to(root).as_posix())
    assert callers == {"web/auth/tokens.py"}
    from noust.web.auth.tokens import TokenManager

    assert "end_account_access" in inspect.getsource(TokenManager.accept_invitation)
