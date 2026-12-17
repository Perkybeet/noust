# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Opening a way into an account is one decision, whichever door it is asked at.

A recovery, a link to a person at a sign-in source, taking off the second factor, the address its
links are mailed to and the person it belongs to all end with somebody holding the account and its
role. ``AccountManager.check_grant`` judges them: an owner's account is reached by an owner, and
whoever governs accounts reaches the rest and their own. ``test_every_route_that_governs_accounts``
walks the routes, so the next one says which of the two it is.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from noust.core.accounts.directory import DirectoryManager
from noust.core.accounts.oidc import OidcManager
from noust.core.accounts.saml import SamlManager
from noust.web.permissions import Permission
from noust.web.permissions.registry import route_map
from noust.web.server import get_token_manager
from tests.support.ldap_support import FakeDirectory
from tests.support.oidc_support import FakeIdP
from tests.support.saml_support import make_identity
from tests.support.web_oidc import (  # noqa: F401 - fixtures
    PASSWORD,
    app,
    browser,
    cheap_hashes,
    idp,
    make_account,
    store,
)
from tests.support.web_oidc import configure as configure_oidc

pytest.importorskip("cryptography")

LINK = "/api/auth/oidc/identities"

#: Every route that opens or clears a way into an account: its method, its path with the account
#: in the place of ``USER``, and the body that asks for it.
DOORS: dict[str, tuple[str, str, dict[str, Any] | None]] = {
    "recovery": ("POST", "/api/auth/invitations", {"username": "USER", "recover": True}),
    "link at an OpenID Connect provider": (
        "POST",
        LINK,
        {"provider": "corp", "username": "USER", "subject": "sub-of-somebody"},
    ),
    "link at a SAML provider": (
        "POST",
        LINK,
        {"provider": "paper", "username": "USER", "subject": "name-id-of-somebody"},
    ),
    "link at a directory": (
        "POST",
        LINK,
        {"provider": "tree", "username": "USER", "subject": "uuid-of-somebody"},
    ),
    "second factor": ("POST", "/api/auth/accounts/USER/reset-mfa", None),
    "address": ("PATCH", "/api/auth/accounts/USER", {"email": "somebody@acme.test"}),
    "person": ("PATCH", "/api/auth/accounts/USER", {"person_ref": "somebody@acme.test"}),
    "role": ("PUT", "/api/auth/accounts/USER/roles", {"roles": ["viewer"]}),
}

#: The routes the doors above are asked at.
JUDGED = frozenset(
    {
        ("POST", "/api/auth/invitations"),
        ("POST", LINK),
        ("POST", "/api/auth/accounts/{username}/reset-mfa"),
        ("PATCH", "/api/auth/accounts/{username}"),
        ("PUT", "/api/auth/accounts/{username}/roles"),
        # Who answers for the people of a source that an owner signs in through.
        ("PUT", "/api/auth/saml/config/{provider}"),
        ("PUT", "/api/auth/ldap/directories/{name}"),
    }
)

_BY_ROLE = "gives the owner role only when an owner asks (test_web_roles.py)"
_SHUTS = "takes a way in away and never the last one"
_SOURCE = (
    "links nobody: its people are filed under the address it answers at, so another provider's are "
    "other people; the account's own second factor is asked whatever it answers"
)
_ROLE = "says what a role other than the owner's holds"

#: The other routes of whoever governs accounts, and why none of them opens an owner's account.
NOT_A_WAY_IN: dict[tuple[str, str], str] = {
    ("POST", "/api/auth/accounts"): _BY_ROLE,
    ("POST", "/api/access/bindings"): _BY_ROLE,
    ("DELETE", "/api/auth/accounts/{username}"): _SHUTS,
    ("POST", "/api/auth/accounts/{username}/disable"): _SHUTS,
    ("DELETE", "/api/auth/oidc/identities/{identity_id}"): _SHUTS,
    ("DELETE", "/api/access/bindings/{binding_id}"): _SHUTS,
    ("POST", "/api/auth/accounts/{username}/enable"): "its own credentials work again, as before",
    ("POST", "/api/auth/accounts/{username}/unlock"): "its own credentials work again, as before",
    ("PUT", "/api/auth/oidc/config/{provider}"): _SOURCE,
    ("DELETE", "/api/auth/oidc/config/{provider}"): _SHUTS,
    ("POST", "/api/auth/oidc/config/{provider}/test"): "tries the source and changes nothing",
    ("DELETE", "/api/auth/saml/config/{provider}"): _SHUTS,
    ("POST", "/api/auth/saml/config/{provider}/test"): "tries the source and changes nothing",
    ("DELETE", "/api/auth/ldap/directories/{name}"): _SHUTS,
    ("POST", "/api/auth/ldap/directories/{name}/test"): "tries the source and changes nothing",
    (
        "PUT",
        "/api/auth/scim/sources/{name}",
    ): "says whose accounts it provisions; nobody signs in by it",
    ("DELETE", "/api/auth/scim/sources/{name}"): _SHUTS,
    ("POST", "/api/auth/exceptions"): "lets one person hold two roles; the owner's rule reads none",
    ("DELETE", "/api/auth/exceptions/{exception_id}"): "ends one",
    ("PUT", "/api/auth/oidc/local-login"): "says whether passwords are accepted",
}


