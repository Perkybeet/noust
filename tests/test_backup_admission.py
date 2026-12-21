# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A restore puts back only what is the restored application's.

What a backup says of itself is input: a name in it is held to the rules Noust writes it with, and
a volume or a database is written only when it is the application's by what this server has (the
store, Docker, the stack that is deployed), when the server does not have it yet, or when nobody
owns it and this server signed the backup.
"""

from __future__ import annotations

import io
import json
import tarfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from noust.core.runner import FakeRunner
from noust.core.store import App, Database, NoustStore, get_store
from noust.managers.backup_manager import (
    MANIFEST_NAME,
    PAYLOAD_DIR,
    BackupError,
    BackupManager,
    BackupMetadata,
    server_id,
)
from noust.managers.database.records import DatabaseLink, DatabaseRecords
from noust.managers.docker_volumes import docker_merge_argv, docker_restore_argv
from noust.managers.rollback_manager import RollbackManager
from tests.support.backup_integrity import FakeDatabaseManager, apps_dir, manager  # noqa: F401

# A fixture imported from the support module is found by pytest in this module's namespace, and a
# test that asks for it by name looks like a redefinition of an import that is never used.
# ruff: noqa: F811

DOMAIN = "shop.example.com"
APP = "shop-example-com"
OTHER = "blog.example.net"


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
def apps(store: NoustStore, apps_dir: Path) -> dict[str, App]:
    """Two applications of this server, one of each domain."""
    (apps_dir / "blog-example-net").mkdir()
    (apps_dir / "blog-example-net" / "index.js").write_text("blog\n")
    return {
        domain: store.create_app(
            App(
                domain=domain,
                app_type="docker-compose",
                app_path=str(apps_dir / domain.replace(".", "-")),
            )
        )
        for domain in (DOMAIN, OTHER)
    }


def archive_of(path: Path, manifest: dict[str, Any] | None, *files: str) -> Path:
    """
    Args:
        path: Where to write it.
        manifest: What the archive says of itself; None for one of 1.x.
        *files: The payload's files.

    Returns:
        An archive of :data:`DOMAIN`'s tree.
    """
    with tarfile.open(path, "w:gz") as tar:
        entries = {f"{APP}/index.js": b"restored\n"}
        entries |= {f"{PAYLOAD_DIR}/{name}": b"payload" for name in files}
        if manifest is not None:
            entries[f"{PAYLOAD_DIR}/{MANIFEST_NAME}"] = json.dumps(manifest).encode()
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def with_volume(path: Path, name: Any, domain: str = DOMAIN) -> Path:
    entry = {"volume": name, "archive_path": f"{PAYLOAD_DIR}/volumes/v.tar.gz"}
    manifest = {"domain": domain, "app_root": APP, "volumes": [entry]}
    return archive_of(path, manifest, "volumes/v.tar.gz")


def with_database(path: Path, engine: Any, name: Any, domain: str = DOMAIN) -> Path:
    entry = {"engine": engine, "name": name, "archive_path": f"{PAYLOAD_DIR}/databases/d.sql"}
    manifest = {"domain": domain, "app_root": APP, "databases": [entry]}
    return archive_of(path, manifest, "databases/d.sql")


def docker_has(runner: FakeRunner, **projects: str) -> None:
    """
    Args:
        runner: The runner.
        **projects: The project that made each volume, by the volume's name; empty for none.
    """
    rows = [json.dumps({"name": name, "project": project}) for name, project in projects.items()]
    runner.script(["docker", "volume", "ls"], stdout="\n".join(rows) + "\n")


def mounted(runner: FakeRunner) -> list[str]:
    """
    Args:
        runner: The runner.

    Returns:
        What every helper container that writes was given as its data.
    """
    return [
        part
        for call in runner.calls
        if call[:2] == ("docker", "run")
        for part in call
        if part.endswith(":/data")
    ]


def signed(manager: BackupManager, archive: Path, domain: str = DOMAIN) -> BackupMetadata:
    """
    Args:
        manager: The manager.
        archive: An archive.
        domain: The application it is of.

    Returns:
        The sidecar this server writes beside it, read back.
    """
    metadata = BackupMetadata(
        id="shop-example-com_20261110_020000",
        domain=domain,
        app_name=APP,
        created_at="2026-11-10T02:00:00",
        size_bytes=1,
        app_type="docker-compose",
        version="4.3.0",
        description="",
        includes_env=True,
        includes_node_modules=False,
        checksum=manager._calculate_checksum(archive),
        # Taken here, of the application the store holds, as a backup this server takes says.
        origin=server_id(),
        app_id=getattr(get_store().get_app(domain), "id", None),
    )
    return BackupMetadata.from_dict(json.loads(manager._sidecar_text(metadata)))


class TestAVolumeIsAVolume:
    @pytest.mark.parametrize(
        "name", ["/etc", "..", "x:/host", "-v", "", "shop_data\n", None, ["a"]]
    )
    def test_what_is_not_the_name_of_one_refuses_the_restore(
        self,
        name: Any,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        home = Path(apps[DOMAIN].app_path)
        before = sorted(p.relative_to(home) for p in home.rglob("*"))

        with pytest.raises(BackupError, match="not a volume's name"):
            manager.restore_archive(with_volume(tmp_path / "a.tar.gz", name))

        assert mounted(runner) == []
        assert sorted(p.relative_to(home) for p in home.rglob("*")) == before
        assert list(home.parent.glob(".noust-restore-*")) == []

    @pytest.mark.parametrize("build", [docker_merge_argv, docker_restore_argv])
    def test_the_command_that_writes_into_one_takes_nothing_else(self, build: Any) -> None:
        assert "shop_data:/data" in build("shop_data", Path("/b"), "v.tar.gz")
        for name in ("/etc", "..", "x:/host", "shop_data\n"):
            with pytest.raises(ValueError, match="not the name"):
                build(name, Path("/b"), "v.tar.gz")


class TestAVolumeOfTheApplication:
    def test_one_its_project_made_is_written(
        self, manager: BackupManager, runner: FakeRunner, apps: dict[str, App], tmp_path: Path
    ) -> None:
        docker_has(runner, **{f"{APP}_data": APP})

        manager.restore_archive(with_volume(tmp_path / "a.tar.gz", f"{APP}_data"))

        assert mounted(runner) == [f"{APP}_data:/data"]

    def test_one_the_server_does_not_have_is_made(
        self, manager: BackupManager, runner: FakeRunner, store: NoustStore, tmp_path: Path
    ) -> None:
        """A new server: nothing in the store, nothing in Docker."""
        manager.restore_archive(with_volume(tmp_path / "a.tar.gz", "company-shared"))

        assert mounted(runner) == ["company-shared:/data"]

    def test_one_an_earlier_restore_made_is_written_again(
        self, manager: BackupManager, runner: FakeRunner, store: NoustStore, tmp_path: Path
    ) -> None:
        docker_has(runner, **{f"{APP}_data": ""})

        manager.restore_archive(with_volume(tmp_path / "a.tar.gz", f"{APP}_data"))

        assert mounted(runner) == [f"{APP}_data:/data"]

    def test_one_with_a_name_of_its_own_is_written_when_the_deployed_stack_declares_it(
        self, manager: BackupManager, runner: FakeRunner, apps: dict[str, App], tmp_path: Path
    ) -> None:
        docker_has(runner, **{"company-shared": "somebody"})
        (Path(apps[DOMAIN].app_path) / "docker-compose.yml").write_text(
            "services: {}\nvolumes:\n  shared:\n    name: company-shared\n"
        )
        runner.script(["docker", "compose"], exit_code=1, stderr="no")

        manager.restore_archive(with_volume(tmp_path / "a.tar.gz", "company-shared"))

        assert mounted(runner) == ["company-shared:/data"]

    @pytest.mark.parametrize(
        ("name", "project"),
        [
            ("blog-example-net_data", "blog-example-net"),
            ("portainer_data", ""),
            (f"{APP}_admin_data", f"{APP}_admin"),
        ],
    )
    def test_one_that_is_not_its_own_refuses_the_restore(
        self,
        name: str,
        project: str,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        docker_has(runner, **{name: project})

        with pytest.raises(BackupError, match=f"is not {DOMAIN}'s"):
            manager.restore_archive(with_volume(tmp_path / "a.tar.gz", name))

        assert mounted(runner) == []
        assert not (Path(apps[DOMAIN].app_path) / "index.js").exists()

    def test_the_stack_the_backup_brings_does_not_make_it_its_own(
        self, manager: BackupManager, runner: FakeRunner, apps: dict[str, App], tmp_path: Path
    ) -> None:
        docker_has(runner, portainer_data="")
        runner.script(["docker", "compose"], exit_code=1, stderr="no")
        archive = with_volume(tmp_path / "a.tar.gz", "portainer_data")
        body = b"services: {}\nvolumes:\n  d:\n    name: portainer_data\n"
        repacked = tmp_path / "b.tar.gz"
        with tarfile.open(archive) as old, tarfile.open(repacked, "w:gz") as new:
            for member in old:
                new.addfile(member, old.extractfile(member))
            info = tarfile.TarInfo(f"{APP}/docker-compose.yml")
            info.size = len(body)
            new.addfile(info, io.BytesIO(body))

        with pytest.raises(BackupError, match="portainer_data"):
            manager.restore_archive(repacked)

        assert mounted(runner) == []

    def test_nothing_is_replaced_when_docker_does_not_say_which_there_are(
        self, manager: BackupManager, runner: FakeRunner, apps: dict[str, App], tmp_path: Path
    ) -> None:
        runner.script(["docker", "volume", "ls"], exit_code=1, stderr="daemon is down")

        with pytest.raises(BackupError, match="daemon is down"):
            manager.restore_archive(with_volume(tmp_path / "a.tar.gz", f"{APP}_data"))

        assert not (Path(apps[DOMAIN].app_path) / "index.js").exists()

    def test_one_nobody_owns_comes_back_from_a_backup_this_server_signed(
        self, manager: BackupManager, runner: FakeRunner, apps: dict[str, App], tmp_path: Path
    ) -> None:
        docker_has(runner, legacy_data="")
        archive = with_volume(tmp_path / "a.tar.gz", "legacy_data")
        metadata = signed(manager, archive)

        manager.restore_archive(
            archive, fallback=metadata, expected_checksum=metadata.checksum or ""
        )

        assert mounted(runner) == ["legacy_data:/data"]

    @pytest.mark.parametrize("change", ["mac", "checksum", "unchecked"])
    def test_and_not_from_one_whose_seal_does_not_hold(
        self,
        change: str,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        docker_has(runner, legacy_data="")
        archive = with_volume(tmp_path / "a.tar.gz", "legacy_data")
        metadata = signed(manager, archive)
        checked: str | None = metadata.checksum
        if change == "mac":
            metadata.mac = None
        elif change == "checksum":
            metadata.checksum = "0" * 64
        else:
            checked = None

        with pytest.raises(BackupError, match="legacy_data"):
            manager.restore_archive(archive, fallback=metadata, expected_checksum=checked)

        assert mounted(runner) == []


class TestADatabaseOfTheApplication:
    @pytest.mark.parametrize(
        ("engine", "name"),
        [
            ("postgresql", "a;b"),
            ("postgresql", ""),
            ("postgresql", None),
            (None, "shop"),
            ("mysql", "a/b"),
        ],
    )
    def test_what_is_not_the_name_of_one_refuses_the_restore(
        self,
        engine: Any,
        name: Any,
        manager: BackupManager,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        with pytest.raises(BackupError, match="not a database's name"):
            manager.restore_archive(with_database(tmp_path / "a.tar.gz", engine, name))

        assert FakeDatabaseManager.restored == []

    @pytest.mark.parametrize("by", ["row", "link"])
    def test_one_it_owns_or_is_linked_to_is_loaded(
        self,
        by: str,
        manager: BackupManager,
        apps: dict[str, App],
        store: NoustStore,
        tmp_path: Path,
    ) -> None:
        FakeDatabaseManager.present = {"shop"}
        app_id = apps[DOMAIN].id or 0
        if by == "row":
            store.create_database(Database(app_id=app_id, name="shop", engine="postgresql"))
        else:
            DatabaseRecords(store).save_link(
                DatabaseLink(app_id=app_id, engine="postgres", db_name="shop", env_var="X")
            )

        manager.restore_archive(with_database(tmp_path / "a.tar.gz", "postgresql", "shop"))

        assert [name for name, _path, _text in FakeDatabaseManager.restored] == ["shop"]

    def test_one_the_server_does_not_have_is_made(
        self, manager: BackupManager, store: NoustStore, tmp_path: Path
    ) -> None:
        manager.restore_archive(with_database(tmp_path / "a.tar.gz", "postgresql", "shop"))

        assert [name for name, _path, _text in FakeDatabaseManager.restored] == ["shop"]

    @pytest.mark.parametrize(
        ("engine", "name"),
        [
            ("postgresql", "blog"),
            ("postgres", "BLOG"),
            ("postgresql", "loose"),
            ("postgresql", "postgres"),
            ("mysql", "MYSQL"),
            ("redis", "0"),
        ],
    )
    def test_one_that_is_not_its_own_refuses_the_restore(
        self,
        engine: str,
        name: str,
        manager: BackupManager,
        apps: dict[str, App],
        store: NoustStore,
        tmp_path: Path,
    ) -> None:
        FakeDatabaseManager.present = {"blog", "loose"}
        store.create_database(Database(app_id=apps[OTHER].id, name="blog", engine="postgresql"))

        with pytest.raises(BackupError, match=f"not recorded as {DOMAIN}'s"):
            manager.restore_archive(with_database(tmp_path / "a.tar.gz", engine, name))

        assert FakeDatabaseManager.restored == []
        assert not (Path(apps[DOMAIN].app_path) / "index.js").exists()

    def test_another_application_s_is_not_written_even_from_a_backup_this_server_signed(
        self, manager: BackupManager, apps: dict[str, App], store: NoustStore, tmp_path: Path
    ) -> None:
        FakeDatabaseManager.present = {"blog"}
        store.create_database(Database(app_id=apps[OTHER].id, name="blog", engine="postgresql"))
        archive = with_database(tmp_path / "a.tar.gz", "postgresql", "blog")
        metadata = signed(manager, archive)

        with pytest.raises(BackupError, match="blog"):
            manager.restore_archive(archive, fallback=metadata, expected_checksum=metadata.checksum)

        assert FakeDatabaseManager.restored == []

    def test_one_it_is_no_longer_linked_to_comes_back_from_a_backup_this_server_signed(
        self, manager: BackupManager, apps: dict[str, App], tmp_path: Path
    ) -> None:
        FakeDatabaseManager.present = {"shop"}
        archive = with_database(tmp_path / "a.tar.gz", "postgresql", "shop")
        metadata = signed(manager, archive)

        manager.restore_archive(archive, fallback=metadata, expected_checksum=metadata.checksum)

        assert [name for name, _path, _text in FakeDatabaseManager.restored] == ["shop"]


class TestABackupThisServerKeeps:
    """By its name, as the command, the console's job and an update that did not serve ask for it."""

    ID = "shop-example-com_20261110_020000"

    def kept(self, manager: BackupManager, tmp_path: Path) -> BackupMetadata:
        manifest = {
            "domain": DOMAIN,
            "app_root": APP,
            "volumes": [
                {"volume": "legacy_data", "archive_path": f"{PAYLOAD_DIR}/volumes/v.tar.gz"}
            ],
            "databases": [
                {
                    "engine": "postgresql",
                    "name": "shop",
                    "archive_path": f"{PAYLOAD_DIR}/databases/d.sql",
                }
            ],
        }
        folder = manager.backup_dir / APP
        folder.mkdir(parents=True)
        archive = archive_of(
            folder / f"{self.ID}.tar.gz", manifest, "volumes/v.tar.gz", "databases/d.sql"
        )
        metadata = signed(manager, archive)
        (folder / f"{self.ID}.json").write_text(json.dumps(metadata.to_dict()))
        return metadata

    @pytest.mark.parametrize("by", ["restore", "rollback"])
    def test_what_it_holds_comes_back_over_data_the_store_records_as_nobody_s(
        self,
        by: str,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        self.kept(manager, tmp_path)
        docker_has(runner, legacy_data="")
        FakeDatabaseManager.present = {"shop"}

        if by == "restore":
            assert manager.restore(self.ID) is True
        else:
            rollbacks = RollbackManager(verbose=False)
            rollbacks.backup_manager = manager
            rollbacks.service_manager = SimpleNamespace(  # type: ignore[assignment]
                get_status=lambda name: {"exists": False}
            )
            assert rollbacks.rollback(
                DOMAIN, self.ID, rebuild=False, gate=lambda: (True, ""), app_type="static"
            )

        assert "legacy_data:/data" in mounted(runner)
        assert [name for name, _path, _text in FakeDatabaseManager.restored] == ["shop"]

    def test_and_not_when_its_sidecar_was_written_by_somebody_else(
        self,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        tmp_path: Path,
    ) -> None:
        self.kept(manager, tmp_path)
        docker_has(runner, legacy_data="")
        FakeDatabaseManager.present = {"shop"}
        sidecar = manager.backup_dir / APP / f"{self.ID}.json"
        sidecar.write_text(json.dumps({**json.loads(sidecar.read_text()), "mac": None}))

        with pytest.raises(BackupError, match="legacy_data"):
            manager.restore(self.ID)

        assert mounted(runner) == [] and FakeDatabaseManager.restored == []


class TestABackupPutIntoAnotherApplication:
    def test_its_files_go_and_the_data_of_the_application_it_is_of_stays(
        self,
        manager: BackupManager,
        runner: FakeRunner,
        apps: dict[str, App],
        store: NoustStore,
        tmp_path: Path,
    ) -> None:
        docker_has(runner, **{f"{APP}_data": APP})
        FakeDatabaseManager.present = {"shop"}
        store.create_database(Database(app_id=apps[DOMAIN].id, name="shop", engine="postgresql"))
        manifest = {
            "domain": DOMAIN,
            "app_root": APP,
            "volumes": [
                {"volume": f"{APP}_data", "archive_path": f"{PAYLOAD_DIR}/volumes/v.tar.gz"}
            ],
            "databases": [
                {
                    "engine": "postgresql",
                    "name": "shop",
                    "archive_path": f"{PAYLOAD_DIR}/databases/d.sql",
                }
            ],
        }
        archive = archive_of(tmp_path / "a.tar.gz", manifest, "volumes/v.tar.gz", "databases/d.sql")

        assert manager.restore_archive(archive, target_domain=OTHER) is True

        assert (Path(apps[OTHER].app_path) / "index.js").read_text() == "restored\n"
        assert mounted(runner) == []
        assert FakeDatabaseManager.restored == []

    def test_a_database_both_use_is_loaded(
        self, manager: BackupManager, apps: dict[str, App], store: NoustStore, tmp_path: Path
    ) -> None:
        FakeDatabaseManager.present = {"shared"}
        for app in apps.values():
            DatabaseRecords(store).save_link(
                DatabaseLink(app_id=app.id or 0, engine="postgresql", db_name="shared", env_var="X")
            )

        manager.restore_archive(
            with_database(tmp_path / "a.tar.gz", "postgresql", "shared"), target_domain=OTHER
        )

        assert [name for name, _path, _text in FakeDatabaseManager.restored] == ["shared"]


class TestAnArchiveOfOneDotX:
    """Its dumps are in the folder of this server's backups, and each is of one database."""

    def restore(self, manager: BackupManager, tmp_path: Path, where: Path) -> None:
        where.parent.mkdir(parents=True, exist_ok=True)
        where.write_text("-- kept\n")
        metadata = signed(manager, archive_of(tmp_path / "a.tar.gz", None))
        metadata.database_backups = [
            {"engine": "postgresql", "name": "shop", "backup_path": str(where)}
        ]
        manager.restore_archive(tmp_path / "a.tar.gz", fallback=metadata)

    @pytest.mark.parametrize(
        "where",
        ["databases/postgresql-shop-20250101_020000.sql.gz", f"{APP}/shop.sql"],
    )
    def test_the_dump_of_its_database_is_loaded(
        self, where: str, manager: BackupManager, store: NoustStore, tmp_path: Path
    ) -> None:
        self.restore(manager, tmp_path, manager.backup_dir / where)

        assert [text for _name, _path, text in FakeDatabaseManager.restored] == ["-- kept\n"]

    @pytest.mark.parametrize(
        "where",
        [
            "databases/postgresql-blog-20250101_020000.sql.gz",
            "databases/mysql-shop-20250101_020000.sql.gz",
            "blog-example-net/shop.sql",
        ],
    )
    def test_one_of_another_database_or_application_is_not(
        self, where: str, manager: BackupManager, store: NoustStore, tmp_path: Path
    ) -> None:
        with pytest.raises(BackupError, match="points outside"):
            self.restore(manager, tmp_path, manager.backup_dir / where)

        assert FakeDatabaseManager.restored == []


class TestTheApplicationAnArchiveSaysItIsOf:
    @pytest.mark.parametrize("domain", ["../../etc", "shop example", "a\nb.example.com", 7])
    def test_it_is_a_domain(
        self, domain: Any, manager: BackupManager, store: NoustStore, tmp_path: Path
    ) -> None:
        archive = archive_of(tmp_path / "a.tar.gz", {"domain": domain, "app_root": APP})

        with pytest.raises(BackupError, match="does not say"):
            manager.restore_archive(archive)
