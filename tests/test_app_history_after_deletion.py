# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A domain is not an application: what one application leaves under its name is not the next one's.

When an application is deleted its backups, its deployments and its jobs stay, to read and to
restore it from. The name is free then, and the next application made on it, by any team, is
another application. Its rollback points, its history and its jobs are its own; what the one before
left is read and restored by whoever runs the server.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core import app_history
from noust.core.exceptions import BackupError
from noust.core.first_deploys import FirstDeploys
from noust.core.store import App, JobRecord, NoustStore
from noust.core.teams import Scope, ScopedStore, Target
from noust.core.teams.ownership import ownership_target
from noust.managers.backup_manager import BackupManager, BackupMetadata
from noust.managers.restore_drill import RestoreDrill
from noust.web.api import jobs as jobs_api
from tests.support.teams_support import World, build_world

NAME = "shop.acme.example"


def recreate(world: World, tmp_path: Path, team: str = "globex") -> App:
    """
    Delete acme's application and make another on its domain, in another team.

    Args:
        world: The server.
        tmp_path: Where the new one lives.
        team: The team that makes it.

    Returns:
        The new application.
    """
    assert world.store.delete_app(NAME)
    target = world.targets[team]
    return world.store.create_app(
        App(
            domain=NAME,
            app_type="nodejs",
            app_path=str(tmp_path / "again"),
            port=3001,
            status="running",
            project_id=target.project_id,
            environment_id=target.environment_id,
        )
    )


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: Any) -> Iterator[World]:
    built = build_world(tmp_path, monkeypatch)
    yield built
    NoustStore.reset_instance()


