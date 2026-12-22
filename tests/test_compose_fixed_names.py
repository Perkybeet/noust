# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A stack goes on with the volumes and networks of a fixed name it was accepted with, however it starts.

Its unit takes the containers away before it starts it again, so nothing but the store remembers what the
stack ran with. A stack from before the names were written down goes on with the ones its file has, once,
and from then on a new one is judged.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from noust.core import compose_acceptance, paths
from noust.core.compose_yaml import load_compose
from noust.core.exceptions import DeploymentError, StartHeldBackError
from noust.core.runner import FakeRunner
from noust.core.store import App, AppType, NoustStore
from noust.deployers import compose_gate, compose_upgrade
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import compose_model, compose_privileges
from tests.support.docker_grants_samples import container_id, ps_row

DOMAIN, PROJECT = "stack.example.com", "stack-example-com"
KINDS = pytest.mark.parametrize("kind", ["volume", "network"])


@pytest.fixture(autouse=True)
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    monkeypatch.setattr(paths, "COMPOSE_MODELS_DIR", tmp_path / "models")
    instance = NoustStore(tmp_path / "noust.db")
    root = tmp_path / PROJECT
    root.mkdir()
    instance.create_app(
        App(domain=DOMAIN, app_type=AppType.DOCKER_COMPOSE.value, app_path=str(root))
    )
    instance.set_app_compose_project(DOMAIN, PROJECT)
    yield instance
    NoustStore.reset_instance()


class Machine:
    """A server whose Docker has some volumes and networks, and the stack in its directory."""

    def __init__(self, root: Path, store: NoustStore, kind: str) -> None:
        self.root, self.store, self.kind = root, store, kind
        #: Name to the project that made it ("" for by hand).
        self.there = {"shared": "somebody-else"}
        self.running = False
        self.project: str = PROJECT
        self.docker_answers = True
        self.resolves = True
        self.asked: list[tuple[str, ...]] = []
        self.write("shared")

    def write(self, *names: str, extra: str = "") -> None:
        """Write a compose file whose volumes, or networks, have these fixed names."""
        top = "".join(f"  it{i}:\n    name: {name}\n" for i, name in enumerate(names))
        self.text = f"services:\n  web:\n    image: nginx\n{self.kind}s:\n{top}{extra}"
        (self.root / "compose.yml").write_text(self.text)

    def runner(self) -> FakeRunner:
        runner = FakeRunner()
        model = {**load_compose(self.text), "name": self.project}
        if self.resolves:
            runner.script(["docker", "compose"], stdout=json.dumps(model))
        else:
            runner.script(["docker", "compose"], exit_code=1, stderr="invalid interpolation format")
        for kind in ("volume", "network"):
            rows = [
                json.dumps({"id": name, "name": name, "project": project})
                for name, project in (self.there.items() if kind == self.kind else ())
            ]
            if self.docker_answers:
                runner.script(["docker", kind, "ls"], stdout="\n".join(rows))
            else:
                runner.script(["docker", kind, "ls"], exit_code=1, stderr="Cannot connect")
        row = json.loads(ps_row(container_id("web"), "web-1", project=PROJECT, service="web"))
        row["mounts" if self.kind == "volume" else "networks"] = "shared"
        runner.script(["docker", "ps"], stdout=json.dumps(row) if self.running else "")
        return runner

    def start(self) -> bool:
        """What the unit asks before it starts the stack, with its containers already taken away."""
        runner = self.runner()
        outcome = compose_gate.judge_from_unit(
            DOMAIN,
            directory=self.root,
            compose_file="compose.yml",
            profiles=(),
            project=self.project,
            runner=runner,
        )
        self.asked = [call for call in runner.calls if call[:2] == ("docker", self.kind)]
        return outcome.allowed

    def deployer(self) -> DockerComposeDeployer:
        deployer = DockerComposeDeployer(runner=self.runner())
        deployer.configure(DOMAIN, "src", app_path=self.root)
        deployer.store = self.store
        deployer.compose_path = self.root / "compose.yml"
        return deployer

    def update(self, *, serves: bool = True) -> None:
        """What an update asks of the guard once it has pulled, and its end."""
        deployer = self.deployer()
        document = deployer._load_compose_document()
        deployer._acceptance_source = "update"
        deployer._check_update_privileges(document)
        deployer._check_final_privileges()
        if serves:
            compose_privileges.settle(deployer)

    def names(self) -> set[str] | None:
        entry = compose_acceptance.get(DOMAIN)
        assert entry is not None
        return None if entry.names is None else {name for _kind, name in entry.names}


