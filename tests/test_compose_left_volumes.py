# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What Docker already has under a stack's names: the stack's own, its team's, or nobody it may ask.

Compose uses a volume that exists, whoever made it. A deleted application keeps its volumes, under a
project name the next application of the domain gets too.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from noust.core.compose_yaml import load_compose
from noust.core.docker.reading import COMPOSE_PROJECT
from noust.core.exceptions import DeploymentError
from noust.core.runner import FakeRunner
from noust.core.store import App, AppType, NoustStore
from noust.core.teams import Scope, TeamStore, bind, ownership_target
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers import compose_left, compose_model, compose_privileges, compose_stop
from tests.support.docker_grants_samples import container_id, ps_row

DOMAIN, PROJECT = "stack.example.com", "stack-example-com"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    yield instance
    NoustStore.reset_instance()


@pytest.fixture
def teams(store: NoustStore) -> dict[str, Any]:
    made = TeamStore(store)
    for slug in ("acme", "globex"):
        made.create_team(slug.title(), slug=slug)
    return {slug: made.resolve_target(Scope.everything(), team=slug) for slug in ("acme", "globex")}


@contextmanager
def person_of(target: Any) -> Iterator[None]:
    """Somebody of a team, who runs nothing on the server, deploys in it."""
    with (
        bind(Scope(team_roles={target.team_id: "admin"}, account_id=7)),
        ownership_target(target.project_id, target.environment_id),
    ):
        yield


def stack(
    tmp_path: Path,
    store: NoustStore,
    document: str = "services:\n  web:\n    image: nginx\n",
    *,
    volumes: dict[str, str] | None = None,
    networks: dict[str, str] | None = None,
    boxes: list[str] | None = None,
) -> DockerComposeDeployer:
    """
    A stack on a server whose Docker has some things.

    Args:
        tmp_path: Where its directory is.
        store: The store.
        document: Its compose file.
        volumes: The volumes there are, each with the project that made it ("" for by hand).
        networks: The same for the networks.
        boxes: The rows of the containers there are.
    """
    root = tmp_path / PROJECT
    root.mkdir(exist_ok=True)
    (root / "compose.yml").write_text(document)
    runner = FakeRunner()
    runner.script(["docker", "compose"], stdout=json.dumps(load_compose(document)))
    for kind, there in (("volume", volumes), ("network", networks)):
        rows = [json.dumps({"id": n, "name": n, "project": p}) for n, p in (there or {}).items()]
        runner.script(["docker", kind, "ls"], stdout="\n".join(rows))
    runner.script(["docker", "ps"], stdout="\n".join(boxes or []))
    deployer = DockerComposeDeployer(runner=runner)
    deployer.configure(DOMAIN, "src", app_path=root)
    deployer.store = store
    deployer.compose_path = root / "compose.yml"
    return deployer