class TestTheHistoryOfAnEarlierApplicationOnTheName:
    def test_the_next_team_on_the_name_reads_none_of_it(self, world: World, tmp_path: Path) -> None:
        earlier = world.deployments[NAME]
        recreate(world, tmp_path)
        bob = world.as_("bob")

        deployments = world.client.get(f"/api/deployments?domain={NAME}", headers=bob).json()
        jobs = world.client.get(f"/api/jobs?domain={NAME}", headers=bob).json()

        assert deployments["items"] == []
        assert jobs["jobs"] == []
        assert world.client.get(f"/api/deployments/{earlier}", headers=bob).status_code == 404
        assert world.client.get("/api/jobs/job-shop", headers=bob).status_code == 404
        assert world.client.get(f"/api/deployments/{earlier}/log", headers=bob).status_code == 404

    def test_who_runs_the_server_still_reads_it(self, world: World, tmp_path: Path) -> None:
        earlier = world.deployments[NAME]
        recreate(world, tmp_path)

        listed = world.client.get(f"/api/deployments?domain={NAME}", headers=world.master).json()

        jobs = world.client.get(f"/api/jobs?domain={NAME}", headers=world.master).json()

        assert [item["id"] for item in listed["items"]] == [earlier]
        assert [job["id"] for job in jobs["jobs"]] == ["job-shop"]

    def test_what_the_new_application_writes_is_its_own_even_before_it_has_a_row(
        self, world: World, tmp_path: Path
    ) -> None:
        assert world.store.delete_app(NAME)
        # A first deployment queues its job and starts its history before it registers the app.
        world.store.create_job(JobRecord(id="job-again", type="deploy", name="d", domain=NAME))
        first = world.store.record_deployment_start(NAME, "panel", job_id="job-again")
        target = world.targets["globex"]
        world.store.create_app(
            App(
                domain=NAME,
                app_type="nodejs",
                app_path=str(tmp_path / "again"),
                project_id=target.project_id,
                environment_id=target.environment_id,
            )
        )
        later = world.store.record_deployment_start(NAME, "panel")
        bob = world.as_("bob")

        listed = world.client.get(f"/api/deployments?domain={NAME}", headers=bob).json()
        jobs = world.client.get(f"/api/jobs?domain={NAME}", headers=bob).json()

        assert sorted(item["id"] for item in listed["items"]) == [first, later]
        assert [job["id"] for job in jobs["jobs"]] == ["job-again"]

    def test_the_rows_of_a_deleted_application_carry_it(self, world: World) -> None:
        app = world.store.get_app(NAME)
        assert app is not None and app.id is not None
        world.store.add_domain(NAME, f"www.{NAME}", "alias")
        world.store.create_job(JobRecord(id="job-www", type="cert", name="c", domain=f"www.{NAME}"))

        world.store.delete_app(NAME)

        with world.store._transaction() as cursor:
            cursor.execute("SELECT row_id, app_id FROM retired_history WHERE row_table = 'jobs'")
            marks = dict(cursor.fetchall())
        assert marks == {"job-shop": app.id, "job-www": app.id}

    def test_a_team_reads_its_own_failed_first_attempt_after_it_tries_again(
        self, world: World, tmp_path: Path
    ) -> None:
        assert world.store.delete_app(NAME)
        target = world.targets["globex"]
        with ownership_target(target.project_id, target.environment_id):
            FirstDeploys(world.store).record("job-fail", NAME, origin="source")
        world.store.create_job(
            JobRecord(id="job-fail", type="deploy", name="d", domain=NAME, status="failed")
        )
        world.store.record_deployment_start(NAME, "panel", job_id="job-fail")
        # The failed deployment is undone: the name loses the row it had registered, if any.
        world.store.delete_app(NAME)
        recreate_after = world.store.create_app(
            App(
                domain=NAME,
                app_type="nodejs",
                app_path=str(tmp_path / "again"),
                project_id=target.project_id,
                environment_id=target.environment_id,
            )
        )
        assert recreate_after.id is not None

        bob = [
            j["id"] for j in world.client.get("/api/jobs", headers=world.as_("bob")).json()["jobs"]
        ]
        alice = [
            j["id"]
            for j in world.client.get("/api/jobs", headers=world.as_("alice")).json()["jobs"]
        ]

        assert "job-fail" in bob
        assert "job-fail" not in alice
        assert "job-shop" not in bob

    def test_a_scoped_store_holds_the_rule_too(self, world: World, tmp_path: Path) -> None:
        recreate(world, tmp_path)
        globex = ScopedStore(
            Scope(team_roles={world.targets["globex"].team_id: "admin"}, sees_all=False),
            world.store,
        )

        assert globex.list_deployments(domain=NAME) == []
        assert globex.get_latest_deployments([NAME]) == {}
        assert globex.get_job("job-shop") is None
        everything = ScopedStore(Scope.everything(), world.store)
        assert everything.get_latest_deployments([NAME]) != {}

    def test_a_principal_of_every_team_without_the_servers_rows_reads_none_of_it(
        self, world: World, tmp_path: Path
    ) -> None:
        # A person of a team speaking through a central: every team's, not the server's. What an
        # application that went left behind is no team's any more, so it is the server's.
        earlier = world.deployments[NAME]
        recreate(world, tmp_path)
        central = ScopedStore(Scope(sees_all=True, server_rows=False), world.store)

        assert earlier not in [d.id for d in central.list_deployments(domain=NAME)]
        assert central.get_job("job-shop") is None
        assert [j.id for j in central.list_jobs(domain=NAME)] == []
        everything = ScopedStore(Scope.everything(), world.store)
        assert everything.get_job("job-shop") is not None


def copy_of(
    folder: Path, domain: str, backup_id: str, created_at: str, **fields: Any
) -> BackupMetadata:
    """
    Write a backup as the manager keeps one.

    Args:
        folder: The backups' directory.
        domain: What its sidecar names.
        backup_id: Its identifier.
        created_at: When it was taken.
        **fields: More of its sidecar.

    Returns:
        Its metadata.
    """
    metadata = BackupMetadata(
        id=backup_id,
        domain=domain,
        app_name=domain.replace(".", "-"),
        created_at=created_at,
        size_bytes=1,
        app_type="nodejs",
        version="4.3.0",
        description="Scheduled backup",
        includes_env=True,
        includes_node_modules=False,
        **fields,
    )
    home = folder / domain.replace(".", "-")
    home.mkdir(parents=True, exist_ok=True)
    (home / f"{backup_id}.json").write_text(json.dumps(metadata.to_dict()))
    (home / f"{backup_id}.tar.gz").write_bytes(b"x")
    return metadata


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The backups' directory every manager of the test reads."""
    from noust.managers import backup_manager

    copies = tmp_path / "copies"
    copies.mkdir()
    monkeypatch.setattr(backup_manager, "resolve_backup_directory", lambda *a, **k: copies)
    monkeypatch.setattr(backup_manager, "server_id", lambda: "this-server")
    return copies


