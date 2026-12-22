# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A backup belongs to the application it was taken of, and is asked for as that application's.

An operation that names an application and a backup is judged by the application: the backup has to
be one of its own. Putting one application's backup into another is an operation of its own
(``noust backup restore ID --target-domain``), asked for by whoever runs the server.
"""

from __future__ import annotations

import ast
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.cli.commands import backup as backup_cli
from noust.core.exceptions import BackupError
from noust.core.logger import Logger
from noust.core.runner import FakeRunner
from noust.core.store import App, NoustStore
from noust.managers.backup_manager import BackupManager, BackupMetadata
from noust.managers.restore_drill import RestoreDrill
from noust.managers.rollback_manager import RollbackManager
from noust.web.api import jobs as jobs_api
from noust.web.permissions.scopes import INSTANCE, rule_for
from tests.support.teams_support import World, build_world

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src" / "noust"

MINE = "shop.acme.example"
OTHERS = "blog.globex.example"


class Machine:
    """A server with two applications, their files and a real backup manager over them."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> None:
        """
        Args:
            root: Where everything lives.
            monkeypatch: Patching helper.
            runner: The process runner.
        """
        self.apps = root / "apps"
        self.copies = root / "backups"
        self.copies.mkdir()
        # rsync is a process; the copy made without it is the one a test can look at.
        real_which = shutil.which
        monkeypatch.setattr(
            shutil, "which", lambda name, *a, **k: None if name == "rsync" else real_which(name)
        )
        self.runner = runner

    def manager(self) -> BackupManager:
        """
        Returns:
            The manager, over this server's folders.
        """
        manager = BackupManager(runner=self.runner)
        manager.config.set("apps_directory", str(self.apps))
        manager.backup_dir = self.copies
        return manager

    def rollbacks(self) -> RollbackManager:
        """
        Returns:
            The rollback manager over :meth:`manager`, with no unit and nothing to rebuild.
        """
        rollbacks = RollbackManager(verbose=False)
        rollbacks.backup_manager = self.manager()
        rollbacks.service_manager = SimpleNamespace(  # type: ignore[assignment]
            get_status=lambda name: {"exists": False}
        )
        return rollbacks

    def app(self, store: NoustStore, domain: str, text: str) -> Path:
        """
        Args:
            store: The store it is recorded in.
            domain: The application.
            text: What its page says.

        Returns:
            Its directory.
        """
        home = self.apps / domain.replace(".", "-")
        home.mkdir(parents=True, exist_ok=True)
        (home / "index.html").write_text(text)
        if store.get_app(domain) is None:
            store.create_app(App(domain=domain, app_type="static", app_path=str(home)))
        return home


@pytest.fixture
def store(tmp_path: Path) -> Iterator[NoustStore]:
    NoustStore.reset_instance()
    instance = NoustStore(tmp_path / "noust.db")
    try:
        yield instance
    finally:
        instance.close()
        NoustStore.reset_instance()


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Machine:
    return Machine(tmp_path, monkeypatch, runner)


def back(machine: Machine, domain: str, backup_id: str | None = None) -> bool:
    """
    Args:
        machine: The server.
        domain: The application that goes back.
        backup_id: The backup named.

    Returns:
        What the rollback answers.
    """
    return machine.rollbacks().rollback(
        domain, backup_id, rebuild=False, gate=lambda: (True, ""), app_type="static"
    )


