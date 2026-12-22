# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A unit an application asks for beside its own is never another application's.

A process, the copies of the web process and a workspace are named after the application and a word, so
the process ``com-worker`` of ``shop.example`` would be the process ``worker`` of ``shop.example.com``,
and its process ``com`` the template of the other's zero-downtime mode. A new one is refused, wherever
it is asked for, without saying whose the unit is; the service manager refuses to write or to remove it
whoever calls; and what a server had already goes on working for both.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from noust.core import app_process_store
from noust.core.app_process_store import SOURCE_REPOSITORY, ProcessRecord
from noust.core.applock import app_lock
from noust.core.config import Config
from noust.core.exceptions import DomainConflictError
from noust.core.runner import CommandResult, FakeRunner, set_runner
from noust.core.store import App, Service
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.target import name_lock
from noust.deployers.monorepo import MonorepoDeployer
from noust.managers import app_processes
from noust.managers.app_names import require_new_app, require_new_unit
from noust.managers.app_processes import ProcessManager, refusal
from noust.managers.app_replicas import ReplicaChange, ReplicaManager
from noust.managers.service_manager import ServiceManager
from tests.support.monorepo_sandbox import workspace_tree
from tests.support.teams_support import World, build_world

THEIRS, MINE = "shop.example.com", "shop.example"
UNIT = "shop-example-com-worker"
THEIR_COMMAND, MY_COMMAND = "/usr/bin/node theirs.js", "/usr/bin/node mine.js"


class Systemd(FakeRunner):
    """systemd as far as this asks it: what was started is loaded, and every unit has a journal."""

    def __init__(self) -> None:
        super().__init__()
        self.loaded: set[str] = set()

    def run(self, argv: Any, **options: Any) -> CommandResult:
        call = tuple(map(str, argv))
        answer = super().run(argv, **options)
        text = None
        if call[:2] == ("systemctl", "list-units"):
            wanted = call[-1].split("*")[0]
            text = "\n".join(
                f"{unit}.service loaded active running x"
                for unit in sorted(self.loaded)
                if unit.startswith(wanted)
            )
        elif call[:2] == ("systemctl", "show") and "ActiveState" in call[-1]:
            text = "ActiveState=active\nSubState=running\nNRestarts=0\n"
        elif call[:2] == ("systemctl", "restart"):
            self.loaded.add(call[2].removesuffix(".service"))
        elif call[0] == "journalctl":
            text = "a line of the journal"
        return answer if text is None else CommandResult(argv=call, exit_code=0, stdout=text)


@pytest.fixture
def systemd() -> Systemd:
    return Systemd()


@pytest.fixture
def units(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "systemd"
    directory.mkdir()
    monkeypatch.setattr(ServiceManager, "SYSTEMD_DIR", directory)
    monkeypatch.setattr(ServiceManager, "UNIT_SEARCH_DIRS", (directory,))
    return directory


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: FakeRunner,
    systemd: Systemd,
    units: Path,
) -> World:
    monkeypatch.setattr(Config, "apps_directory", property(lambda self: tmp_path / "apps"))
    monkeypatch.setattr(app_processes, "SETTLE_SECONDS", 0.01)
    made = build_world(tmp_path, monkeypatch)
    set_runner(systemd)
    return made


def add(world: World, domain: str, team: str, **changes: Any) -> App:
    target = world.targets[team]
    root = Config().apps_directory / domain_to_app_name(domain)
    root.mkdir(parents=True)
    fields: dict[str, Any] = {
        "app_type": "nodejs",
        "app_path": str(root),
        "port": 3100,
        "status": "running",
        "layout": "inplace",
        "project_id": target.project_id,
        "environment_id": target.environment_id,
    }
    return world.store.create_app(App(domain=domain, **(fields | changes)))


@pytest.fixture
def theirs(world: World) -> App:
    """An application of ``acme`` with a process of its own."""
    app = add(world, THEIRS, "acme")
    ProcessManager().set_process(THEIRS, ProcessRecord(name="worker", command=THEIR_COMMAND))
    return app


@pytest.fixture
def mine(world: World, theirs: App) -> App:
    """One of ``globex``, whose processes can be called like the other's."""
    return add(world, MINE, "globex")


@pytest.fixture
def both(world: World, mine: App) -> App:
    """A server that already had the two: the row is there from before it was refused."""
    app_process_store.put_process(
        MINE,
        ProcessRecord(name="com-worker", command=MY_COMMAND),
        updated_by="bob",
        store=world.store,
    )
    return mine


def put(world: World, name: str, who: str = "bob") -> Any:
    return world.client.put(
        f"/api/apps/{MINE}/processes/{name}", headers=world.as_(who), json={"command": MY_COMMAND}
    )


def template(units: Path, base: str = UNIT) -> str:
    return (units / f"{base}@.service").read_text()