@pytest.fixture
def machine(tmp_path: Path, store: NoustStore) -> Any:
    return lambda kind: Machine(tmp_path / PROJECT, store, kind)


def as_before(domain: str = DOMAIN) -> None:
    """The entry a stack has from before the names were written down."""
    compose_acceptance.record(
        domain, {("service web", "external_volume", "x")}, source="update", replace=True
    )


@KINDS
class TestAStackFromBefore:
    @pytest.fixture(autouse=True)
    def entry(self, store: NoustStore) -> None:
        as_before()

    def test_starts_after_a_reboot_whether_or_not_the_upgrade_ran(self, machine, kind, capsys):
        server = machine(kind)

        assert server.start()
        assert "shared" in capsys.readouterr().out
        assert server.names() == {"shared"}

    def test_the_upgrade_writes_its_names_down(self, machine, kind, store):
        server = machine(kind)
        app = store.get_app(DOMAIN)

        compose_upgrade.bring_app(app, store=store, runner=server.runner())

        entry = compose_acceptance.get(DOMAIN)
        assert server.names() == {"shared"}
        assert (entry.source, entry.keys) == (
            "update",
            frozenset({("service web", "external_volume", "x")}),
        )
        assert compose_acceptance.note_of(DOMAIN) is None

    def test_one_compose_cannot_resolve_is_left_for_when_it_does(self, machine, kind, store):
        server = machine(kind)
        server.resolves = False
        compose_upgrade.bring_app(store.get_app(DOMAIN), store=store, runner=server.runner())
        assert not server.start()
        assert (server.names(), compose_acceptance.note_of(DOMAIN)) == (None, None)

        server.resolves = True

        assert server.start()
        assert server.names() == {"shared"}

    def test_updates_and_goes_on_starting(self, machine, kind):
        server = machine(kind)

        server.update()

        assert server.names() == {"shared"}
        assert server.start()

    def test_an_update_that_does_not_serve_leaves_the_way_back_open(self, machine, kind):
        """The file it goes back to has a name the update's does not."""
        server = machine(kind)
        server.write("another")
        server.update(serves=False)
        server.write("shared")

        assert server.start()

    def test_starts_when_docker_does_not_say_what_there_is(self, machine, kind):
        server = machine(kind)
        server.docker_answers = False
        assert server.start()
        assert server.names() is None

        server.docker_answers = True

        assert server.start()
        assert server.names() == {"shared"}

    def test_then_a_new_name_is_judged(self, machine, kind):
        server = machine(kind)
        assert server.start()
        server.there["by_hand"] = ""
        server.write("shared", "by_hand")

        assert not server.start()
        with pytest.raises(DeploymentError):
            server.update()
        assert server.names() == {"shared"}

    def test_a_name_that_belongs_to_another_application_is_still_refused(
        self, machine, kind, store
    ):
        store.create_app(App(domain="crm.example.net", app_type="docker-compose"))
        store.set_app_compose_project("crm.example.net", "crm-example-net")
        server = machine(kind)
        server.there["crm-example-net_data"] = "crm-example-net"
        server.write("shared", "crm-example-net_data")

        assert not server.start()


@KINDS
def test_a_stack_with_no_entry_updates_with_the_names_of_its_file(machine, kind):
    """One the upgrade has not taken over yet, stopped."""
    server = machine(kind)

    server.update()

    assert server.names() == {"shared"}
    assert server.start()


