# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Which ports the routes of a repository's ``noust.nginx.yaml`` may be sent to: those of its application.

Whoever deploys it: the file is the repository's. A stack routes between the ports it publishes, a process
to the ones it was given and the ones it answers on, and the rest of the server is the operator's to give.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

import noust
from noust.core.runner import FakeRunner
from noust.core.store import App, NoustStore, Service
from noust.deployers import bluegreen
from noust.deployers.base import state
from noust.deployers.bluegreen import Listener
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import route_ports
from noust.deployers.nodejs import NodeJSDeployer
from noust.managers import site_topology
from noust.managers.nginx_manager import NginxManager
from noust.managers.service_manager import ServiceManager
from noust.managers.siteconf.tree import Block, Directive, parse
from tests.support.docker_compose_sites import (  # noqa: F401
    DOMAIN,
    certs,
    deployed_row,
    root,
    stack,
    store,
    web,
    wire,
)

# ruff: noqa: F811

DOCKER, OTHER = 2375, 4555
SHOP = "shop.example.com"


@pytest.fixture(autouse=True)
def listeners(monkeypatch: pytest.MonkeyPatch) -> dict[int, list[Listener] | None]:
    """What the kernel says answers on each port."""
    found: dict[int, list[Listener] | None] = {
        DOCKER: [Listener(process="dockerd", pid=1, unit="docker.service")]
    }
    monkeypatch.setattr(bluegreen, "listeners_on", lambda port, **_: found.get(port, []))
    monkeypatch.setattr(route_ports.time, "sleep", lambda _s: None)
    return found


def routes(tree: Path, *ports: int, options: str = "") -> None:
    lines = [f"  - path: /r{port}/\n    port: {port}\n" for port in ports[1:]]
    first = f"  - path: /\n    port: {ports[0]}\n"
    (tree / "noust.nginx.yaml").write_text(f"{options}routes:\n{''.join(lines)}{first}")


def site_ports(web: NginxManager, domain: str = DOMAIN) -> set[int]:
    return site_topology.local_ports(web.get_site_config(domain) or "", "nginx")


class TestAStack:
    @pytest.fixture
    def logged(self, stack: DockerComposeDeployer) -> list[str]:
        stack.ssl = False
        lines: list[str] = []
        stack.logger.warning = lines.append  # type: ignore[method-assign]
        return lines

    def test_its_first_deployment_routes_between_the_ports_it_publishes(
        self, stack, web, root, logged
    ):
        routes(root, 3001, 3000)

        stack.deploy()

        assert site_ports(web) == {3000, 3001}
        assert not any("was not used" in line for line in logged)

    @pytest.mark.parametrize("port", [DOCKER, OTHER, 22])
    def test_a_port_it_does_not_publish_leaves_the_plain_site(self, stack, web, root, logged, port):
        """22 is the server's, 2375 is Docker's and nobody has the other."""
        routes(root, 3001, port)

        stack.deploy()

        assert site_ports(web) == {3001}
        assert any(f"--proxy-port {port}" in line for line in logged), logged

    def test_a_route_without_a_port_is_asked_for_its_default(self, stack, web, root, logged):
        (root / "noust.nginx.yaml").write_text("routes:\n  - path: /x/\n  - path: /y/\n")
        compose = root / "docker-compose.prod.yml"
        compose.write_text(compose.read_text().replace("127.0.0.1:3000:", "127.0.0.1:3009:"))

        stack.deploy()

        assert site_ports(web) == {3001}

    def test_publishing_it_on_another_address_is_not_having_it(self, stack, web, root, logged):
        compose = root / "docker-compose.prod.yml"
        line = "      - '127.0.0.1:3000:3000'\n"
        assert line in compose.read_text()
        more = f"{line}      - '127.0.0.2:{DOCKER}:80'\n      - '127.0.0.2:{OTHER}:81'\n"
        compose.write_text(compose.read_text().replace(line, more))
        for port in (DOCKER, OTHER):
            routes(root, 3001, port)
            stack.services, stack.compose_path = [], None
            stack._discover_compose_file()
            stack._parse_compose_services()

            assert stack._site_template(with_ssl=False)[0] == "proxy", port

    def test_another_application_s_port_is_refused_though_it_is_stopped(
        self, stack, web, root, store, logged
    ):
        store.create_app(App(domain=SHOP, app_type="nodejs", port=OTHER, app_path="/srv/shop"))
        routes(root, 3001, OTHER)

        stack.deploy()

        assert site_ports(web) == {3001}

    def test_a_redeployment_while_it_is_stopped_keeps_its_routes(self, stack, web, root, logged):
        routes(root, 3001, 3000)
        stack.deploy()

        stack.refresh_site(with_ssl=False)

        assert site_ports(web) == {3000, 3001}

    def test_a_port_its_containers_have_is_its_own(
        self, stack, web, root, store, listeners, logged, monkeypatch
    ):
        deployed_row(store, root)
        row = store.get_app(DOMAIN)
        listeners[3000] = [Listener(process="docker-proxy", pid=9, unit="docker.service")]
        container = site_topology._Container(
            name="x", project="x", service="api", working_dir=row.app_path
        )
        monkeypatch.setattr(site_topology, "published_containers", lambda _r: [(3000, container)])
        routes(root, 3001, 3000)
        stack.refresh_site(with_ssl=False)
        assert site_ports(web) == {3000, 3001}

    def test_what_its_site_already_did_goes_on_and_is_said(
        self, stack, web, root, store, listeners, logged, monkeypatch
    ):
        """A site from before this was asked keeps serving; the operator reads how to give the port."""
        with monkeypatch.context() as before:
            before.setattr(route_ports.RoutePorts, "__call__", lambda _self, _route: None)
            routes(root, 3001, OTHER)
            stack.deploy()
        assert site_ports(web) == {3001, OTHER}

        stack.refresh_site(with_ssl=False)

        assert site_ports(web) == {3001, OTHER}
        assert any("kept" in line and f"/r{OTHER} --proxy-port {OTHER}" in line for line in logged)
        routes(root, 3001, OTHER, DOCKER)
        stack.refresh_site(with_ssl=False)
        assert site_ports(web) == {3001}