# A process ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["bob", "admin"])
def test_a_process_called_like_another_applications_is_refused(
    world: World, mine: App, units: Path, systemd: Systemd, who: str
) -> None:
    before = template(units)
    systemd.calls.clear()

    answer = put(world, "com-worker", who)

    assert answer.status_code == 409
    assert answer.json()["coded"]["code"] == "names.unit_taken"
    assert THEIRS not in answer.text
    assert template(units) == before
    assert app_process_store.get_process(MINE, "com-worker", store=world.store) is None
    assert not any(call[1:2] == ("restart",) for call in systemd.calls)


def test_the_template_of_a_zero_downtime_application_is_not_a_process_of_another(
    world: World, mine: App, units: Path
) -> None:
    ServiceManager().install_instance_template(
        "shop-example-com",
        command=THEIR_COMMAND,
        colors_directory="/srv/colors",
        environment={},
        environment_file=None,
        description="theirs",
        user="noust-app-acme",
    )
    before = template(units, "shop-example-com")

    assert put(world, "com").status_code == 409
    assert template(units, "shop-example-com") == before


def test_a_process_may_not_have_the_name_of_the_copies_of_another(world: World, mine: App) -> None:
    # It has no copies yet: the name is what they would be called.
    assert put(world, "com-replica").status_code == 409


def test_its_own_processes_are_created_changed_and_removed(
    world: World, mine: App, units: Path
) -> None:
    assert put(world, "worker").status_code == 200
    assert put(world, "worker").status_code == 200
    answer = world.client.get(f"/api/apps/{MINE}/processes/worker/logs", headers=world.as_("bob"))
    assert answer.status_code == 200
    assert "a line of the journal" in answer.text
    answer = world.client.delete(f"/api/apps/{MINE}/processes/worker", headers=world.as_("bob"))
    assert answer.status_code == 200
    assert not (units / "shop-example-worker@.service").exists()
    assert MY_COMMAND not in template(units)


def test_a_process_waits_for_the_deployment_that_is_taking_its_name(
    world: World, mine: App
) -> None:
    taken, release = threading.Event(), threading.Event()

    def deploy() -> None:
        with app_lock(name_lock("shop.example.net"), "first deployment"):
            taken.set()
            release.wait(30)

    thread = threading.Thread(target=deploy)
    thread.start()
    assert taken.wait(30)
    try:
        answer = put(world, "net")
    finally:
        release.set()
        thread.join(30)

    assert answer.status_code == 409
    assert answer.json()["coded"]["code"] == "names.being_deployed"
    assert put(world, "net").status_code == 200


def test_a_declared_process_called_like_anothers_is_skipped_and_the_rest_are_not(
    world: World, mine: App
) -> None:
    from noust.deployers.helpers.processes import parse_procfile

    declared = parse_procfile(f"com-worker: {MY_COMMAND}\nmail: {MY_COMMAND}\n")

    declaration = ProcessManager().declare(MINE, declared)

    assert [name for name, _reason in declaration.skipped] == ["com-worker"]
    assert THEIRS not in declaration.skipped[0][1]
    kept = app_process_store.list_processes(MINE, store=world.store)
    assert [(record.name, record.source) for record in kept] == [("mail", SOURCE_REPOSITORY)]
    # What the page says of the file is what a deployment would do with it.
    record = ProcessRecord(name="com-worker", command=MY_COMMAND)
    assert refusal(mine, record, store=world.store) == declaration.skipped[0][1]


# A new application --------------------------------------------------------------------------------


def test_a_new_application_is_not_called_like_a_process_of_another(world: World, mine: App) -> None:
    assert put(world, "net").status_code == 200

    with pytest.raises(DomainConflictError) as refused:
        require_new_app("shop.example.net")

    assert refused.value.coded is not None
    assert refused.value.coded.code == "names.same_on_server"
    assert MINE not in str(refused.value).replace("shop.example.net", "")


def test_a_new_application_is_not_called_like_a_service_somebody_made(world: World) -> None:
    world.store.create_service(
        Service(
            name="queue-example-com",
            unit_file="/etc/systemd/system/queue-example-com.service",
            working_directory="/srv/queue",
            command="/usr/bin/queue",
        )
    )

    with pytest.raises(DomainConflictError):
        require_new_app("queue.example.com")
    # Its deployment made the service just before it is recorded.
    assert require_new_app("queue.example.com", under_way=True) == "queue-example-com"


# The copies of the web process --------------------------------------------------------------------


