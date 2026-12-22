# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What naming something of another team in a preview's settings or a certificate's choice gives: nothing.

A preview is an application of its own with a free name, like any a team creates, and uploading a
certificate and listing the uploaded ones is for who runs the server.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from noust.core.dns_store import DnsAccount, DnsStore
from noust.managers import previews
from noust.managers.dns.accounts import DnsAccounts
from tests.support.dns_support import FakeProvider
from tests.support.teams_support import World, build_world

SHOP = "shop.acme.example"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    return build_world(tmp_path, monkeypatch)


def test_a_base_for_previews_writes_no_record_in_its_zone(world, monkeypatch):
    provider = FakeProvider("globex.example")
    DnsStore(world.store).save_account(DnsAccount(name="cf", kind="cloudflare", automatic=True))
    monkeypatch.setattr(DnsAccounts, "provider", lambda self, _name: provider)
    monkeypatch.setattr(previews, "install_sweep_timer", lambda *_a, **_k: None)
    row = world.store.get_app(SHOP)
    row.source, row.layout, row.app_type = "https://git.example.com/a/b.git", "releases", "nextjs"
    world.store.update_app(row)

    answer = world.client.put(
        f"/api/apps/{SHOP}/previews/settings",
        headers=world.as_("alice"),
        json={"base_domain": "blog.globex.example"},
    )

    assert answer.status_code == 409, answer.text
    assert "names.unavailable" in answer.text
    assert "globex" not in answer.text.replace("blog.globex.example", "")
    assert provider.calls == []


def test_the_uploaded_certificates_are_the_server_s(world):
    alice = world.as_("alice")

    upload = world.client.post(
        "/api/certs/uploaded",
        headers=alice,
        json={"name": "x", "certificate": "a", "private_key": "b"},
    )

    assert upload.status_code == 403
    assert world.client.get("/api/certs/uploaded", headers=alice).status_code == 403
