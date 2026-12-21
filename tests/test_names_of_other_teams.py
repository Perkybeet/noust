# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A name that is another team's application's, or under it, is not given to a team.

An application, an alias, a site: whatever name a team asks for is judged before anything is recorded or
published, by where the name would live. The nearest name recorded above it decides, as it does for the
DNS and the certificates (``noust.managers.app_names``): one of the same team's is the team's, one of
another team's or of no team is not, and the answer is the one a taken name gets, without saying whose
it is. Who runs the server may use any name.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.dns_store import DnsAccount, DnsStore
from noust.core.exceptions import DomainConflictError
from noust.core.teams import bind
from noust.deployers import domains as domain_changes
from noust.managers.dns import records as records_module
from noust.managers.dns.accounts import DnsAccounts
from noust.web.api import dns as dns_api
from tests.support.dns_support import FakeProvider
from tests.support.node_bridge import build_bridge
from tests.support.node_teams_api import StoreManager, fleet, served  # noqa: F401
from tests.support.teams_support import World, build_world

# ruff: noqa: F811

SHOP, BLOG = "shop.acme.example", "blog.globex.example"
HERE = "8.8.4.4"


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


@pytest.fixture
def no_web_server(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the web server is told is left out: the decision and the DNS are what is looked at."""
    manager = SimpleNamespace(site_exists=lambda _name: False, config_path=lambda d: Path(d))
    monkeypatch.setattr(
        domain_changes,
        "_site_deployer",
        lambda app, verbose=False: SimpleNamespace(
            webserver_manager=lambda: manager, refresh_site=lambda with_ssl=False: None
        ),
    )
    monkeypatch.setattr(domain_changes, "find_overlaps", lambda *a, **k: [])
    monkeypatch.setattr(domain_changes, "_serves_tls", lambda app, dep: False)
    monkeypatch.setattr(domain_changes, "_adopt_served_names", lambda app, dep, log: ())


def alias(world: World, who: str, name: str) -> Any:
    return world.client.post(
        f"/api/apps/{SHOP}/domains", headers=world.as_(who), json={"domain": name, "dns": True}
    )


def unavailable(answer: Any) -> bool:
    coded = answer.json().get("coded") or {}
    return answer.status_code == 409 and coded.get("code") == "names.unavailable"


#: Names another team's application answers on, or that hang from one, written every way they arrive.
OTHERS = [
    "api." + BLOG,
    "API." + BLOG.upper(),
    "x.y." + BLOG,
    "*." + BLOG,
    "*.globex.example",
]


@pytest.mark.usefixtures("no_web_server")
class TestAnAlias:
    @pytest.mark.parametrize("name", OTHERS)
    def test_under_another_team_s_name_is_not_given(
        self, world: World, provider: FakeProvider, name: str
    ) -> None:
        answer = alias(world, "alice", name)

        assert unavailable(answer), answer.text
        assert "globex" not in answer.json()["detail"].replace(name.lower().rstrip("."), "")
        assert provider.calls == []
        assert name.lower().rstrip(".") not in {r.domain for r in world.store.list_domains(SHOP)}

    def test_one_written_with_a_final_dot_is_not_given_either(
        self, world: World, provider: FakeProvider
    ) -> None:
        answer = alias(world, "alice", "api." + BLOG + ".")

        assert answer.is_client_error, answer.text
        assert provider.calls == []

    def test_under_its_own_name_is_given(self, world: World, provider: FakeProvider) -> None:
        answer = alias(world, "alice", "v2." + SHOP)

        assert answer.status_code == 201, answer.text
        assert provider.calls

    def test_whoever_runs_the_server_gives_any(self, world: World, provider: FakeProvider) -> None:
        answer = alias(world, "admin", "api." + BLOG)

        assert answer.status_code == 201, answer.text

    def test_through_the_central_the_same(
        self,
        world: World,
        fleet: StoreManager,
        provider: FakeProvider,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        bridge = build_bridge(world, monkeypatch)
        reached, answer = bridge(
            "alice", "POST", f"/api/apps/{SHOP}/domains", json={"domain": "api." + BLOG}
        )

        assert reached and unavailable(answer), answer.text
        assert provider.calls == []


class TestANewApplication:
    @pytest.mark.parametrize("name", ["api." + BLOG, "x." + BLOG])
    def test_under_another_team_s_name_is_not_made(self, world: World, name: str) -> None:
        body = {"domain": name, "source": "https://x.test/r.git"}

        answer = world.client.post("/api/apps", json=body, headers=world.as_("alice"))

        assert unavailable(answer), answer.text

    def test_under_its_own_team_s_name_is_made(self, world: World) -> None:
        body = {"domain": "api." + SHOP, "source": "https://x.test/r.git"}

        answer = world.client.post("/api/apps", json=body, headers=world.as_("alice"))

        assert answer.status_code == 202, answer.text

    def test_whoever_runs_the_server_makes_any(self, world: World) -> None:
        world.client.put("/api/teams/active", json={"team": "acme"}, headers=world.as_("admin"))
        body = {"domain": "api." + BLOG, "source": "https://x.test/r.git"}

        answer = world.client.post("/api/apps", json=body, headers=world.as_("admin"))

        assert answer.status_code == 202, answer.text

    def test_a_clone_under_another_team_s_name_is_not_made(self, world: World) -> None:
        answer = world.client.post(
            f"/api/apps/{SHOP}/clone", json={"domain": "api." + BLOG}, headers=world.as_("alice")
        )

        assert unavailable(answer), answer.text

    def test_a_site_under_another_team_s_name_is_not_made(self, world: World) -> None:
        answer = world.client.post(
            "/api/sites", json={"domain": "api." + BLOG}, headers=world.as_("alice")
        )

        assert unavailable(answer), answer.text

    def test_every_way_an_application_arrives_is_judged_where_its_row_is_made(
        self, world: World, tmp_path: Path
    ) -> None:
        from noust.core.teams.ownership import ownership_target
        from noust.deployers.helpers.registration import StoreRegistrar
        from noust.web.server import get_token_manager

        alice = get_token_manager().accounts.find("alice")
        assert alice is not None and alice.id is not None
        acme = world.targets["acme"]

        def register(domain: str) -> Any:
            return StoreRegistrar(world.store).register_app(
                domain=domain,
                app_type="static",
                source="",
                branch=None,
                port=None,
                app_path=tmp_path / domain,
                webserver="nginx",
                ssl_enabled=False,
                status="deploying",
                is_static=True,
                env_vars={},
            )

        with (
            bind(world.teams.scope_for(alice.id, "viewer")),
            ownership_target(acme.project_id, acme.environment_id),
        ):
            with pytest.raises(DomainConflictError):
                register("api." + BLOG)
            assert register("api." + SHOP).domain == "api." + SHOP
        assert world.store.get_app("api." + BLOG) is None


#: Where a name becomes an application's, and why each judges it or need not.
RECORDERS = {
    ("deployers/helpers/registration.py", "create_app"): "require_name_for, before",
    ("cli/commands/store.py", "create_app"): "root importing an export of this server",
    ("deployers/domains.py", "add_domain"): "require_name_for in _add_domain; the rest put back or "
    "adopt the application's own names",
    ("deployers/base/site_service.py", "add_domain"): "www. of the application's own name",
}


def test_every_place_a_name_is_recorded_for_an_application_is_named() -> None:
    """A new place that records a name has to say how the name is judged there."""
    import ast

    import noust

    root = Path(noust.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"create_app", "add_domain"}
                and "store"
                in {getattr(node.func.value, "attr", None), getattr(node.func.value, "id", None)}
            ):
                found.add((path.relative_to(root).as_posix(), node.func.attr))
    assert found == set(RECORDERS)


def test_every_door_that_names_a_new_application_judges_the_name() -> None:
    import ast
    import inspect

    from noust.web.api import deps

    source = inspect.getsource(deps.require_free_name)
    called = {
        node.func.id
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "require_name_for" in called
    assert "team_id" in inspect.signature(deps.require_free_name).parameters