class TestARollbackUsesOneOfTheApplicationSOwnBackups:
    def test_another_application_s_backup_is_not_found_and_nothing_changes(
        self, machine: Machine, store: NoustStore
    ) -> None:
        mine = machine.app(store, MINE, "shop, today")
        others = machine.app(store, OTHERS, "blog, then")
        theirs = machine.manager().create(OTHERS)
        (others / "index.html").write_text("blog, today")

        with pytest.raises(BackupError, match="Backup not found"):
            back(machine, MINE, theirs.id)

        assert (others / "index.html").read_text() == "blog, today"
        assert (mine / "index.html").read_text() == "shop, today"
        assert machine.manager().list_backups(MINE) == []
        assert store.list_deployments(MINE) == []

    def test_a_backup_that_is_not_there_is_answered_the_same(
        self, machine: Machine, store: NoustStore
    ) -> None:
        machine.app(store, MINE, "shop")
        machine.app(store, OTHERS, "blog")
        theirs = machine.manager().create(OTHERS).id
        said = []
        for named in (theirs, "blog-globex-example_20200101_000000"):
            with pytest.raises(BackupError) as refusal:
                back(machine, MINE, named)
            said.append(str(refusal.value).replace(named, "ID"))

        assert said[0] == said[1]

    def test_its_own_backup_is_restored_and_the_copy_taken_first_is_its_own(
        self, machine: Machine, store: NoustStore
    ) -> None:
        mine = machine.app(store, MINE, "shop, then")
        chosen = machine.manager().create(MINE)
        (mine / "index.html").write_text("shop, today")

        assert back(machine, MINE, chosen.id) is True

        assert (mine / "index.html").read_text() == "shop, then"
        taken = [b for b in machine.manager().list_backups(MINE) if b.id != chosen.id]
        assert [b.domain for b in taken] == [MINE]

    def test_the_command_says_how_the_backup_of_an_earlier_application_is_put_back(
        self, machine: Machine, store: NoustStore, monkeypatch: pytest.MonkeyPatch, capsys: Any
    ) -> None:
        machine.app(store, MINE, "shop, then")
        kept = machine.manager().create(MINE)
        store.delete_app(MINE)
        machine.app(store, MINE, "shop, made again")
        monkeypatch.setattr(backup_cli, "RollbackManager", lambda **_: machine.rollbacks())
        monkeypatch.setattr(backup_cli, "BackupManager", lambda **_: machine.manager())
        way = f"noust backup restore {kept.id} --target-domain {MINE}"

        for named in (kept.id, None):
            assert backup_cli._rollback_app(logger=Logger(), domain=MINE, backup_id=named) == 1
            assert way in " ".join(capsys.readouterr().out.split())
        missing = "shop-acme-example_20200101_000000"
        assert backup_cli._rollback_app(logger=Logger(), domain=MINE, backup_id=missing) == 1
        assert "--target-domain" not in capsys.readouterr().out

    def test_two_applications_whose_folder_is_the_same_keep_their_backups_apart(
        self, machine: Machine, store: NoustStore
    ) -> None:
        """``shop.a-b.example`` and ``shop-a.b.example`` are written to one folder of backups."""
        machine.app(store, "shop.a-b.example", "theirs")
        theirs = machine.manager().create("shop.a-b.example")

        with pytest.raises(BackupError, match="Backup not found"):
            machine.rollbacks().rollback_target("shop-a.b.example", theirs.id)
        with pytest.raises(BackupError, match="No backups found"):
            machine.rollbacks().rollback_target("shop-a.b.example")
        assert machine.rollbacks().list_rollback_points("shop-a.b.example") == []
        assert machine.rollbacks().rollback_target("shop.a-b.example").id == theirs.id

    def test_a_sidecar_that_calls_itself_by_another_name_is_not_that_backup(
        self, machine: Machine, store: NoustStore
    ) -> None:
        machine.app(store, MINE, "shop")
        machine.app(store, OTHERS, "blog")
        manager = machine.manager()
        mine, theirs = manager.create(MINE), manager.create(OTHERS)
        sidecar = manager.backup_dir / "shop-acme-example" / f"{mine.id}.json"
        sidecar.write_text(sidecar.read_text().replace(mine.id, theirs.id))

        with pytest.raises(BackupError, match="Backup not found"):
            machine.rollbacks().rollback_target(MINE, mine.id)

    def test_the_domain_is_compared_as_a_domain(self, machine: Machine, store: NoustStore) -> None:
        machine.app(store, MINE, "shop")
        chosen = machine.manager().create(MINE)

        assert machine.rollbacks().rollback_target("Shop.Acme.Example", chosen.id).id == chosen.id

    def test_a_backup_of_one_application_still_goes_into_another_when_that_is_what_is_asked(
        self, machine: Machine, store: NoustStore
    ) -> None:
        mine = machine.app(store, MINE, "shop, today")
        others = machine.app(store, OTHERS, "blog, then")
        theirs = machine.manager().create(OTHERS)
        (others / "index.html").write_text("blog, today")

        assert machine.manager().restore(theirs.id, target_domain=MINE) is True

        assert (mine / "index.html").read_text() == "blog, then"
        assert (others / "index.html").read_text() == "blog, today"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> World:
    return build_world(tmp_path, monkeypatch)


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What the jobs API puts in the queue."""
    seen: list[dict[str, Any]] = []

    def create_job(**kwargs: Any) -> SimpleNamespace:
        seen.append(kwargs)
        job = {
            "id": "j1",
            "type": "rollback",
            "name": "r",
            "description": "",
            "status": "queued",
            "progress": 0,
            "total_steps": 1,
            "current_step": "",
            "created_at": "2026-10-02T00:00:00",
        }
        return SimpleNamespace(
            id="j1", status=SimpleNamespace(value="queued"), to_dict=lambda: dict(job)
        )

    monkeypatch.setattr(jobs_api, "get_job_manager", lambda: SimpleNamespace(create_job=create_job))
    return seen


@pytest.fixture
def copies(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """One backup of each application, as the manager reads them."""
    held = {
        domain: BackupMetadata(
            id=f"{domain.replace('.', '-')}_20261101_020000",
            domain=domain,
            app_name=domain.replace(".", "-"),
            created_at="2099-11-01T02:00:00",
            size_bytes=1,
            app_type="nodejs",
            version="4.3.0",
            description="",
            includes_env=True,
            includes_node_modules=False,
        )
        for domain in (MINE, OTHERS)
    }
    by_id = {found.id: found for found in held.values()}
    monkeypatch.setattr(BackupManager, "get_backup", lambda self, backup_id: by_id.get(backup_id))
    return {domain: found.id for domain, found in held.items()}


class TestTheRouteAnswersBeforeQueueing:
    def test_another_team_s_backup_is_a_404_like_one_that_does_not_exist(
        self, world: World, queued: list[dict[str, Any]], copies: dict[str, str]
    ) -> None:
        answers = []
        for named in (copies[OTHERS], "blog-globex-example_20200101_000000"):
            response = world.client.post(
                "/api/jobs/rollback",
                headers=world.as_("omar"),
                json={"domain": MINE, "backup_id": named},
            )
            answers.append((response.status_code, response.text.replace(named, "ID")))

        assert answers[0][0] == 404
        assert answers[0] == answers[1]
        assert queued == []

    def test_who_sees_both_applications_is_told_the_same(
        self, world: World, queued: list[dict[str, Any]], copies: dict[str, str]
    ) -> None:
        response = world.client.post(
            "/api/jobs/rollback",
            headers=world.master,
            json={"domain": MINE, "backup_id": copies[OTHERS]},
        )

        assert response.status_code == 404
        assert queued == []

    def test_the_application_s_own_backup_is_queued(
        self, world: World, queued: list[dict[str, Any]], copies: dict[str, str]
    ) -> None:
        response = world.client.post(
            "/api/jobs/rollback",
            headers=world.as_("omar"),
            json={"domain": MINE, "backup_id": copies[MINE]},
        )

        assert response.status_code == 202, response.text
        assert queued[0]["kwargs"] == {"domain": MINE, "backup_id": copies[MINE]}

    def test_a_drill_of_another_application_s_backup_rehearses_nothing(
        self, world: World, copies: dict[str, str]
    ) -> None:
        report = RestoreDrill(BackupManager(), store=world.store).run(
            MINE, backup_id=copies[OTHERS]
        )

        assert not report.ok
        assert [step.name for step in report.steps] == ["backup"]


#: A parameter that names a copy somebody holds.
NAMES_A_COPY = re.compile(r"(?:.*_)?(?:backup|copy|snapshot|dump|archive|item)(?:_id|_name)?")

#: Every route a team reaches that takes the name of a copy, and where the copy is held to its owner.
HELD_TO_ITS_OWNER = {
    ("POST", "/api/jobs/rollback", "backup_id"): "RollbackManager.rollback_target",
    ("POST", "/api/apps/{domain}/restore-drills", "backup_id"): "RestoreDrill",
    ("DELETE", "/api/central-backups/{node}/{kind}", "item"): "the server and kind of the path",
    (
        "POST",
        "/api/central-backups/{node}/{kind}/restore",
        "item",
    ): "the server and kind of the path",
}

#: Who may look a backup up by its name alone, and why no application was named with it.
LOOKS_UP_BY_NAME_ALONE = {
    "managers/backup_ownership.py": "it is what holds a backup to the application named",
    "managers/backup_manager.py": "the operations on one backup, whose application is the backup's",
    "managers/backup_resend.py": "a send that waits, recorded with the backup it is of",
    "managers/backup_scheduler.py": "the backup the schedule has just taken",
    "managers/volume_backups.py": "the operations on one backup of a volume",
    "deployers/lifecycle.py": "whether the backup a deployment recorded is still there",
    "cli/commands/backup.py": "the backup is the argument; its application is said in the question",
    "web/jobs.py": "the jobs of the routes that are for the whole server",
    "web/api/backups.py": "routes for the whole server",
    "web/api/volume_backups.py": "routes for the whole server",
}


def named_fields(schemas: dict[str, Any], schema: dict[str, Any], seen: frozenset[str]) -> Any:
    """
    Args:
        schemas: The document's schemas.
        schema: One of them, or part of one.
        seen: The names already followed.

    Yields:
        ``(field, its schema)`` for every field of it, however deep.
    """
    reference = schema.get("$ref", "").rsplit("/", 1)[-1]
    if reference:
        if reference not in seen:
            yield from named_fields(schemas, schemas[reference], seen | {reference})
        return
    for key in ("anyOf", "allOf", "oneOf"):
        for part in schema.get(key, ()):
            yield from named_fields(schemas, part, seen)
    if isinstance(schema.get("items"), dict):
        yield from named_fields(schemas, schema["items"], seen)
    for name, inner in schema.get("properties", {}).items():
        yield name, inner
        yield from named_fields(schemas, inner, seen)


def takes_text(schema: dict[str, Any]) -> bool:
    """
    Args:
        schema: The schema of one value.

    Returns:
        Whether a piece of text fits in it.
    """
    return schema.get("type") == "string" or any(
        takes_text(part) for key in ("anyOf", "oneOf", "allOf") for part in schema.get(key, ())
    )


class TestWhatNamesACopyIsHeldToItsOwner:
    def test_every_route_a_team_reaches_that_names_a_copy_is_declared(self, world: World) -> None:
        document = world.client.app.openapi()  # type: ignore[attr-defined]
        schemas = document["components"]["schemas"]
        found = set()
        for template, operations in document["paths"].items():
            for method, operation in operations.items():
                rule = rule_for(method.upper(), template)
                if rule is None or rule.scoping == INSTANCE:
                    continue
                fields = [(p["name"], p.get("schema", {})) for p in operation.get("parameters", ())]
                for content in operation.get("requestBody", {}).get("content", {}).values():
                    fields.extend(named_fields(schemas, content.get("schema", {}), frozenset()))
                found |= {
                    (method.upper(), template, name)
                    for name, schema in fields
                    if NAMES_A_COPY.fullmatch(name) and takes_text(schema)
                }

        assert found == set(HELD_TO_ITS_OWNER), (
            "A route a team reaches takes the name of a copy. Hold the copy to the application the "
            "route is about (noust.managers.backup_ownership.backup_of) and add it here."
        )

    def test_a_backup_is_looked_up_with_its_application(self) -> None:
        callers = set()
        for path in sorted(SRC.rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get_backup"
                ):
                    callers.add(path.relative_to(SRC).as_posix())

        assert callers == set(LOOKS_UP_BY_NAME_ALONE), (
            "Where an application is named too, ask noust.managers.backup_ownership.backup_of."
        )