def kept_app(store: NoustStore, target: Any) -> App:
    """The application on the domain, in a team."""
    store.create_app(
        App(
            domain=DOMAIN,
            app_type=AppType.DOCKER_COMPOSE.value,
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )
    store.set_app_compose_project(DOMAIN, PROJECT)
    app = store.get_app(DOMAIN)
    assert app is not None
    return app


LEFT = {f"{PROJECT}_data": PROJECT}


class TestTheVolumesOfTheApplicationBefore:
    @pytest.fixture(autouse=True)
    def deleted(self, tmp_path: Path, store: NoustStore, teams: dict[str, Any]) -> None:
        kept_app(store, teams["globex"])
        compose_stop.take_down(stack(tmp_path, store, volumes=LEFT))
        store.delete_app(DOMAIN)

    def test_another_team_does_not_start_over_them(self, tmp_path, store, teams):
        deployer = stack(tmp_path, store, volumes=LEFT)

        with person_of(teams["acme"]), pytest.raises(DeploymentError) as refused:
            compose_privileges.own_project(deployer, None)

        assert refused.value.coded.code == "compose_guard.volumes_left"
        assert COMPOSE_PROJECT in str(refused.value.details)
        assert "globex" not in f"{refused.value} {refused.value.details}".lower()

    def test_a_label_taken_off_does_not_hide_them(self, tmp_path, store, teams):
        deployer = stack(tmp_path, store, volumes={f"{PROJECT}_data": ""})

        with person_of(teams["acme"]), pytest.raises(DeploymentError):
            compose_privileges.own_project(deployer, None)

    def test_its_own_team_finds_its_data_again(self, tmp_path, store, teams):
        deployer = stack(tmp_path, store, volumes=LEFT)

        with person_of(teams["globex"]):
            compose_privileges.own_project(deployer, None)

        assert deployer._compose("up")[3] == PROJECT

    def test_so_does_the_command_line(self, tmp_path, store):
        compose_privileges.own_project(stack(tmp_path, store, volumes=LEFT), None)

    def test_so_does_who_runs_the_server_from_the_console(self, tmp_path, store, teams):
        """They say which team the application goes to, and it may have what another left."""
        target = teams["acme"]

        with (
            bind(Scope.everything()),
            ownership_target(target.project_id, target.environment_id),
        ):
            compose_privileges.own_project(stack(tmp_path, store, volumes=LEFT), None)

    def test_a_deployment_a_repository_asked_for_does_not(self, tmp_path, store, teams):
        target = teams["acme"]

        with (
            ownership_target(target.project_id, target.environment_id, unattended=True),
            pytest.raises(DeploymentError),
        ):
            compose_privileges.own_project(stack(tmp_path, store, volumes=LEFT), None)

    def test_with_the_volumes_gone_the_name_is_anybody_s(self, tmp_path, store, teams):
        with person_of(teams["acme"]):
            compose_privileges.own_project(stack(tmp_path, store), None)
            # A first deployment that failed after making its volumes is tried again.
            compose_privileges.own_project(stack(tmp_path, store, volumes=LEFT), None)

    def test_what_nobody_wrote_down_is_only_the_server_s_to_give(self, tmp_path, store, teams):
        compose_left.team_path(PROJECT).unlink()
        deployer = stack(tmp_path, store, volumes=LEFT)

        with person_of(teams["globex"]), pytest.raises(DeploymentError):
            compose_privileges.own_project(deployer, None)
        compose_privileges.own_project(deployer, None)


def test_an_application_that_exists_is_never_asked(tmp_path, store, teams):
    """What runs keeps running and updating, with volumes nobody wrote the team of."""
    app = kept_app(store, teams["globex"])
    deployer = stack(tmp_path, store, volumes=LEFT)

    with person_of(teams["acme"]):
        compose_privileges.own_project(deployer, app)

    assert deployer.runner.calls == []


@pytest.mark.parametrize("problem", [OSError("No space left on device"), ValueError("a name")])
def test_a_deletion_goes_on_when_whose_they_are_cannot_be_written(
    tmp_path, store, teams, monkeypatch, problem
):
    kept_app(store, teams["globex"])
    deployer = stack(tmp_path, store, volumes=LEFT)
    model = compose_model.model_path(PROJECT)
    model.parent.mkdir(parents=True, exist_ok=True)
    model.write_text("{}")

    def fails(*_a: Any) -> None:
        raise problem

    monkeypatch.setattr(compose_left, "remember_team", fails)

    assert compose_stop.take_down(deployer, "down").success
    assert not model.exists()


def named(kind: str, name: str, extra: str = "") -> str:
    """A compose file whose one volume or network has a fixed name."""
    use = "volumes: ['it:/data']" if kind == "volume" else "networks: [it]"
    return f"services:\n  web:\n    image: nginx\n    {use}\n{kind}s:\n  it:\n    name: {name}\n{extra}"


def judged(deployer: DockerComposeDeployer) -> list[str]:
    """The codes of what the guard refuses of the stack's file."""
    document = load_compose(deployer.compose_path.read_text())
    try:
        deployer._check_host_privileges(document, final=True)
    except DeploymentError as refused:
        return [f"{refused} {refused.details}"]
    return []


@pytest.mark.parametrize("kind", ["volume", "network"])
class TestAFixedName:
    def test_one_that_is_there_and_is_not_the_stack_s_is_refused(self, tmp_path, store, kind):
        there: Any = {f"{kind}s": {"by_hand": ""}}

        refused = judged(stack(tmp_path, store, named(kind, "by_hand"), **there))

        assert refused and "by_hand" in refused[0]

    def test_one_that_is_not_there_is_the_stack_s_to_make(self, tmp_path, store, kind):
        assert judged(stack(tmp_path, store, named(kind, "shop-data"))) == []

    def test_one_the_stack_made_is_its_own(self, tmp_path, store, kind):
        there: Any = {f"{kind}s": {"shop-data": PROJECT}}

        assert judged(stack(tmp_path, store, named(kind, "shop-data"), **there)) == []

    def test_one_its_container_has_goes_on(self, tmp_path, store, teams, kind):
        kept_app(store, teams["globex"])
        row = json.loads(ps_row(container_id("web"), "web-1", project=PROJECT, service="web"))
        row["mounts" if kind == "volume" else "networks"] = "by_hand"
        there: Any = {f"{kind}s": {"by_hand": ""}, "boxes": [json.dumps(row)]}

        assert judged(stack(tmp_path, store, named(kind, "by_hand"), **there)) == []


def test_a_file_without_fixed_names_asks_docker_nothing(tmp_path, store):
    deployer = stack(tmp_path, store)

    assert judged(deployer) == []
    assert not [call for call in deployer.runner.calls if call[:2] == ("docker", "volume")]


def test_the_owner_of_a_name_is_told_only_to_who_sees_it(tmp_path, store, teams):
    kept_app(store, teams["globex"])
    deployer = stack(tmp_path, store, named("volume", f"{PROJECT}_data"))
    deployer.configure("other.example.net", "src", app_path=tmp_path / PROJECT)
    deployer._stored_project = "other-example-net"

    with person_of(teams["acme"]):
        hidden = judged(deployer)
    seen = judged(deployer)

    assert hidden and DOMAIN not in hidden[0]
    assert seen and DOMAIN in seen[0]