@pytest.fixture
def sources(app: Any, idp: FakeIdP, real_config: Any) -> Iterator[None]:  # noqa: F811
    """A server with the three kinds of sign-in source, and nobody linked at any of them."""
    tokens = get_token_manager()
    make_account("olga", "owner")
    make_account("ona", "owner")
    make_account("sara", "security")
    make_account("vera", "viewer")
    configure_oidc(idp, provisioning="off")
    _key, pem = make_identity()
    SamlManager(tokens.accounts.store, accounts=tokens.accounts).configure(
        "paper",
        {
            "idp_entity_id": "https://idp.acme.test/metadata",
            "sso_url": "https://idp.acme.test/sso",
            "certificates": [pem],
            "label": "Paper",
        },
        by=None,
    )
    real_config.set("security.allow_private_hosts", ["localhost"])
    with FakeDirectory([]) as directory:
        DirectoryManager(tokens.accounts.store, accounts=tokens.accounts).configure(
            "tree",
            {
                "host": "localhost",
                "port": directory.port,
                "tls": "none",
                "user_base": "ou=people,dc=acme,dc=test",
                "user_filter": "(uid={username})",
                "label": "Tree",
            },
            by=None,
        )
        yield


def as_account(app: Any, username: str) -> dict[str, str]:  # noqa: F811
    """A token that acts as the account in sudo mode: the caller, without a browser to sign in."""
    tokens = get_token_manager()
    issued = tokens.create_api_token(
        f"{username}-token",
        "admin",
        owner=tokens.accounts.require(username),
        permissions=["accounts.manage", "accounts.read"],
        allow_elevated=True,
    )
    return {"Authorization": f"Bearer {issued['token']}"}


def as_session(app: Any, username: str) -> Any:  # noqa: F811
    """The account signed in in a browser of its own, in sudo mode."""
    from noust.web.auth import CSRF_HEADER_NAME

    tokens = get_token_manager()
    account = tokens.accounts.require(username)
    client = browser(app)
    codes = tokens.accounts.regenerate_backup_codes(account.id)
    body = {"username": username, "password": PASSWORD, "totp_code": codes[0]}
    answer = client.post("/api/auth/login", json=body)
    assert answer.status_code == 200, answer.text
    client.headers[CSRF_HEADER_NAME] = answer.json()["csrf_token"]
    for row in tokens.sessions.list_active(account.id):
        tokens.elevate(str(row["sid"]))
    return client


def ask(client: Any, door: str, username: str, headers: dict[str, str] | None = None) -> Any:
    method, path, body = DOORS[door]
    body = {k: username if v == "USER" else v for k, v in body.items()} if body else None
    return client.request(method, path.replace("USER", username), json=body, headers=headers or {})


def code_of(response: Any) -> str | None:
    coded = response.json().get("coded")
    return str(coded["code"]) if coded else None


@pytest.mark.parametrize("door", DOORS)
@pytest.mark.parametrize("how", ["session", "token"])
def test_an_owner_s_account_is_opened_by_an_owner(
    app: Any,  # noqa: F811
    sources: None,
    door: str,
    how: str,
) -> None:
    before = get_token_manager().accounts.require("olga")
    if how == "session":
        refused = ask(as_session(app, "sara"), door, "olga")
    else:
        refused = ask(browser(app), door, "olga", as_account(app, "sara"))

    assert refused.status_code == 400, refused.text
    assert code_of(refused) == "roles.owner_by_owner", refused.text
    accounts = get_token_manager().accounts
    assert accounts.require("olga") == before
    assert OidcManager(accounts.store, accounts=accounts).identities("olga") == []

    if how == "session":
        done = ask(as_session(app, "ona"), door, "olga")
    else:
        done = ask(browser(app), door, "olga", as_account(app, "ona"))
    assert done.status_code in (200, 201), done.text


@pytest.mark.parametrize("door", DOORS)
def test_whoever_governs_accounts_opens_the_account_of_anybody_else(
    app: Any,  # noqa: F811
    sources: None,
    door: str,
) -> None:
    body_role = "operator" if door == "role" else None
    client = as_session(app, "sara")
    if body_role:
        done = client.put("/api/auth/accounts/vera/roles", json={"roles": [body_role]})
    else:
        done = ask(client, door, "vera")

    assert done.status_code in (200, 201), done.text


@pytest.mark.parametrize("door", DOORS)
def test_root_opens_any_account(app: Any, sources: None, door: str) -> None:  # noqa: F811
    master = {"Authorization": f"Bearer {get_token_manager().generate_master_token()}"}

    assert ask(browser(app), door, "olga", master).status_code in (200, 201)