def test_the_copies_of_the_web_process_are_refused_under_a_name_another_has(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    scaled: list[str] = []
    monkeypatch.setattr(ReplicaManager, "check_eligible", lambda self, app: None)
    monkeypatch.setattr(
        ReplicaManager,
        "_scale",
        lambda self, app, before, wanted, actor: (
            scaled.append(app.domain)
            or ReplicaChange(domain=app.domain, copies=wanted + 1, before=1)
        ),
    )
    add(world, f"{MINE}.replica", "acme")
    add(world, MINE, "globex")
    add(world, "other.example", "globex")
    copies = ReplicaManager(store=world.store, services=ServiceManager())

    with pytest.raises(DomainConflictError) as refused:
        copies.set_copies(MINE, 2)
    copies.set_copies("other.example", 2)

    assert refused.value.coded is not None
    assert refused.value.coded.code == "names.unit_taken"
    assert scaled == ["other.example"]


# A workspace --------------------------------------------------------------------------------------


def monorepo(root: Path, runner: FakeRunner) -> MonorepoDeployer:
    instance = MonorepoDeployer(runner=runner)
    instance.domain = MINE
    instance.app_name = domain_to_app_name(MINE)
    instance.app_path = root
    return instance


def test_a_workspace_whose_unit_is_anothers_is_refused(
    world: World, tmp_path: Path, runner: FakeRunner
) -> None:
    workspace_tree(tmp_path / "mono")
    instance = monorepo(tmp_path / "mono", runner)
    instance._discover_workspaces()
    first = instance.workspaces[0].name
    app = add(world, "elsewhere.example.com", "acme")
    row = Service(
        app_id=app.id,
        name=f"shop-example-{first}",
        unit_file=f"/etc/systemd/system/shop-example-{first}.service",
        working_directory="/srv",
        command=THEIR_COMMAND,
    )
    world.store.create_service(row)

    with pytest.raises(DomainConflictError):
        monorepo(tmp_path / "mono", runner)._discover_workspaces()


def test_a_workspace_it_has_already_is_not_asked_again(
    world: World, tmp_path: Path, runner: FakeRunner
) -> None:
    workspace_tree(tmp_path / "mono")
    app = add(world, MINE, "globex", app_type="monorepo")
    instance = monorepo(tmp_path / "mono", runner)
    instance._discover_workspaces()
    for workspace in instance.workspaces:
        world.store.create_service(
            Service(
                app_id=app.id,
                name=f"shop-example-{workspace.name}",
                unit_file=f"/etc/systemd/system/shop-example-{workspace.name}.service",
                working_directory="/srv",
                command=MY_COMMAND,
            )
        )

    monorepo(tmp_path / "mono", runner)._discover_workspaces()


# The door -----------------------------------------------------------------------------------------


def test_the_service_manager_does_not_write_or_remove_the_unit_of_another(
    world: World, mine: App, units: Path, systemd: Systemd
) -> None:
    services = ServiceManager()
    systemd.calls.clear()
    before = template(units)
    context = ProcessManager()._context(mine, ProcessRecord(name="x", command=MY_COMMAND))

    for touch in (
        lambda: services.install_unit(f"{UNIT}@", "process@", context, application=MINE),
        lambda: services.install_unit(f"{UNIT}@", "process@", context),
        lambda: services.remove_template(UNIT, application=MINE),
        lambda: services.remove_template(UNIT),
        lambda: services.delete_service(f"{UNIT}@1", keep_record=True, application=MINE),
        lambda: services.create_service(UNIT, MY_COMMAND, "/srv", application=MINE),
        lambda: services.create_service(UNIT, MY_COMMAND, "/srv"),
    ):
        with pytest.raises(DomainConflictError) as refused:
            touch()
        assert THEIRS not in str(refused.value)

    assert template(units) == before
    assert not any(call[1:2] in (("stop",), ("disable",)) for call in systemd.calls)


def test_a_name_an_application_has_is_free_for_itself(world: World, theirs: App) -> None:
    require_new_unit(THEIRS, UNIT, store=world.store)
    with pytest.raises(DomainConflictError):
        require_new_unit(MINE, UNIT, store=world.store)


# A server that had the two ------------------------------------------------------------------------


def test_a_pair_from_before_is_still_updated(world: World, both: App, units: Path) -> None:
    assert put(world, "com-worker").status_code == 200
    ProcessManager().set_process(
        THEIRS, ProcessRecord(name="worker", command="/usr/bin/node v2.js")
    )

    assert "v2.js" in template(units)


def test_a_pair_from_before_does_not_read_the_others_journal_or_state(
    world: World, both: App, systemd: Systemd
) -> None:
    systemd.calls.clear()

    logs = world.client.get(f"/api/apps/{MINE}/processes/com-worker/logs", headers=world.as_("bob"))
    listed = world.client.get(f"/api/apps/{MINE}/processes", headers=world.as_("bob"))

    assert logs.status_code == 409
    assert THEIRS not in logs.text
    assert listed.status_code == 200
    copies = listed.json()["processes"][0]["instances"]
    assert "running" not in str(copies).lower().replace("'running': false", "")
    assert not any(call[0] == "journalctl" for call in systemd.calls)
    assert not any(f"{UNIT}@" in part for call in systemd.calls for part in call)


def test_removing_one_of_a_pair_from_before_leaves_the_other_running(
    world: World, both: App, units: Path, systemd: Systemd
) -> None:
    systemd.calls.clear()

    answer = world.client.delete(f"/api/apps/{MINE}/processes/com-worker", headers=world.as_("bob"))

    assert answer.status_code == 200
    assert app_process_store.get_process(MINE, "com-worker", store=world.store) is None
    assert THEIR_COMMAND in template(units)
    assert not any(call[1:2] in (("stop",), ("disable",)) for call in systemd.calls)
    # What is left is one application's again, and answers as before.
    assert "a line" in ProcessManager().logs(THEIRS, "worker")
