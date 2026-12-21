# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A provisioning source undoes only its own doing, and takes in only what it could have made.

It switches back on an account it switched off itself, by its own name exactly, and not one somebody
switched off since. It attaches an existing account of the same e-mail only when that account holds no
more than the source could have given it, and never an owner's without a second factor.
"""

from __future__ import annotations

from typing import Any

import pytest

from noust.core.accounts import AccountManager
from noust.core.accounts.model import STATUS_ACTIVE, STATUS_DISABLED
from noust.core.accounts.scim import (
    SCHEMA_PATCH,
    SCHEMA_USER,
    ScimError,
    ScimManager,
    ScimService,
)
from noust.core.store import NoustStore
from tests.support.oidc_manager import (  # noqa: F401 - the fixtures of the manager tests
    PASSWORD,
    accounts,
    admin,
    cheap_hashes,
    clock,
    secure,
    store,
)

# ruff: noqa: F811


@pytest.fixture
def scim(store: NoustStore, accounts: AccountManager, clock: Any) -> ScimManager:
    return ScimManager(store, accounts=accounts, clock=clock)


def user_doc(name: str = "maria@acme.test", **extra: Any) -> dict[str, Any]:
    return {
        "schemas": [SCHEMA_USER],
        "userName": name,
        "externalId": f"ext-{name}",
        "emails": [{"value": name, "primary": True}],
        "active": True,
        **extra,
    }


def active(value: bool) -> dict[str, Any]:
    return {
        "schemas": [SCHEMA_PATCH],
        "Operations": [{"op": "replace", "path": "active", "value": value}],
    }


def service(scim: ScimManager, name: str, **changes: Any) -> ScimService:
    scim.configure(name, changes, actor="cli:root")
    return scim.service(
        scim.require_source(name),
        base_url="https://noust.test/api/scim/v2",
        client_ip="198.51.100.9",
    )


class TestSwitchingBackOn:
    def test_an_account_another_source_switched_off_is_not_taken_back(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        # Two sources whose names begin alike: "corp" and "corp2".
        other = service(scim, "corp2", link_by_email=True)
        other.delete_user(other.create_user(user_doc())["id"])
        assert accounts.require("maria").status == STATUS_DISABLED

        with pytest.raises(ScimError) as caught:
            service(scim, "corp", link_by_email=True).create_user(user_doc())

        assert caught.value.status == 409
        assert accounts.require("maria").status == STATUS_DISABLED

    def test_one_an_administrator_switched_off_since_stays_off(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        corp = service(scim, "corp")
        user = corp.create_user(user_doc())
        corp.patch_user(user["id"], active(False))
        accounts.enable("maria")
        accounts.disable("maria", "left the company")

        corp.patch_user(user["id"], active(True))

        account = accounts.require("maria")
        assert account.status == STATUS_DISABLED
        assert account.disabled_reason == "left the company"

    def test_its_own_is_switched_back_on(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        corp = service(scim, "corp")
        user = corp.create_user(user_doc())
        corp.patch_user(user["id"], active(False))

        corp.patch_user(user["id"], active(True))

        assert accounts.require("maria").status != STATUS_DISABLED


class TestTakingInAnAccount:
    def test_one_with_more_than_the_source_gives_is_not_attached(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        secure(accounts, "maria", "admin", person_ref="maria@acme.test")

        with pytest.raises(ScimError) as caught:
            service(scim, "corp", link_by_email=True).create_user(user_doc())

        assert caught.value.status == 409
        assert scim.data.find_user("corp", user_name="maria@acme.test") is None

    def test_one_the_source_could_have_made_is_attached(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        secure(accounts, "maria", "operator", person_ref="maria@acme.test")

        made = service(scim, "corp", link_by_email=True, default_role="admin").create_user(
            user_doc()
        )

        assert made["active"] is True
        assert accounts.require("maria").status == STATUS_ACTIVE

    @pytest.mark.parametrize("role", ["security", "auditor", "owner"])
    def test_a_role_only_a_person_gives_is_never_attached(
        self, scim: ScimManager, admin: Any, accounts: AccountManager, role: str
    ) -> None:
        # Under the standard profile an administrator holds what these hold, so the permissions
        # alone would let them through.
        secure(accounts, "sofia", role, person_ref="sofia@acme.test")

        with pytest.raises(ScimError) as caught:
            service(scim, "corp", link_by_email=True, default_role="admin").create_user(
                user_doc("sofia@acme.test")
            )

        assert caught.value.status == 409
        assert scim.data.find_user("corp", user_name="sofia@acme.test") is None

    def test_an_address_given_later_does_not_reach_another_account(
        self, scim: ScimManager, admin: Any, accounts: AccountManager
    ) -> None:
        secure(accounts, "maria", "admin", person_ref="maria@acme.test")
        corp = service(scim, "corp", link_by_email=True)
        nameless = corp.create_user({"schemas": [SCHEMA_USER], "userName": "m.lopez"})

        with pytest.raises(ScimError) as caught:
            corp.patch_user(
                nameless["id"],
                {
                    "schemas": [SCHEMA_PATCH],
                    "Operations": [
                        {"op": "replace", "path": "emails", "value": [{"value": "maria@acme.test"}]}
                    ],
                },
            )

        assert caught.value.status == 409
        assert scim.data.find_user("corp", account_id=accounts.require("maria").id) is None

    def test_an_owner_without_a_second_factor_is_never_attached(
        self, scim: ScimManager, accounts: AccountManager
    ) -> None:
        accounts.create("olga", "owner", password=PASSWORD, person_ref="olga@acme.test")
        secure(accounts, "root-admin", "admin")

        with pytest.raises(ScimError):
            service(scim, "corp", link_by_email=True, default_role="admin").create_user(
                user_doc("olga@acme.test")
            )


def test_a_source_switches_accounts_on_only_where_it_judges_them() -> None:
    """Switching an account on is decided in two places: taking one in, and the provider's own."""
    import ast
    import inspect

    from noust.core.accounts import scim as module

    tree = ast.parse(inspect.getsource(module))
    callers = set()
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "enable"
            ):
                callers.add(function.name)
    attach = next(
        f for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and f.name == "_attach"
    )
    judged = {
        node.func.attr
        for node in ast.walk(attach)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert callers == {"_attach", "_reactivate"}
    assert "_refuse_more_than_it_gives" in judged