@pytest.fixture
def queued(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """What the jobs API puts in the queue."""
    seen: list[dict[str, Any]] = []

    def create_job(**kwargs: Any) -> SimpleNamespace:
        seen.append(kwargs)
        job = {"id": "j1", "type": "rollback", "name": "r", "description": "", "status": "queued"}
        job |= {"progress": 0, "total_steps": 1, "current_step": "", "created_at": "2026-12-18"}
        return SimpleNamespace(
            id="j1", status=SimpleNamespace(value="queued"), to_dict=lambda: dict(job)
        )

    monkeypatch.setattr(jobs_api, "get_job_manager", lambda: SimpleNamespace(create_job=create_job))
    return seen


class TestTheBackupsOfAnEarlierApplicationOnTheName:
    def test_they_are_not_rollback_points_of_the_next_one(
        self, world: World, folder: Path, tmp_path: Path, queued: list[dict[str, Any]]
    ) -> None:
        earlier = world.store.get_app(NAME)
        assert earlier is not None
        theirs = copy_of(
            folder,
            NAME,
            "shop-acme-example_20261201_020000",
            "2099-01-01T00:00:00",
            origin="this-server",
            app_id=earlier.id,
        )
        recreate(world, tmp_path)
        bob = world.as_("bob")

        points = world.client.get(f"/api/apps/{NAME}/rollback-points", headers=bob).json()
        rollback = world.client.post(
            "/api/jobs/rollback", headers=bob, json={"domain": NAME, "backup_id": theirs.id}
        )

        assert points["items"] == []
        assert rollback.status_code == 404
        assert queued == []

    def test_a_backup_taken_before_the_application_was_made_is_not_its_own(
        self, world: World, folder: Path, tmp_path: Path
    ) -> None:
        legacy = copy_of(folder, NAME, "shop-acme-example_20200101_020000", "2020-01-01T02:00:00")
        recreate(world, tmp_path)
        manager = BackupManager(verbose=False)

        with pytest.raises(BackupError, match="Backup not found"):
            from noust.managers.backup_ownership import backup_of

            backup_of(manager, NAME, legacy.id)
        report = RestoreDrill(manager, store=world.store).run(NAME)
        assert [step.name for step in report.steps] == ["backup"] and not report.ok

    def test_the_new_application_s_own_backups_are_its_rollback_points(
        self, world: World, folder: Path, tmp_path: Path
    ) -> None:
        again = recreate(world, tmp_path)
        own = copy_of(
            folder,
            NAME,
            "shop-acme-example_20991201_020000",
            "2099-12-01T02:00:00",
            origin="this-server",
            app_id=again.id,
        )
        legacy_after = copy_of(
            folder, NAME, "shop-acme-example_20991202_020000", "2099-12-02T02:00:00"
        )

        points = world.client.get(f"/api/apps/{NAME}/rollback-points", headers=world.as_("bob"))

        assert [item["id"] for item in points.json()["items"]] == [legacy_after.id, own.id]

    def test_a_backup_another_server_numbered_is_judged_by_when_it_was_taken(
        self, world: World, folder: Path, tmp_path: Path
    ) -> None:
        again = recreate(world, tmp_path)
        elsewhere = copy_of(
            folder,
            NAME,
            "shop-acme-example_20991203_020000",
            "2099-12-03T02:00:00",
            origin="another-server",
            app_id=(again.id or 0) + 40,
        )

        points = world.client.get(f"/api/apps/{NAME}/rollback-points", headers=world.as_("bob"))

        assert [item["id"] for item in points.json()["items"]] == [elsewhere.id]

    def test_whoever_runs_the_server_can_still_put_it_into_the_new_application(
        self, world: World, folder: Path, tmp_path: Path
    ) -> None:
        earlier = world.store.get_app(NAME)
        assert earlier is not None
        theirs = copy_of(
            folder,
            NAME,
            "shop-acme-example_20261201_020000",
            "2099-01-01T00:00:00",
            origin="this-server",
            app_id=earlier.id,
        )
        recreate(world, tmp_path)

        listed = world.client.get("/api/backups", headers=world.master).json()

        assert theirs.id in json.dumps(listed)

    def test_a_sidecar_says_which_application_it_was_taken_of(self) -> None:
        metadata = BackupMetadata.from_dict(
            {"id": "a", "domain": NAME, "app_name": "a", "created_at": "x", "app_id": 7}
        )

        assert metadata.app_id == 7
        assert metadata.to_dict()["app_id"] == 7
        assert BackupMetadata.from_dict({**metadata.to_dict(), "app_id": "7"}).app_id is None


def store_of_4_3(path: Path) -> NoustStore:
    """
    Make a store as 4.3.0 left it: the schema without the marks.

    Args:
        path: Where it lives.

    Returns:
        The store, to be closed and opened again by the code under test.
    """
    NoustStore.reset_instance()
    store = NoustStore(path)
    with store._transaction() as cursor:
        cursor.execute(f"DROP TABLE {app_history.TABLE}")
    return store


def marks(path: Path) -> dict[str, int]:
    """
    Args:
        path: A store.

    Returns:
        The marked rows (``d<id>`` for a deployment, the id for a job) and their marks.
    """
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute("SELECT row_table, row_id, app_id FROM retired_history")
        return {(f"d{row}" if table == "deployments" else row): app for table, row, app in rows}
    finally:
        connection.close()


class TestAStoreFromBeforeTheMarks:
    def test_what_ended_before_the_name_s_application_was_made_is_an_earlier_one_s(
        self, tmp_path: Path
    ) -> None:
        path = tmp_path / "noust.db"
        store = store_of_4_3(path)
        with store._transaction() as cursor:
            cursor.executemany(
                "INSERT INTO deployments (id, domain, status, triggered_by, started_at, "
                "finished_at) VALUES (?, ?, ?, 'panel', ?, ?)",
                [
                    (1, NAME, "success", "2026-01-01T10:00:00", "2026-01-01T10:05:00"),
                    (2, NAME, "success", "2026-06-01T09:58:00", "2026-06-01T10:03:00"),
                    (3, NAME, "success", "2026-07-01T10:00:00", "2026-07-01T10:02:00"),
                    (4, "gone.example", "failed", "2026-02-01T10:00:00", "2026-02-01T10:01:00"),
                    (5, "gone.example", "running", "2026-02-02T10:00:00", None),
                ],
            )
            cursor.executemany(
                "INSERT INTO jobs (id, type, name, status, domain, created_at, finished_at) "
                "VALUES (?, 'deploy', 'd', ?, ?, ?, ?)",
                [
                    ("earlier", "completed", NAME, "2026-01-01T09:59:00", "2026-01-01T10:06:00"),
                    ("first", "completed", NAME, "2026-06-01T09:57:00", "2026-06-01T10:04:00"),
                    ("server", "completed", None, "2026-01-01T09:00:00", "2026-01-01T09:01:00"),
                    (
                        "gone",
                        "failed",
                        "gone.example",
                        "2026-02-01T09:59:00",
                        "2026-02-01T10:01:00",
                    ),
                ],
            )
            cursor.execute(
                "INSERT INTO apps (domain, app_path, created_at, updated_at) VALUES (?, ?, ?, ?)",
                (NAME, "/srv/shop", "2026-06-01T10:01:00", "2026-06-01T10:01:00"),
            )
        store.close()
        NoustStore.reset_instance()

        NoustStore(path).close()
        NoustStore.reset_instance()

        assert marks(path) == {"d1": 0, "d4": 0, "earlier": 0, "gone": 0}

    def test_a_store_that_has_the_marks_is_not_settled_again(self, tmp_path: Path) -> None:
        path = tmp_path / "noust.db"
        NoustStore.reset_instance()
        store = NoustStore(path)
        store.record_deployment_start("nobody.example", "panel")
        with store._transaction() as cursor:
            cursor.execute("UPDATE deployments SET status = 'failed'")
        store.close()
        NoustStore.reset_instance()

        NoustStore(path).close()
        NoustStore.reset_instance()

        assert marks(path) == {}


class TestWhatANameKeepsWhenItsApplicationGoes:
    """Every table that names an application by its domain says what becomes of a row of it."""

    #: Tables keyed by a name with no row of ``apps`` to follow, and why each cannot reach the
    #: next application on the name: its rows are marked, forgotten with the application, read
    #: only by the server's routes, or are of something that is not an application.
    DECIDED = {
        "deployments": "marked (noust.core.app_history)",
        "jobs": "marked (noust.core.app_history)",
        "first_deploys": "held to the project the first deployment was queued for",
        "app_branch_pins": "forgotten by NoustStore.delete_app (compose_acceptance.forget)",
        "compose_exceptions": "forgotten by NoustStore.delete_app (compose_acceptance.forget)",
        "compose_accepted": "forgotten by NoustStore.delete_app (compose_acceptance.forget)",
        "compose_gate_state": "forgotten by NoustStore.delete_app (compose_acceptance.forget)",
        "backup_schedules": "forgotten by lifecycle.delete_app (_forget_backup_policies)",
        "volume_backup_policies": "forgotten by lifecycle.delete_app (_forget_backup_policies)",
        "tunnel_hostnames": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "stream_exposures": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "dns_record_refs": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "site_policies": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "site_auth_users": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "certificate_settings": "forgotten by lifecycle.delete_app (network_cleanup.forget_network)",
        "console_exposure": "the console's own name, the server's",
        "domain_registrations": "what a public registry says of a registrable domain",
    }

    def test_every_one_is_decided(self, tmp_path: Path) -> None:
        NoustStore.reset_instance()
        store = NoustStore(tmp_path / "noust.db")
        try:
            undecided = sorted(
                set(name_keyed_tables(store)) - self.DECIDED.keys() - set(STILL_TO_DECIDE)
            )
        finally:
            store.close()
            NoustStore.reset_instance()

        assert not undecided, (
            "These tables keep rows by an application's name and nothing says whether the next "
            "application made on that name reads them. Mark them with noust.core.app_history, "
            "forget them in NoustStore.delete_app, or say why they are not an application's:\n"
            + "\n".join(undecided)
        )

    def test_the_marked_ones_are_the_tables_of_history(self) -> None:
        assert set(app_history.TABLES) == {
            table for table, why in self.DECIDED.items() if why.startswith("marked")
        }

    def test_the_list_still_to_decide_only_gets_shorter(self, tmp_path: Path) -> None:
        NoustStore.reset_instance()
        store = NoustStore(tmp_path / "noust.db")
        try:
            tables = set(name_keyed_tables(store))
        finally:
            store.close()
            NoustStore.reset_instance()

        assert not set(STILL_TO_DECIDE) - tables, "take the tables that are gone off the list"
        assert not set(STILL_TO_DECIDE) & self.DECIDED.keys()


def name_keyed_tables(store: NoustStore) -> list[str]:
    """
    Args:
        store: A store at the current schema.

    Returns:
        The tables with a column that names an application by its domain and no foreign key that
        removes their rows with the application's.
    """
    found = []
    with store._transaction() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        for (table,) in cursor.fetchall():
            cursor.execute(f"PRAGMA table_info({table})")
            columns = {row[1] for row in cursor.fetchall()}
            cursor.execute(f"PRAGMA foreign_key_list({table})")
            follows = any(row[2] == "apps" and row[6] == "CASCADE" for row in cursor.fetchall())
            if columns & {"domain", "app_domain"} and not follows and table not in {"apps"}:
                found.append(table)
    return found


#: Tables keyed by a name that were there before the rule and still wait for a decision: the list
#: only gets shorter. Each is named, with what it holds, in the record of this rule.
STILL_TO_DECIDE: dict[str, str] = {
    "alert_rules": "the alert rules of an application",
    "approval_requests": "a request that waits for a second person, by the domain it names",
    "client_certificates": "the client certificates an application asks for",
    "cron_once_history": "what a one-time task of an application left",
    "delivery_cancel_requests": "a cancellation asked of a deployment that is running",
    "docker_stack_versions": "the versions of a stack's images",
    "fleet_builders": "a server that builds for others",
    "fleet_placements": "where a central placed an application",
    "preview_options": "the options of an application's previews",
    "preview_origins": "where a preview came from",
    "preview_policy": "the policy of an application's previews",
    "preview_settings": "the settings of an application's previews",
    "previews": "an application's previews",
    "restore_drills": "the reports of the drills of an application's backups",
    "site_config_versions": "the versions of a site's configuration",
    "source_follows": "a source a central follows for a server",
}


def scoped(world: World, team: str) -> ScopedStore:
    """
    Args:
        world: The server.
        team: A team.

    Returns:
        What a member of that team reads.
    """
    target: Target = world.targets[team]
    return ScopedStore(Scope(team_roles={target.team_id: "admin"}, sees_all=False), world.store)


class TestFollowingAJob:
    def test_an_earlier_application_s_job_is_not_followed_by_the_next_team(
        self, world: World, tmp_path: Path
    ) -> None:
        from noust.web.jobs import Job, JobType, get_job_manager

        recreate(world, tmp_path)
        get_job_manager()._jobs["job-shop"] = Job(
            id="job-shop",
            type=JobType.DEPLOY,
            name="Deploy",
            description="",
            metadata={"domain": NAME},
        )

        assert not scoped(world, "globex").sees_job("job-shop", NAME)
        assert ScopedStore(Scope.everything(), world.store).sees_job("job-shop", NAME)
        assert scoped(world, "globex").sees_job("not-kept", NAME)


class TestOtherWaysToTheSameName:
    def test_the_name_as_an_alias_of_another_application_reads_none_of_it(
        self, world: World
    ) -> None:
        assert world.store.delete_app(NAME)
        world.store.add_domain("blog.globex.example", NAME, "alias")

        assert scoped(world, "globex").list_deployments(domain=NAME) == []
        assert scoped(world, "globex").list_jobs(domain=NAME) == []

    def test_the_name_written_in_capitals_is_the_same_name(
        self, world: World, folder: Path, tmp_path: Path
    ) -> None:
        theirs = copy_of(folder, NAME, "shop-acme-example_20201201_020000", "2020-12-01T02:00:00")
        assert world.store.delete_app(NAME)
        target = world.targets["globex"]
        world.store.create_app(
            App(
                domain=NAME.upper(),
                app_type="nodejs",
                app_path=str(tmp_path / "again"),
                project_id=target.project_id,
                environment_id=target.environment_id,
            )
        )
        globex = scoped(world, "globex")

        assert globex.list_jobs(domain=NAME) == globex.list_jobs(domain=NAME.upper()) == []
        with pytest.raises(BackupError, match="Backup not found"):
            from noust.managers.backup_ownership import backup_of

            backup_of(BackupManager(verbose=False), NAME.upper(), theirs.id)

    def test_deleting_a_name_an_application_holds_in_other_letters_marks_nothing(
        self, world: World
    ) -> None:
        assert not world.store.delete_app(NAME.upper())

        assert [j.id for j in scoped(world, "acme").list_jobs(domain=NAME)] == ["job-shop"]

    def test_a_team_that_deletes_and_makes_its_own_name_again_starts_a_new_history(
        self, world: World, tmp_path: Path
    ) -> None:
        recreate(world, tmp_path, team="acme")

        assert (
            world.client.get(f"/api/jobs?domain={NAME}", headers=world.as_("alice")).json()["jobs"]
            == []
        )
