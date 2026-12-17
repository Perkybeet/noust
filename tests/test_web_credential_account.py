# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which account is behind a request, and whether it is the master token, are asked in one place.

A session names its account in one field of its payload and an API token names its owner in another.
``noust.web.auth.payload`` reads both; code that read only the first took a person's token for a
credential that is nobody's, and that for the master token. What belongs to a person's own sign-in
(second factor, sessions, sudo mode) is asked of who is signed in, and a token issued with another
is its owner's and holds no more than the one it was issued with.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core import totp
from noust.core.permission_catalog import ALL_PERMISSIONS
from noust.web.auth import account_id_of, is_master, signed_in_account_id
from noust.web.server import get_token_manager
from tests.support.web_oidc import (  # noqa: F401 - fixtures
    PASSWORD,
    app,
    browser,
    cheap_hashes,
    idp,
    make_account,
    store,
)

pytest.importorskip("cryptography")

SOURCE = Path(noust.__file__).resolve().parent


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def issue(owner: str | None, *permissions: str, sudo: bool = False, name: str = "ci") -> Any:
    tokens = get_token_manager()
    return tokens.create_api_token(
        name,
        "admin",
        owner=tokens.accounts.require(owner) if owner else None,
        permissions=list(permissions) or None,
        allow_elevated=sudo,
    )


def signed_in(app: Any, username: str) -> Any:  # noqa: F811
    from noust.web.auth import CSRF_HEADER_NAME

    tokens = get_token_manager()
    client = browser(app)
    answer = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert answer.status_code == 200, answer.text
    client.headers[CSRF_HEADER_NAME] = answer.json()["csrf_token"]
    for row in tokens.sessions.list_active(tokens.accounts.require(username).id):
        tokens.elevate(str(row["sid"]))
    return client


def alive(client: Any) -> bool:
    return bool(client.get("/api/auth/verify").status_code == 200)


# ------------------------------------------------------------------ the three questions


@pytest.mark.parametrize(
    ("payload", "behind", "here", "master"),
    [
        ({"type": "session", "account_id": 4}, 4, 4, False),
        ({"type": "api_token", "owner_account_id": 4}, 4, None, False),
        ({"type": "api_token", "owner_account_id": None}, None, None, False),
        ({"type": "api_token"}, None, None, False),
        ({"type": "master"}, None, None, True),
        ({"type": "session", "grant": "compat"}, None, None, True),
        # A session that does not say how the master token holds it is not taken for the master's.
        ({"type": "session"}, None, None, False),
        ({"type": "api_token", "fleet": True, "owner_account_id": 4}, None, None, False),
        ({"type": "session", "fleet": True, "grant": "compat"}, None, None, False),
        ({}, None, None, False),
        (None, None, None, False),
    ],
)
def test_what_a_payload_says_of_who_is_behind_it(
    payload: dict[str, Any] | None, behind: int | None, here: int | None, master: bool
) -> None:
    assert account_id_of(payload) == behind
    assert signed_in_account_id(payload) == here
    assert is_master(payload) is master


# ----------------------------------------------------------------- one's own sign-in


SECOND_FACTOR = [
    ("GET", "/api/auth/2fa", None),
    ("POST", "/api/auth/2fa/enroll", {}),
    ("POST", "/api/auth/2fa/confirm", {"code": "000000"}),
    ("POST", "/api/auth/2fa/disable", {"code": "000000"}),
    ("POST", "/api/auth/2fa/backup-codes", None),
    ("POST", "/api/auth/elevate", {"token": "x"}),
]


@pytest.mark.parametrize(("method", "path", "body"), SECOND_FACTOR)
@pytest.mark.parametrize("owner", ["ana", None])
def test_a_token_has_no_sign_in_of_its_own(
    app: Any,  # noqa: F811
    owner: str | None,
    method: str,
    path: str,
    body: Any,
) -> None:
    if owner:
        make_account("ana", "admin", mfa=False)
    token = issue(owner, sudo=owner is not None)["token"]

    answer = browser(app).request(method, path, headers=bearer(token), json=body)

    assert answer.status_code == 403, answer.text
    assert answer.json()["coded"]["code"] == "callers.person_only"
    assert not get_token_manager().totp_enabled()


