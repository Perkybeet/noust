# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A domain that begins with the prefix units had before 0.14.1 has nothing of another application.

The prefix is taken off wherever a unit is asked for, so ``<prefix>crm-acme.example`` had the unit of
``crm.acme.example``: its deployment stopped it, wrote it or removed it, and its page read its journal.
Such a new application or site is refused, one there was already never reaches the other's unit, and an
application from before 0.14.1 goes on having the unit with the prefix.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import noust
from noust.core.app_process_store import ProcessRecord, put_process
from noust.core.exceptions import DomainConflictError, ServiceError, ValidationError
from noust.core.legacy_names import UNIT_PREFIX
from noust.core.runner import FakeRunner
from noust.core.store import App, Service
from noust.deployers.docker_compose import DockerComposeDeployer
from noust.deployers.nodejs import NodeJSDeployer
from noust.deployers.static import StaticDeployer
from noust.managers.app_names import require_new_app, require_new_site, require_new_unit
from noust.managers.log_search import LogSearch
from noust.managers.log_shipping import AppIndex
from noust.managers.service_manager import ServiceManager
from noust.web.api import app_export, app_promote, apps, arrivals
from noust.web.api import services as services_api
from noust.web.jobs import JobType
from tests.support.teams_support import World
from tests.support.two_teams_units import (  # noqa: F401 - fixtures
    Systemd,
    add,
    systemd,
    units,
    world,
)

# ruff: noqa: F811

THEIRS, MINE = "crm.acme.example", f"{UNIT_PREFIX}crm-acme.example"
UNIT = "crm-acme-example"


@pytest.fixture
def theirs(world: World) -> App:
    app = add(world, THEIRS, "acme")
    ServiceManager().create_service(
        name=UNIT, command="/usr/bin/node theirs.js", working_directory="/srv"
    )
    own(world, app, UNIT)
    return app


def own(world: World, app: App, unit: str) -> None:
    with world.store._transaction() as cursor:
        cursor.execute("UPDATE services SET app_id = ? WHERE name = ?", (app.id, unit))


def touched(systemd: Systemd, unit: str = UNIT) -> list[tuple[str, ...]]:
    asked = (f"{unit}.service", unit)
    return [call for call in systemd.calls if any(part in asked for part in call)]