@pytest.mark.parametrize("username", ["olga", "sara"])
def test_a_person_links_their_own_account_and_changes_their_own_address(
    app: Any,  # noqa: F811
    sources: None,
    username: str,
) -> None:
    client = as_session(app, username)

    for door in ("link at an OpenID Connect provider", "link at a SAML provider", "address"):
        done = ask(client, door, username)
        assert done.status_code in (200, 201), f"{door}: {done.text}"
    # What takes off the proof the person is asked for, or says who they are, is another's to do.
    for door in ("second factor", "person", "recovery"):
        refused = ask(client, door, username)
        assert refused.status_code == 400, f"{door}: {refused.text}"


def test_changing_the_name_of_an_owner_opens_nothing(app: Any, sources: None) -> None:  # noqa: F811
    client = as_session(app, "sara")
    accounts = get_token_manager().accounts
    accounts.set_email("olga", "olga@acme.test", by=None)

    # A form sends back the address and the person it read.
    done = client.patch(
        "/api/auth/accounts/olga",
        json={"display_name": "Olga", "email": "olga@acme.test", "person_ref": ""},
    )

    assert done.status_code == 200, done.text
    assert accounts.require("olga").display_name == "Olga"


@pytest.mark.parametrize("door", ["second factor", "link at an OpenID Connect provider"])
def test_a_second_person_approves_it_where_the_server_asks_for_one(
    app: Any,  # noqa: F811
    sources: None,
    real_config: Any,
    door: str,
) -> None:
    real_config.set("approval.enabled", True)

    held = ask(as_session(app, "ona"), door, "vera")

    assert held.status_code == 202, held.text
    assert get_token_manager().accounts.require("vera").has_mfa


def _other_keys() -> dict[str, Any]:
    return {"certificates": [make_identity("rsa", "another.acme.test")[1]]}


#: What says who answers for the people of a source, and what does not.
SOURCES = {
    "a SAML provider": ("/api/auth/saml/config/paper", "link at a SAML provider", _other_keys),
    "a directory": (
        "/api/auth/ldap/directories/tree",
        "link at a directory",
        lambda: {"user_base": "ou=others,dc=acme,dc=test"},
    ),
}


@pytest.mark.parametrize("source", SOURCES)
def test_who_answers_for_an_owner_with_no_second_factor_is_an_owner_s_decision(
    app: Any,  # noqa: F811
    sources: None,
    source: str,
) -> None:
    path, door, change = SOURCES[source]
    again = {"subject_attribute": "uid"}
    accounts = get_token_manager().accounts
    root = {"Authorization": f"Bearer {get_token_manager().generate_master_token()}"}
    assert ask(browser(app), door, "olga", root).status_code == 201
    sara = as_session(app, "sara")

    # The second factor of olga is asked whatever the source answers.
    assert sara.put(path, json=change()).status_code == 200

    accounts.reset_mfa("olga", by=None)
    refused = sara.put(path, json=again)
    assert refused.status_code == 400, refused.text
    assert code_of(refused) == "roles.owner_source"
    assert sara.put(path, json={"label": "Another name"}).status_code == 200

    assert as_session(app, "ona").put(path, json=again).status_code == 200


def test_a_second_provider_does_not_answer_for_the_first_one_s_owner(
    app: Any,  # noqa: F811
    sources: None,
) -> None:
    root = {"Authorization": f"Bearer {get_token_manager().generate_master_token()}"}
    assert ask(browser(app), "link at a SAML provider", "olga", root).status_code == 201
    get_token_manager().accounts.reset_mfa("olga", by=None)
    body = {
        "idp_entity_id": "https://idp.acme.test/metadata",
        "sso_url": "https://idp.acme.test/sso",
        "label": "Copy",
        **_other_keys(),
    }

    refused = as_session(app, "sara").put("/api/auth/saml/config/copy", json=body)

    assert refused.status_code == 400 and code_of(refused) == "roles.owner_source", refused.text


def test_every_route_that_governs_accounts_is_judged_or_opens_nothing() -> None:
    prefixes = ("/api/auth/", "/api/access/bindings")
    governing = {
        route
        for route, permission in route_map().items()
        if permission == Permission.ACCOUNTS_MANAGE
        and route[0] != "GET"
        and route[1].startswith(prefixes)
    }

    assert set(NOT_A_WAY_IN).isdisjoint(JUDGED)
    missing = governing - JUDGED - set(NOT_A_WAY_IN)
    assert not missing, (
        f"Say whether these open a way into an account: {sorted(missing)}. One that does is judged "
        "by AccountManager.check_grant and goes in JUDGED with a door; the rest go in NOT_A_WAY_IN."
    )
    assert (JUDGED | set(NOT_A_WAY_IN)) <= governing, "A route listed here is gone"