def test_the_master_token_and_a_person_manage_their_own_second_factor(app: Any) -> None:  # noqa: F811
    tokens = get_token_manager()
    make_account("ana", "admin", mfa=False)
    ana = signed_in(app, "ana")
    secret = ana.post("/api/auth/2fa/enroll", json={}).json()["secret"]
    assert (
        ana.post("/api/auth/2fa/confirm", json={"code": totp.totp_now(secret)}).status_code == 200
    )
    assert tokens.accounts.require("ana").has_mfa and not tokens.totp_enabled()

    master = bearer(tokens.generate_master_token())
    client = browser(app)
    secret = client.post("/api/auth/2fa/enroll", headers=master, json={}).json()["secret"]
    code = {"code": totp.totp_now(secret)}
    assert client.post("/api/auth/2fa/confirm", headers=master, json=code).status_code == 200
    assert tokens.totp_enabled()


def test_the_sessions_a_token_sees_and_ends(app: Any) -> None:  # noqa: F811
    for name, role in (("ana", "admin"), ("bob", "viewer"), ("sara", "security")):
        make_account(name, role, mfa=False)
    ana, bob = signed_in(app, "ana"), signed_in(app, "bob")
    client = browser(app)
    reads = bearer(issue("bob", "apps.read")["token"])

    # It reads its owner's, and ends nobody's, its owner's included.
    listed = client.get("/api/auth/sessions", headers=reads).json()
    assert listed["active_sessions"] == 1
    assert client.post("/api/auth/sessions/revoke-all", headers=reads).status_code == 403
    for row in get_token_manager().sessions.list_active(None):
        gone = client.delete(f"/api/auth/sessions/{str(row['sid'])[:12]}", headers=reads)
        assert gone.status_code == 403, gone.text
    assert alive(ana) and alive(bob)

    # One that governs accounts sees them all and ends any, as its owner does in the console.
    governs = bearer(issue("sara", "accounts.manage", "accounts.read", name="gov")["token"])
    rows = client.get("/api/auth/sessions", headers=governs).json()["sessions"]
    assert len(rows) == 2
    bobs = get_token_manager().sessions.list_active(get_token_manager().accounts.require("bob").id)
    prefix = str(bobs[0]["sid"])[:12]
    assert client.delete(f"/api/auth/sessions/{prefix}", headers=governs).status_code == 200
    assert alive(ana) and not alive(bob)
    # Every session is the owner's, not the server's.
    assert client.post("/api/auth/sessions/revoke-all", headers=governs).status_code == 200
    assert alive(ana)


def test_a_person_and_the_master_token_end_the_sessions_they_always_did(app: Any) -> None:  # noqa: F811
    make_account("ana", "admin", mfa=False)
    make_account("bob", "viewer", mfa=False)
    ana, bob, again = signed_in(app, "ana"), signed_in(app, "bob"), signed_in(app, "bob")

    assert bob.get("/api/auth/sessions").json()["active_sessions"] == 2
    assert bob.post("/api/auth/sessions/revoke-all").status_code == 200
    assert not alive(bob) and not alive(again) and alive(ana)

    master = bearer(get_token_manager().generate_master_token())
    client = browser(app)
    assert client.get("/api/auth/sessions", headers=master).status_code == 200
    assert client.post("/api/auth/sessions/revoke-all", headers=master).status_code == 200
    assert not alive(ana)


# ----------------------------------------------------------- a token issued with a token


@pytest.mark.parametrize("body", [{"scope": "admin"}, {"scope": "admin", "expires_hours": 1}])
def test_a_token_issued_with_a_token_is_its_owner_s_and_holds_no_more(
    app: Any,  # noqa: F811
    body: dict[str, Any],
) -> None:
    make_account("olga", "owner", mfa=False)
    parent = issue("olga", "accounts.manage", "accounts.read", sudo=True)["token"]
    tokens = get_token_manager()

    made = browser(app).post(
        "/api/auth/tokens", headers=bearer(parent), json={"name": "second", **body}
    )

    assert made.status_code == 201, made.text
    assert made.json()["owner_account_id"] == tokens.accounts.require("olga").id
    held = tokens.verify_api_token(made.json()["token"], "testclient")
    assert held["permissions"] <= {"accounts.manage", "accounts.read", "self"}


