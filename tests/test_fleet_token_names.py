# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A central is told by the scope of its token; the token's name only says which central it is.

So the names are kept for those tokens, a token somebody named that way before goes on working as
the ordinary one it is, and what asks which central is calling reads the scope first.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

import noust
from noust.cli.app import cli as root_cli
from noust.core.audit.actor import Actor, actor_person, actor_words
from noust.core.exceptions import SecurityError
from noust.core.fleet_tokens import central_calling, is_reserved_name
from noust.web.auth import CSRF_HEADER_NAME, STATE_DIR_ENV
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

TAKEN = ["fleet-office", "fleet-office.2", " Fleet-office", "FLEET-x", "fleet-x on behalf of ana"]


@pytest.mark.parametrize("name", TAKEN)
def test_no_other_token_is_issued_with_the_name_of_a_central(app: Any, name: str) -> None:  # noqa: F811
    tokens = get_token_manager()
    with pytest.raises(SecurityError, match="starts with fleet-"):
        tokens.create_api_token(name, "read")

    make_account("ana", "admin", mfa=False)
    ana = browser(app)
    answer = ana.post("/api/auth/login", json={"username": "ana", "password": PASSWORD})
    ana.headers[CSRF_HEADER_NAME] = answer.json()["csrf_token"]
    for row in tokens.sessions.list_active(tokens.accounts.require("ana").id):
        tokens.elevate(str(row["sid"]))
    refused = ana.post("/api/auth/tokens", json={"name": name, "scope": "read"})

    assert refused.status_code == 400, refused.text
    assert refused.json()["coded"]["code"] == "tokens.name_of_a_central"
    assert tokens.list_api_tokens() == []


def test_nor_at_the_terminal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STATE_DIR_ENV, str(tmp_path / "state"))
    result = CliRunner().invoke(root_cli, ["token", "create", "fleet-office", "--scope", "read"])

    assert result.exit_code != 0
    assert "starts with fleet-" in f"{result.output}{result.exception}"


@pytest.mark.parametrize("name", ["ci-deploy", "my-fleet-deploy", "fleet", "fleetwide"])
def test_every_other_name_is_free(app: Any, name: str) -> None:  # noqa: F811
    assert get_token_manager().create_api_token(name, "read")["name"] == name
    assert not is_reserved_name(name)


def test_a_central_still_gets_its_token(app: Any) -> None:  # noqa: F811
    issued = get_token_manager().create_fleet_token("fleet-office")

    assert central_calling({"fleet": True, "token_name": issued["name"]}) == "office"
    assert central_calling({"type": "api_token", "token_name": issued["name"]}) is None


def test_one_named_so_before_works_and_is_no_central(app: Any) -> None:  # noqa: F811
    tokens = get_token_manager()
    make_account("ana", "admin", mfa=False)
    issued = tokens.create_api_token("ci", "admin", owner=tokens.accounts.require("ana"))
    tokens.sessions._conn.execute("UPDATE api_tokens SET name = 'fleet-office'")
    client = browser(app)
    client.headers["Authorization"] = f"Bearer {issued['token']}"

    assert client.get("/api/auth/verify").status_code == 200
    said = client.put("/api/backup-collection/held", json={"items": []})

    assert said.status_code == 400, said.text
    assert said.json()["coded"]["code"] == "backup_collection.central_says_copies_server"
    assert client.get("/api/auth/fleet/self").json()["central"] is None


def test_the_name_of_a_token_does_not_say_who_acted() -> None:
    label = "token:nightly on behalf of marta"

    assert Actor.from_label(label).kind == "token"
    assert Actor.from_label(label).label == label
    assert actor_words(label) == label and actor_person(label) == label
    assert actor_words("fleet-fra-1 on behalf of marta") == "marta (from the central fra-1)"


def test_who_asks_which_central_is_calling_reads_the_scope() -> None:
    web = Path(noust.__file__).resolve().parent / "web"
    # What notes a central's call is given the payload of a fleet token and of nothing else.
    allowed = {"auth/fleet.py"}

    readers = {
        str(path.relative_to(web))
        for path in web.rglob("*.py")
        if "central_of_token" in path.read_text(encoding="utf-8")
    }

    assert readers <= allowed, "Ask noust.core.fleet_tokens.central_calling, which reads the scope"