@KINDS
def test_an_application_that_was_not_a_stack_is_a_new_one(machine, kind, store):
    store._get_connection().execute("UPDATE apps SET app_type = 'nodejs'")
    server = machine(kind)

    with pytest.raises(DeploymentError):
        server.update()


@KINDS
class TestAStackWithItsNamesWrittenDown:
    @pytest.fixture
    def server(self, machine, kind) -> Machine:
        as_before()
        server: Machine = machine(kind)
        assert server.start()
        return server

    def test_docker_is_not_asked_about_them(self, server, kind):
        server.docker_answers = False

        assert server.start()
        assert server.asked == []

    def test_one_refused_start_does_not_forget_them(self, server, kind):
        good = server.text
        (server.root / "compose.yml").write_text("services: [broken")
        assert not server.start()
        assert not compose_model.model_path(PROJECT).exists()
        (server.root / "compose.yml").write_text(good)

        assert server.start()

    def test_a_new_name_docker_cannot_be_asked_about_does_not_stop_what_runs(
        self, server, kind, store
    ):
        """Restarting the unit would take the stack down before its start is refused."""
        server.write("shared", "another")
        server.docker_answers = False

        with pytest.raises(StartHeldBackError):
            compose_gate.check_before(PROJECT, store=store, runner=server.runner())

    def test_a_release_it_goes_back_to_has_its_own(self, server, kind):
        server.write("another")
        server.update()
        server.write("shared")

        server.update()

        assert server.start()

    def test_nothing_is_written_when_nothing_is_new(self, server, kind):
        before = compose_acceptance.get(DOMAIN)

        assert server.start()
        assert compose_acceptance.get(DOMAIN) == before

    def test_an_environment_that_is_only_judged_writes_nothing(self, server, kind):
        server.write("shared", "another")

        assert compose_gate.judge(server.deployer()).allowed
        assert server.names() == {"shared"}


def test_a_volume_nothing_has_is_not_written_down_before_it_is_made(machine, store):
    """Somebody else may make it first, and it is then not what the stack was accepted with."""
    as_before()
    server = machine("volume")
    server.write("later")
    assert server.start()
    assert server.names() == set()

    server.there["later"] = "somebody-else"
    assert not server.start()
    server.there["later"] = PROJECT
    assert server.start()
    assert server.names() == {"later"}


def test_a_network_the_stack_makes_is_its_own_after_another_made_it(machine, store):
    """A restart removes a network, and of two stacks that share one the first to start makes it."""
    as_before()
    server = machine("network")
    server.there = {}
    assert server.start()

    server.there = {"shared": "the-other-stack"}

    assert server.start()


@KINDS
def test_a_stack_that_names_its_own_project_makes_things_in_it(machine, kind, store):
    """One from before every stack had its application's: what it makes is that project's."""
    store.set_app_compose_project(DOMAIN, None)
    compose_acceptance.record(
        DOMAIN, {("compose file", "project", "shop")}, source="update", names={(kind, "shared")}
    )
    server = machine(kind)
    server.project = "shop"
    server.write("shared", "shop_data", "own", extra="name: shop\n")
    assert server.start()

    server.there |= {"shop_data": "shop", "own": "shop"}

    server.update()
    assert server.start()
    server.there["by_hand"] = ""
    server.write("by_hand", extra="name: shop\n")
    assert not server.start()


@KINDS
def test_a_first_deployment_is_held_to_what_was_there(machine, kind, store):
    store.delete_app(DOMAIN)
    server = machine(kind)
    with pytest.raises(DeploymentError):
        server.update()

    server.write("its-own")
    server.update()
    server.there["by_hand"] = ""
    server.write("its-own", "by_hand")

    assert not server.start()


def test_the_record_keeps_the_names_apart_from_what_gives_the_server(store):
    as_before()
    compose_acceptance.record(DOMAIN, (), source="update", names={("volume", "a")})
    entry = compose_acceptance.record(
        DOMAIN, (), source="update", replace=True, names={("network", "b")}
    )

    assert entry == compose_acceptance.get(DOMAIN)
    assert entry.keys == frozenset()
    assert entry.names == {("volume", "a"), ("network", "b")}
