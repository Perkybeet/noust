# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An uploaded certificate is the server's: who may list them picks any, and a team's person is
answered about the ones its applications are already served with.
"""

from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import noust
from noust.core.certificate_store import (
    SOURCE_CUSTOM,
    CertificateSettings,
    CertificateStore,
    CustomCertificate,
)
from noust.deployers import certificates
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world

# ruff: noqa: F811

SHOP, BLOG = "shop.acme.example", "blog.globex.example"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    found = build_world(tmp_path, monkeypatch)
    records = CertificateStore(found.store)
    for name, hosts in (
        ("globex-wildcard", ("*.globex.example", "intranet.globex.example")),
        ("acme-origin", ("*.acme.example",)),
    ):
        records.save_custom(
            CustomCertificate(
                name, hosts, None, None, "EC", "AA", None, None, "root", "2026-12-01T00:00:00Z"
            )
        )
    return found


def serve(world: World, domain: str, name: str) -> None:
    CertificateStore(world.store).set_settings(
        CertificateSettings(domain=domain, source=SOURCE_CUSTOM, name=name)
    )


def choose(world: World, who: dict[str, str], name: str, domain: str = SHOP) -> Any:
    return world.client.put(
        f"/api/apps/{domain}/certificate", headers=who, json={"source": "custom", "name": name}
    )


def said(answer: Any, name: str) -> tuple[int, str]:
    """The whole answer but the name that was asked for, which is the caller's own."""
    return answer.status_code, answer.text.replace(name, "NAME")


@pytest.mark.parametrize("name", ["globex-wildcard", "acme-origin"])
def test_one_its_applications_do_not_use_is_answered_like_one_that_is_not_there(world, name):
    alice = world.as_("alice")

    missing = choose(world, alice, "not-there")
    answer = choose(world, alice, name)

    assert missing.status_code == 404
    assert said(answer, name) == said(missing, "not-there")
    assert answer.json()["coded"]["code"] == "scope.upload_not_here"
    assert "globex" not in answer.text.replace(name, "")


def test_one_of_another_teams_application_is_not_there_either(world):
    serve(world, BLOG, "globex-wildcard")

    assert choose(world, world.as_("alice"), "globex-wildcard").status_code == 404


def test_the_one_an_application_of_its_own_is_served_with_is_there(world):
    serve(world, SHOP, "globex-wildcard")

    answer = choose(world, world.as_("alice"), "globex-wildcard")

    assert answer.status_code == 400
    assert "does not cover" in answer.json()["detail"]


def test_one_that_covers_its_names_is_served_again(world, monkeypatch):
    serve(world, SHOP, "acme-origin")
    rendered: list[str] = []
    monkeypatch.setattr(
        certificates.domains,
        "site_deployer",
        lambda app, verbose=False: SimpleNamespace(
            obtain_certificate=lambda: None,
            refresh_site=lambda with_ssl: rendered.append(app.domain),
        ),
    )

    assert choose(world, world.as_("alice"), "acme-origin").status_code == 200
    assert rendered == [SHOP]


def test_who_runs_the_server_is_told_what_it_covers(world):
    for who in (world.as_("admin"), world.master):
        answer = choose(world, who, "globex-wildcard")

        assert answer.status_code == 400
        assert "*.globex.example" in answer.json()["hint"]
        assert "noust cert upload" in choose(world, who, "not-there").json()["hint"]


class TestThroughTheCentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    def test_the_server_answers_what_it_would_list_to_the_caller(self, world, bridge):
        body = {"source": "custom", "name": "globex-wildcard"}
        listed = bridge("alice", "GET", "/api/certs/uploaded")[1]
        answer = bridge("alice", "PUT", f"/api/apps/{SHOP}/certificate", json=body)[1]

        assert (answer.status_code == 404) == (listed.status_code != 200), answer.text


#: Who reads an upload by its name: a new one says here whose names it may give away.
READERS = {
    "deployers/certificates.py": "use_uploaded, which asks who may know the certificate",
    "managers/cert_manager.py": "the files an application is served with, by its own settings",
    "managers/custom_certificates.py": "the uploads' own routes and commands, which are the server's",
}


def test_every_reader_of_an_upload_by_name_is_known() -> None:
    root = Path(noust.__file__).parent
    found = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "get_custom"
    }

    assert found == set(READERS)
