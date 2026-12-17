# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What an application's person may publish in the DNS accounts of the server: its own names, here.

The accounts hold whole zones. A team's person points the names of its applications at this server, and
any other name, any other place and a record that was already there are for who runs the server.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

import noust
from noust.core.dns_store import DnsAccount, DnsStore
from noust.core.store import NoustStore, Site
from noust.managers.app_names import is_name_of
from noust.managers.dns import records as records_module
from noust.managers.dns.accounts import DnsAccounts
from noust.managers.dns.records import ManagedDns
from noust.web.api import dns as dns_api
from tests.support.dns_support import FakeProvider
from tests.support.node_bridge import Bridge, build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world, make_app, unowned_token

# ruff: noqa: F811

SHOP, BLOG = "shop.acme.example", "blog.globex.example"
HERE, ELSEWHERE = "8.8.4.4", "9.9.9.9"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def provider(world: World, monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    fake = FakeProvider("globex.example", "acme.example")
    DnsStore(world.store).save_account(DnsAccount(name="cf", kind="cloudflare", automatic=True))
    monkeypatch.setattr(DnsAccounts, "provider", lambda self, _name: fake)
    for module in (records_module, dns_api):
        monkeypatch.setattr(module, "server_addresses", lambda: [HERE])
    return fake


def ask(world: World, who: dict[str, str], **body: Any) -> Any:
    return world.client.post(f"/api/apps/{SHOP}/dns", headers=who, json=body)


class TestTheNames:
    @pytest.mark.parametrize(
        "name",
        [
            BLOG,
            BLOG.upper(),
            "api." + BLOG,
            "mail.globex.example",
            "acme.example",
            "www.acme.example",
        ],
    )
    def test_a_name_that_is_not_the_application_s_is_refused(self, world, provider, name):
        answer = ask(world, world.as_("alice"), hostname=name, content=HERE)

        assert answer.status_code == 403, answer.text
        assert answer.json()["coded"]["code"] == "scope.name_not_of_app"
        assert provider.calls == []

    @pytest.mark.parametrize("name", [SHOP, "www." + SHOP, "a.b." + SHOP])
    def test_its_own_and_what_is_under_them_are_published(self, world, provider, name):
        answer = ask(world, world.as_("alice"), hostname=name)

        assert answer.status_code == 200, answer.text
        assert provider.holds("acme.example", name, "A", HERE)

    def test_a_name_under_its_own_that_another_application_has_is_refused(
        self, world, provider, tmp_path
    ):
        make_app(world.store, "api." + SHOP, world.targets["globex"], tmp_path)

        for name in ("api." + SHOP, "v2.api." + SHOP, "*." + SHOP):
            assert ask(world, world.as_("alice"), hostname=name).status_code == 403
        assert ask(world, world.as_("alice"), hostname="www." + SHOP).status_code == 200


class TestWhereTheyPoint:
    @pytest.mark.parametrize(
        "place", [{"content": ELSEWHERE}, {"content": "host.example.net", "type": "CNAME"}]
    )
    def test_another_place_than_this_server_is_refused(self, world, provider, place):
        answer = ask(world, world.as_("alice"), hostname=SHOP, **place)

        assert answer.status_code == 403, answer.text
        assert answer.json()["coded"]["code"] == "scope.server_role"
        assert provider.calls == []

    def test_a_record_that_was_already_there_is_not_replaced(self, world, provider):
        """A free name of the zone can be given to an application; what it served is not its own."""
        world.store.add_domain(SHOP, "mail.acme.example", "alias")
        provider.seed("acme.example", "mail.acme.example", "A", ELSEWHERE)
        there = ask(world, world.as_("alice"), hostname="mail.acme.example").json()

        answer = ask(
            world,
            world.as_("alice"),
            hostname="mail.acme.example",
            replace_record=there["record_id"],
            replace_current=there["current"],
        )

        assert answer.status_code == 403, answer.text
        assert provider.holds("acme.example", "mail.acme.example", "A", ELSEWHERE)

    def test_one_noust_made_for_the_application_is_moved(self, world, provider, monkeypatch):
        assert ask(world, world.as_("alice"), hostname=SHOP).status_code == 200
        monkeypatch.setattr(records_module, "server_addresses", lambda: ["8.8.8.8"])
        there = ask(world, world.as_("alice"), hostname=SHOP, content="8.8.8.8").json()

        answer = ask(
            world,
            world.as_("alice"),
            hostname=SHOP,
            content="8.8.8.8",
            replace_record=there["record_id"],
            replace_current=there["current"],
        )

        assert answer.status_code == 200, answer.text
        assert provider.holds("acme.example", SHOP, "A", "8.8.8.8")


class TestWhoRunsTheServer:
    def test_the_administrator_and_the_master_token_publish_any(self, world, provider):
        for number, who in enumerate((world.as_("admin"), world.master)):
            name = f"host{number}.globex.example"
            provider.seed("globex.example", name, "A", HERE)
            there = ask(world, who, hostname=name, content=ELSEWHERE).json()
            answer = ask(
                world,
                who,
                hostname=name,
                content=ELSEWHERE,
                replace_record=there["record_id"],
                replace_current=there["current"],
            )
            assert answer.status_code == 200, answer.text
            assert provider.holds("globex.example", name, "A", ELSEWHERE)

    def test_a_token_nobody_owns_publishes_any_when_it_manages_the_server(self, world, provider):
        """The route asks for less, so reaching it says nothing of the rest."""
        apps = unowned_token("apps.read", "apps.manage")
        server = unowned_token("apps.read", "apps.manage", "server.manage")

        for body, code in (
            ({"hostname": "mail.globex.example"}, "scope.name_not_of_app"),
            ({"hostname": SHOP, "content": ELSEWHERE}, "scope.server_role"),
        ):
            assert ask(world, apps, **body).json()["coded"]["code"] == code
            assert ask(world, server, **body).status_code == 200
        assert ask(world, apps, hostname="www." + SHOP).status_code == 200

    def test_the_command_line_publishes_any(self, world, provider):
        ManagedDns().ensure("host.globex.example", ELSEWHERE, app_domain=SHOP)

        assert provider.holds("globex.example", "host.globex.example", "A", ELSEWHERE)


class TestThroughACentral:
    @pytest.fixture
    def bridge(self, world: World, fleet: StoreManager, monkeypatch: pytest.MonkeyPatch) -> Bridge:
        return build_bridge(world, monkeypatch)

    @pytest.mark.parametrize(
        ("who", "body", "status"),
        [
            ("alice", {"hostname": SHOP}, 200),
            ("alice", {"hostname": "mail.globex.example"}, 403),
            ("alice", {"hostname": SHOP, "content": ELSEWHERE}, 403),
            ("admin", {"hostname": "mail.globex.example", "content": ELSEWHERE}, 200),
        ],
    )
    def test_the_server_answers_as_it_does_here(self, provider, bridge, who, body, status):
        reached, answer = bridge(who, "POST", f"/api/apps/{SHOP}/dns", json=body)

        assert (reached, answer.status_code) == (True, status), answer.text

    @pytest.mark.parametrize("version", ["4.3.0", "4.2.1"])
    def test_a_server_from_before_is_still_asked(self, provider, bridge, version):
        bridge.runs(version, "acme-1")

        assert bridge("alice", "POST", f"/api/apps/{SHOP}/dns", json={"hostname": SHOP})[0] is True


def test_the_nearest_recorded_name_decides(world: World, tmp_path: Path) -> None:
    store: NoustStore = world.store
    store.add_domain(SHOP, "*.wild.example", "alias")
    store.create_site(Site(domain="files.acme.example", config_path="/etc/nginx/x"))

    assert is_name_of(store, SHOP, "any.wild.example")
    assert not is_name_of(store, SHOP, "wild.example")
    assert not is_name_of(store, SHOP, "a.files.acme.example")
    assert is_name_of(store, "files.acme.example", "files.acme.example")
    assert not is_name_of(store, SHOP, "example")
    assert not is_name_of(store, SHOP, "notshop.acme.example")


#: What writes a record at a provider's account, and what holds it to somebody's names. Noust's own DNS
#: server (``authdns``) is the server's, every route of it.
WRITERS = {
    "managers/dns/records.py:ensure": "the names of the application, or the server's role",
    "managers/dns/records.py:_create": "called by ensure",
    "managers/dns/challenge.py:present": "the proof of a certificate, whose names were held already",
}


def test_every_way_to_write_a_record_at_a_provider_is_one_that_was_judged() -> None:
    """Another one would be another way round the names: it goes through ``ensure``."""
    root = Path(noust.__file__).parent
    writers: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        if "authdns" in str(path) or path.name == "dns_zone.py":
            continue
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef):
                continue
            for call in ast.walk(function):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr in ("create_record", "update_record")
                ):
                    writers.add(f"{path.relative_to(root)}:{function.name}")

    assert writers == set(WRITERS)