# What is new --------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["bob", "admin"])
def test_a_new_application_is_refused_over_the_api(
    world: World, theirs: App, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    jobs: list[Any] = []
    queue = SimpleNamespace(
        create_job=lambda **asked: jobs.append(asked), get_active_jobs=lambda: []
    )
    for module in (apps, app_export, app_promote, arrivals):
        monkeypatch.setattr(module, "get_job_manager", lambda: queue)

    answer = world.client.post(
        "/api/apps",
        headers=world.as_(who),
        json={"domain": MINE, "source": "https://git.example.com/a/b.git", "app_type": "static"},
    )

    assert answer.status_code == 409
    assert answer.json()["coded"]["code"] == "names.same_on_server"
    assert THEIRS not in answer.text
    assert jobs == []


def test_nor_is_the_other_way_round(world: World) -> None:
    add(world, MINE, "globex")

    with pytest.raises(DomainConflictError):
        require_new_app(THEIRS)


def test_a_new_site_and_a_new_process_are_refused_too(world: World, theirs: App) -> None:
    put_process(THEIRS, ProcessRecord(name="worker", command="/x"), updated_by=None)

    with pytest.raises(DomainConflictError):
        require_new_site(MINE, store=world.store)
    with pytest.raises(DomainConflictError):
        require_new_unit(MINE, f"{UNIT_PREFIX}{UNIT}-worker", store=world.store)


def test_the_name_without_the_prefix_is_not_one_of_the_systems(world: World) -> None:
    with pytest.raises(ValidationError):
        require_new_app(f"{UNIT_PREFIX}systemd.resolved")


def test_a_domain_that_begins_so_and_is_nobody_elses_is_deployed(world: World, units: Path) -> None:
    assert require_new_app(f"{UNIT_PREFIX}tools.example") == f"{UNIT_PREFIX}tools-example"
    app = add(world, f"{UNIT_PREFIX}tools.example", "globex")
    services = ServiceManager()

    services.create_service(
        name=f"{UNIT_PREFIX}tools-example",
        application=app.domain,
        command="/usr/bin/node mine.js",
        working_directory="/srv",
    )

    assert services.get_status(f"{UNIT_PREFIX}tools-example")["exists"]
    services.delete_service(f"{UNIT_PREFIX}tools-example", application=app.domain)
    assert list(units.iterdir()) == []


def test_two_that_differ_in_the_prefix_do_not_wait_in_the_queue_together(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = SimpleNamespace(type=JobType.DEPLOY, metadata={"domain": THEIRS})
    monkeypatch.setattr(
        arrivals, "get_job_manager", lambda: SimpleNamespace(get_active_jobs=lambda: [waiting])
    )

    for domain in (MINE, "crm-acme.example"):
        with pytest.raises(DomainConflictError) as refused:
            arrivals.require_not_arriving(domain)
        assert refused.value.coded is not None
        assert refused.value.coded.code == "names.being_deployed"
    arrivals.require_not_arriving("other.example")


# What a deployment does ---------------------------------------------------------------------------


@pytest.mark.parametrize("registered", [True, False])
@pytest.mark.parametrize("kind", [NodeJSDeployer, StaticDeployer])
def test_a_deployment_does_not_touch_the_unit_of_the_other(
    world: World,
    theirs: App,
    units: Path,
    systemd: Systemd,
    tmp_path: Path,
    kind: Any,
    registered: bool,
) -> None:
    if registered:
        add(world, MINE, "globex")
    unit = units / f"{UNIT}.service"
    before = unit.read_text()
    deployer = kind()
    deployer.configure(MINE, "https://example.com/shop.git", app_path=tmp_path / "x")
    systemd.calls.clear()

    deployer.retire_leftover_unit()
    try:
        deployer.service_manager.create_service(
            name=deployer.app_name,
            application=MINE,
            command="/usr/bin/node mine.js",
            working_directory="/srv",
        )
    except DomainConflictError:
        assert not registered
    try:
        deployer.remove_service()
    except DomainConflictError:
        assert not registered

    assert unit.read_text() == before
    assert not any(call[1] in ("stop", "disable") for call in touched(systemd))


def test_undoing_a_stack_does_not_remove_the_unit_of_the_other(
    world: World, theirs: App, units: Path, systemd: Systemd, tmp_path: Path
) -> None:
    deployer = DockerComposeDeployer()
    deployer.domain, deployer.app_name = MINE, f"{UNIT_PREFIX}{UNIT}"
    deployer.app_path = tmp_path / "nothing"
    systemd.calls.clear()

    deployer._rollback()

    assert (units / f"{UNIT}.service").exists()
    assert not any(call[1] in ("stop", "disable") for call in touched(systemd))


def test_a_service_asked_for_with_the_prefix_is_not_the_one_an_application_would_have(
    world: World, units: Path
) -> None:
    add(world, THEIRS, "acme")

    with pytest.raises(DomainConflictError):
        ServiceManager().create_service(
            name=f"{UNIT_PREFIX}{UNIT}", command="/usr/bin/node mine.js", working_directory="/srv"
        )

    assert list(units.iterdir()) == []


def test_of_two_called_the_same_from_before_the_unit_is_the_one_that_made_its(
    world: World, theirs: App, units: Path, systemd: Systemd, tmp_path: Path
) -> None:
    twin = "crm-acme.example"
    world.store.create_app(
        App(domain=twin, app_type="static", app_path=str(tmp_path / "apps" / UNIT))
    )
    deployer = StaticDeployer()
    deployer.configure(twin, "https://example.com/shop.git", app_path=tmp_path / "x")
    systemd.calls.clear()

    deployer.retire_leftover_unit()
    with pytest.raises(DomainConflictError):
        deployer.remove_service()

    assert (units / f"{UNIT}.service").exists()
    assert not any(call[1] in ("stop", "disable") for call in touched(systemd))


def test_every_deployer_says_which_application_a_unit_is_written_or_removed_for() -> None:
    silent = []
    for path in sorted(Path(noust.__file__).parent.joinpath("deployers").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("create_service", "delete_service", "remove_template")
                and not ast.unparse(node.func.value).endswith(("store", "super()"))
                and "application" not in {keyword.arg for keyword in node.keywords}
            ):
                silent.append(f"{path.name}:{node.lineno}")

    assert silent == []


# One that was there already -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("get", ""), ("get", "/logs"), ("post", "/stop"), ("post", "/start"), ("post", "/restart")],
)
def test_what_the_console_asks_of_one_does_not_reach_the_other(
    world: World, theirs: App, systemd: Systemd, method: str, path: str
) -> None:
    add(world, MINE, "globex")
    systemd.calls.clear()

    answer = getattr(world.client, method)(f"/api/apps/{MINE}{path}", headers=world.as_("bob"))

    assert touched(systemd) == []
    assert "theirs" not in answer.text


def test_both_have_a_unit_each_and_each_name_is_its_own(
    world: World, theirs: App, units: Path
) -> None:
    mine = add(world, MINE, "globex")
    services = ServiceManager()

    services.create_service(
        name=f"{UNIT_PREFIX}{UNIT}",
        application=MINE,
        command="/usr/bin/node mine.js",
        working_directory="/srv",
    )

    assert "theirs.js" in services.get_service_config(UNIT)
    assert "mine.js" in services.get_service_config(f"{UNIT_PREFIX}{UNIT}")
    assert services.app_units(theirs) == [UNIT]
    assert services.app_units(mine) == [f"{UNIT_PREFIX}{UNIT}"]
    # A deployment of the first does not take the second's for its own of before 0.14.1.
    (units / f"{UNIT}.service").unlink()
    assert services.rename_legacy_unit(UNIT) is None
    assert services.get_service_config(UNIT) is None


def test_a_search_of_the_logs_keeps_each_journal_with_its_own(world: World, theirs: App) -> None:
    mine = add(world, MINE, "globex")
    journal = FakeRunner()
    lines = [
        json.dumps({"MESSAGE": f"by {unit}", "_SYSTEMD_UNIT": f"{unit}.service"})
        for unit in (UNIT, f"{UNIT_PREFIX}{UNIT}")
    ]
    journal.script(["journalctl"], stdout="\n".join(lines))

    for app, unit in ((theirs, UNIT), (mine, f"{UNIT_PREFIX}{UNIT}")):
        found = LogSearch(journal).search("", [app]).lines
        assert [line.message for line in found] == [f"by {unit}"]
    index = AppIndex([mine, theirs], {})
    assert index.lookup(UNIT) == (THEIRS, "web")
    assert index.lookup(f"{UNIT_PREFIX}{UNIT}") == (MINE, "web")


def test_the_services_page_stops_the_one_it_names(
    world: World,
    theirs: App,
    units: Path,
    systemd: Systemd,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(services_api, "SYSTEMD_UNIT_DIR", units)
    add(world, MINE, "globex")
    systemd.calls.clear()

    answer = world.client.post(
        f"/api/services/{UNIT_PREFIX}{UNIT}/stop", headers=world.as_("admin")
    )

    assert answer.status_code == 404
    assert touched(systemd) == []


# One from before 0.14.1 ---------------------------------------------------------------------------


def test_an_application_from_before_keeps_the_unit_with_the_prefix_until_it_is_renamed(
    world: World, units: Path
) -> None:
    root = Path(add(world, "old.example.com", "acme").app_path)
    app = world.store.get_app("old.example.com")
    assert app is not None
    app.app_path = str(root.with_name(f"{UNIT_PREFIX}old-example-com"))
    world.store.update_app(app)
    (units / f"{UNIT_PREFIX}old-example-com.service").write_text(
        "# Generated by Noust\n[Service]\nExecStart=/usr/bin/old\n"
    )
    services = ServiceManager()

    assert "/usr/bin/old" in services.get_service_config("old-example-com")
    assert services.app_units(app) == [f"{UNIT_PREFIX}old-example-com"]
    with pytest.raises(DomainConflictError):
        require_new_app(f"{UNIT_PREFIX}old.example.com")

    renamed = services.rename_legacy_unit("old-example-com")

    assert renamed is not None
    assert renamed.new == "old-example-com"
    services.delete_service("old-example-com", application="old.example.com")
    assert list(units.iterdir()) == []


# A first deployment that was interrupted ----------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "folder", "again"),
    [
        ("Docker Compose app: shop.example.net", "apps/shop-example-net", True),
        ("Noust: shop.example.net (nodejs)", "apps/shop-example-net/current", True),
        ("Docker Compose app: shop-example.net", "apps/shop-example-net", False),
        ("The queue somebody runs", "srv", False),
        (None, "apps/shop-example-net/current", True),
        (None, "srv", False),
    ],
)
def test_one_that_was_interrupted_is_deployed_again_and_a_service_of_somebodys_is_not_taken(
    world: World, units: Path, tmp_path: Path, description: str | None, folder: str, again: bool
) -> None:
    unit = units / "shop-example-net.service"
    if description is not None:
        unit.write_text(f"[Unit]\nDescription={description}\n")
    world.store.create_service(
        Service(
            name="shop-example-net",
            unit_file=str(unit),
            working_directory=str(tmp_path / folder),
            command="x",
        )
    )

    if again:
        assert require_new_app("shop.example.net") == "shop-example-net"
    else:
        with pytest.raises(DomainConflictError):
            require_new_app("shop.example.net")


def test_undoing_the_second_try_takes_what_the_first_one_left(
    world: World, units: Path, tmp_path: Path
) -> None:
    deployer = DockerComposeDeployer()
    deployer.domain, deployer.app_name = "shop.example.net", "shop-example-net"
    deployer.app_path = tmp_path / "apps" / "shop-example-net"
    deployer._create_systemd_service()
    assert world.store.get_service("shop-example-net") is not None

    require_new_app("shop.example.net")
    with pytest.raises(ServiceError):
        deployer._create_systemd_service()
    deployer._rollback()

    assert list(units.iterdir()) == []
    assert world.store.get_service("shop-example-net") is None
    deployer._create_systemd_service()