def test_a_token_does_not_name_what_it_does_not_hold(app: Any) -> None:  # noqa: F811
    make_account("olga", "owner", mfa=False)
    parent = issue("olga", "accounts.manage", "accounts.read", sudo=True)["token"]

    refused = browser(app).post(
        "/api/auth/tokens",
        headers=bearer(parent),
        json={"name": "second", "scope": "admin", "permissions": ["apps.manage"]},
    )

    assert refused.status_code == 400, refused.text
    assert "apps.manage" in refused.text


def test_a_person_and_the_master_token_issue_what_they_always_did(app: Any) -> None:  # noqa: F811
    tokens = get_token_manager()
    master = bearer(tokens.generate_master_token())
    # A server with no account yet: the token the installation is driven with, nobody's.
    first = browser(app).post(
        "/api/auth/tokens", headers=master, json={"name": "first", "scope": "admin"}
    )
    assert first.status_code == 201, first.text
    assert first.json()["owner_account_id"] is None and first.json()["permissions"] is None

    make_account("ana", "admin", mfa=False)
    ana = signed_in(app, "ana")
    for scope in ("read", "deploy", "admin"):
        made = ana.post("/api/auth/tokens", json={"name": f"ana-{scope}", "scope": scope})
        assert made.status_code == 201, made.text
        assert made.json()["owner_account_id"] == tokens.accounts.require("ana").id
        expected = tokens.create_api_token(
            f"root-{scope}", scope, owner=tokens.accounts.require("ana")
        )
        assert made.json()["permissions"] == expected["permissions"]


def test_nobody_gives_by_a_scope_what_they_do_not_hold(app: Any) -> None:  # noqa: F811
    tokens = get_token_manager()
    issuer = frozenset({"self", "accounts.manage", "accounts.read"})

    record = tokens.create_api_token("narrow", "admin", issuer_permissions=issuer)
    whole = tokens.create_api_token("whole", "admin", issuer_permissions=ALL_PERMISSIONS)

    assert set(record["permissions"]) == issuer
    assert whole["permissions"] is None


# ------------------------------------------------------------------------ the one reading

#: Where the fields may be read: where payloads are written and read, and the records of a table
#: (a row of the store, not a payload), which are not anybody calling.
READERS: dict[str, str] = {
    "web/auth/payload.py": "the one reading",
    "web/auth/tokens.py": "writes the payload, from the rows of sessions and tokens",
    "web/permissions/principal.py": "reads it for the audit trail and the scope, below web.auth",
    "web/auth/sessions.py": "rows of the sessions table",
}

#: Names a row of a table is bound to, as opposed to whoever calls.
ROWS = frozenset({"record", "row", "entry", "item", "raw", "member"})


def _reads(tree: ast.AST) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr != "get" or not node.args:
                continue
            key, where = node.args[0], node.func.value
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load):
            key, where = node.slice, node.value
        else:
            continue
        if not isinstance(key, ast.Constant):
            continue
        if key.value not in ("account_id", "owner_account_id"):
            continue
        name = where.id if isinstance(where, ast.Name) else ast.unparse(where)
        if name not in ROWS:
            found.append((node.lineno, f"{name}: {key.value}"))
    return found


def test_nothing_else_reads_the_account_of_a_payload() -> None:
    offenders = [
        f"{path.relative_to(SOURCE)}:{line} {what}"
        for area in ("web", "terminal")
        for path in sorted((SOURCE / area).rglob("*.py"))
        if str(path.relative_to(SOURCE)) not in READERS
        for line, what in _reads(ast.parse(path.read_text(encoding="utf-8")))
    ]

    assert not offenders, (
        "Ask noust.web.auth which account is behind a request (account_id_of), which one is signed "
        "in (signed_in_account_id) and whether it is the master token (is_master):\n  "
        + "\n  ".join(offenders)
    )


def test_the_reading_is_seen_where_it_is() -> None:
    assert _reads(ast.parse('x = session.get("account_id")')) == [(1, "session: account_id")]
    assert _reads(ast.parse('x = payload["owner_account_id"]')) == [
        (1, "payload: owner_account_id")
    ]
    assert _reads(ast.parse('x = row["account_id"]')) == []