class TestAProcess:
    """The application's other ports open when it starts, after its site was written."""

    @pytest.fixture
    def app(
        self,
        tmp_path: Path,
        runner: FakeRunner,
        web: NginxManager,
        store: NoustStore,
        monkeypatch: pytest.MonkeyPatch,
    ) -> NodeJSDeployer:
        monkeypatch.setattr(state, "get_store", lambda: store)
        tree = tmp_path / "apps" / "shop-example-com"
        tree.mkdir(parents=True)
        (tree / "package.json").write_text('{"name": "shop"}')
        store.create_app(App(domain=SHOP, app_type="nodejs", port=3100, app_path=str(tree)))
        deployer = NodeJSDeployer(runner=runner)
        deployer.configure(
            SHOP, "/srv/source", port=3100, ssl=False, app_path=tree, layout="inplace"
        )
        monkeypatch.setattr(deployer, "_webserver_manager", lambda: web)
        monkeypatch.setattr(ServiceManager, "app_units", lambda _self, app: [app.domain])
        monkeypatch.setattr(deployer, "start", lambda: True)
        return deployer

    def deploy(self, app: NodeJSDeployer) -> None:
        """What a deployment does with the site, in its order."""
        app._detect_nginx_config()
        app.create_site(with_ssl=False)

    def test_its_own_port_is_routed_at_once(self, app, web):
        routes(app.app_path, 3100)

        self.deploy(app)

        assert site_ports(web, SHOP) == {3100}
        assert app.get_nginx_template() == "advanced"

    def test_a_second_port_is_routed_once_it_answers(self, app, web, listeners):
        routes(app.app_path, 3100, 3200)
        self.deploy(app)
        assert site_ports(web, SHOP) == {3100}

        listeners[3200] = [Listener(process="node", pid=5, unit=SHOP)]
        app._step_start()

        assert site_ports(web, SHOP) == {3100, 3200}

    @pytest.mark.parametrize("holder", [None, "redis-server"])
    def test_a_port_that_is_not_its_own_is_never_routed(self, app, web, listeners, holder):
        routes(app.app_path, 3100, 3200)
        if holder:
            listeners[3200] = [Listener(process=holder, pid=6, unit=f"{holder}.service")]
        self.deploy(app)

        app._step_start()

        assert site_ports(web, SHOP) == {3100}
        app.refresh_site(with_ssl=False)
        assert site_ports(web, SHOP) == {3100}

    def test_a_release_settles_them_too(self, app, monkeypatch):
        called: list[str] = []
        monkeypatch.setattr(app, "_activate_release", lambda: called.append("active"))
        monkeypatch.setattr(app, "_settle_routes", lambda: called.append("routes"))

        app._step_activate()

        assert called == ["active", "routes"]

    def test_the_ports_it_was_given_are_routed_while_it_is_stopped(self, app, web, store):
        row = store.get_app(SHOP)
        store.add_domain(SHOP, "admin.example.com", "alias")
        store.set_domain_port(SHOP, "admin.example.com", 3300)
        store.create_service(Service(name="shop-example-com-worker", app_id=row.id, port=3400))
        routes(app.app_path, 3100, 3300, 3400)

        self.deploy(app)

        assert site_ports(web, SHOP) == {3100, 3300, 3400}

    def test_a_file_that_only_tunes_the_site_asks_for_no_port(self, app, monkeypatch):
        (app.app_path / "noust.nginx.yaml").write_text("max_body_size: 5m\n")
        monkeypatch.setattr(route_ports.RoutePorts, "__call__", lambda *_: pytest.fail("asked"))

        app._detect_nginx_config()

        assert app._nginx_advanced_config is not None


def test_a_site_somebody_else_wrote_says_nothing_of_what_the_file_may(
    web: NginxManager, store: NoustStore, root: Path, stack: DockerComposeDeployer
) -> None:
    path = web.config_path(DOMAIN)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"server {{ location / {{ proxy_pass http://127.0.0.1:{OTHER}; }} }}\n")
    assert site_ports(web) == {OTHER}
    stack._discover_compose_file()

    assert stack._route_ports()._served() == set()


def test_the_site_with_routes_holds_directives_and_nothing_else(
    stack: DockerComposeDeployer, web: NginxManager, root: Path
) -> None:
    stack.ssl = False
    routes(root, 3001, 3000)
    stack.deploy()

    tree = parse(web.get_site_config(DOMAIN) or "", "nginx")

    names = [node.name.value for node in tree.children if isinstance(node, (Block, Directive))]
    assert names == ["log_format", "upstream", "upstream", "server"]


def test_every_reader_of_the_file_says_who_judges_its_ports() -> None:
    """The next deployer that reads a ``noust.nginx.yaml`` gives its ports to the same judge."""
    root = Path(noust.__file__).parent
    seen = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "NginxConfigBuilder" not in text and "_nginx_config_builder" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "validate" and "builder" in ast.unparse(node.func.value):
                    judge = {k.arg: ast.unparse(k.value) for k in node.keywords}.get("reaches")
                    seen.append((path.name, judge))
    assert sorted(seen) == [("commands.py", "ports"), ("docker_compose.py", "self._route_ports()")]
