# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The name a new application takes is an application's: never that of a unit of Noust's or the system's.

An application's domain names its unit. It is asked where every application arrives (the directory it
is deployed into, the row it gets), and of the units a process or a workspace adds to it. Whether the
other unit is installed does not matter, and an application that exists keeps the name it has.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

import noust
from noust.core import paths
from noust.core.app_process_store import ProcessRecord
from noust.core.exceptions import ValidationError
from noust.core.runner import FakeRunner
from noust.core.store import App, NoustStore, Service
from noust.deployers.auto import AutoDeployer
from noust.deployers.container import ContainerDeployer
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.helpers.registration import StoreRegistrar
from noust.deployers.helpers.target import claim_deploy_target
from noust.deployers.monorepo import MonorepoDeployer
from noust.deployers.nodejs import NodeJSDeployer
from noust.managers.app_processes import ProcessManager
from noust.managers.source_manager import SourceManager
from noust.validators.names import validate_new_app, validate_new_unit
from noust.validators.system_units import SYSTEM_UNITS
from tests.support.teams_support import build_world

RESERVED = [
    "noust.web",
    "noust-web",
    "NOUST.Monitor",
    "noust.previews",
    "noust.cron.nightly",
    "noust.backup.shop",
    "noust.security.checks",
    "noust.network.maintenance",
    "noust.self.update.x",
    "nginx",
    "ssh",
    "systemd.resolved",
    "postgresql",
]
FREE = [
    "noust.dev",
    "noust.example.com",
    "noust.link",
    "web.example.com",
    "nginx.example.com",
    "systemd.example.com",
    "cron-jobs.example.com",
    "shop",
]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[NoustStore]:
    monkeypatch.setenv("NOUST_DB_PATH", str(tmp_path / "noust.db"))
    NoustStore.reset_instance()
    yield NoustStore(tmp_path / "noust.db")
    NoustStore.reset_instance()


@pytest.mark.parametrize("domain", RESERVED)
def test_a_name_of_noust_s_or_the_system_s_is_refused_with_what_to_do(domain: str) -> None:
    with pytest.raises(ValidationError) as caught:
        validate_new_app(domain)

    assert caught.value.coded is not None
    assert caught.value.coded.code == "names.unit_reserved"
    assert caught.value.details


@pytest.mark.parametrize("domain", FREE)
def test_any_other_name_is_free(domain: str) -> None:
    assert validate_new_app(domain)


def test_every_unit_noust_names_is_reserved() -> None:
    named = {
        value
        for constant, value in vars(paths).items()
        if constant.endswith("_UNIT") and isinstance(value, str)
    }
    prefixes = {
        value
        for constant, value in vars(paths).items()
        if constant.endswith("_UNIT_PREFIX") and isinstance(value, str)
    } - {paths.LEGACY_UNIT_PREFIX}
    for name in named | {f"{prefix}x" for prefix in prefixes}:
        with pytest.raises(ValidationError):
            validate_new_unit(name)


def test_every_unit_noust_runs_for_a_moment_is_reserved() -> None:
    from noust.core import runner
    from noust.managers import self_update
    from noust.managers.server import updates_unit

    for prefix in (
        runner.SANDBOX_UNIT_PREFIX,
        self_update.UNIT_PREFIX,
        self_update.RESTART_UNIT_PREFIX,
        updates_unit.UNIT_PREFIX,
    ):
        with pytest.raises(ValidationError):
            validate_new_unit(f"{prefix}x")


def test_the_engines_and_web_servers_noust_drives_are_reserved() -> None:
    from noust.managers.database.base import BaseDatabaseManager

    def all_of(cls: type) -> set[type]:
        return {cls, *(below for each in cls.__subclasses__() for below in all_of(each))}

    import noust.managers.database.registry  # noqa: F401  (it imports every engine)

    units = {cls.SERVICE_NAME for cls in all_of(BaseDatabaseManager) if cls.SERVICE_NAME}
    assert units
    assert {unit for unit in units if "@" not in unit} <= SYSTEM_UNITS


@pytest.mark.parametrize(
    "deployer_class",
    [NodeJSDeployer, AutoDeployer, DockerComposeDeployer, ContainerDeployer, MonorepoDeployer],
)
def test_no_deployer_fetches_anything_for_a_reserved_name(
    store: NoustStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    deployer_class: type,
) -> None:
    for module in ("auto", "base.state", "docker_compose", "monorepo"):
        monkeypatch.setattr(f"noust.deployers.{module}.get_store", lambda: store, raising=False)
    fetched: list[object] = []
    monkeypatch.setattr(SourceManager, "fetch", lambda *a, **k: fetched.append(a))
    monkeypatch.setattr(SourceManager, "sync_cache", lambda *a, **k: fetched.append(a))
    deployer = deployer_class()
    deployer.configure("noust.web", "https://example.com/shop.git", app_path=tmp_path / "app")

    with pytest.raises(ValidationError, match=r"noust-web\.service"):
        deployer.deploy()

    assert store.get_app("noust.web") is None
    assert not (tmp_path / "app").exists()
    assert fetched == []


def test_adopting_a_stack_or_a_site_asks_it_too(store: NoustStore, tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match=r"nginx\.service"):
        claim_deploy_target(tmp_path, domain="nginx", existing=None, replace=False, adopt=True)
    with pytest.raises(ValidationError, match=r"nginx\.service"):
        register(store, tmp_path, "nginx")


def register(store: NoustStore, tmp_path: Path, domain: str) -> App:
    return StoreRegistrar(store).register_app(
        domain=domain,
        app_type="nodejs",
        source="/srv/x",
        branch=None,
        port=3000,
        app_path=tmp_path,
        webserver="nginx",
        ssl_enabled=False,
        status="running",
        is_static=False,
        env_vars={},
    )


def test_an_application_that_has_such_a_name_is_deployed_as_before(
    store: NoustStore, tmp_path: Path
) -> None:
    existing = store.create_app(App(domain="noust.web", app_type="nodejs", layout="releases"))

    target = claim_deploy_target(
        tmp_path / "noust-web", domain="noust.web", existing=existing, replace=False
    )

    assert target.path == tmp_path / "noust-web"
    assert register(store, tmp_path, "noust.web").id == existing.id


def test_the_api_refuses_it_before_anything_is_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner
) -> None:
    world = build_world(tmp_path, monkeypatch)
    before = len(world.store.list_jobs())

    answer = world.client.post(
        "/api/apps",
        headers=world.as_("alice"),
        json={"domain": "noust.web", "source": "https://example.com/shop.git", "type": "nodejs"},
    )

    assert answer.status_code == 400, answer.text
    assert answer.json()["coded"]["code"] == "names.unit_reserved"
    assert len(world.store.list_jobs()) == before


def test_a_process_is_not_named_into_a_unit_of_noust_s(store: NoustStore, tmp_path: Path) -> None:
    store.create_app(App(domain="noust", app_type="nodejs", app_path=str(tmp_path)))
    manager = ProcessManager(store=store, runner=FakeRunner())

    with pytest.raises(ValidationError, match=r"noust-monitor\.service"):
        manager.set_process("noust", ProcessRecord(name="monitor", command="node worker.js"))


def test_a_workspace_is_not_named_into_one_and_one_that_has_it_stays(
    store: NoustStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("noust.deployers.monorepo.get_store", lambda: store)
    (tmp_path / "apps" / "web").mkdir(parents=True)
    (tmp_path / "apps" / "web" / "package.json").write_text('{"name": "web"}')
    deployer = MonorepoDeployer(runner=FakeRunner())
    deployer.configure("noust", "https://example.com/mono.git", app_path=tmp_path)

    with pytest.raises(ValidationError, match=r"noust-web\.service"):
        deployer._discover_workspaces()

    store.create_service(Service(name="noust-web", port=3000))
    deployer._discover_workspaces()
    assert [workspace.name for workspace in deployer.workspaces] == ["web"]


#: Who makes an application's row, and why its name is asked or is not.
ROW_MAKERS = {
    "deployers/helpers/registration.py": "asks it",
    "cli/commands/store.py": "records again the applications the server already runs",
}


def test_an_application_s_row_is_made_where_its_name_is_asked() -> None:
    root = Path(noust.__file__).parent
    makers = set()
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "create_app"
                and "store" in ast.unparse(node.func.value)
            ):
                makers.add(str(path.relative_to(root)))
    assert makers == set(ROW_MAKERS)
