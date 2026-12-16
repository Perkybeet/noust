# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The unit of a database's backup policy has a name that fits, whatever the database is called.

A unit name is ``noust-backup-db-<engine>-<database>`` and is held to 64 characters, but a
database may be called up to 63: a backup of ``a_database_with_a_long_descriptive_name_...`` stayed
unscheduled with "Service name is too long: 66 characters". A name that fits is never changed
(timers already installed keep theirs); one that does not is cut and given a short hash of the
engine and the whole name, so the same database is always the same unit and two that share a long
start are two.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from noust.core.runner import FakeRunner
from noust.managers.backup_scheduler import BackupScheduler
from noust.managers.database.scope import ALL_DATABASES
from noust.validators.names import MAX_SERVICE_NAME_LENGTH, validate_service_name

LONG = "a_database_with_a_long_descriptive_name_for_the_reporting_wareh"  # 63 characters, the longest a database may be called
HASHED = re.compile(r"noust-backup-db-[a-z0-9@]+-[A-Za-z0-9_-]*\.[0-9a-f]{10}")


def _name(engine: str, database: str) -> str:
    return BackupScheduler.database_timer_name(engine, database)


class TestWhatFitsIsNotChanged:
    def test_a_short_database_keeps_the_name_every_installed_timer_has(self) -> None:
        assert _name("postgresql", "shop") == "noust-backup-db-postgresql-shop"

    def test_the_policy_of_all_databases_keeps_its_own(self) -> None:
        assert _name("postgresql", ALL_DATABASES) == "noust-backup-db-postgresql--all"

    def test_a_name_that_is_exactly_as_long_as_a_unit_may_be_is_not_cut(self) -> None:
        head = "noust-backup-db-postgresql-"
        database = "d" * (MAX_SERVICE_NAME_LENGTH - len(head))

        assert _name("postgresql", database) == head + database
        assert len(_name("postgresql", database)) == MAX_SERVICE_NAME_LENGTH


class TestWhatDoesNotFit:
    def test_the_longest_database_a_server_accepts_gets_a_unit_name_that_is_valid(self) -> None:
        assert len(LONG) == 63

        name = _name("postgresql", LONG)

        assert len(name) <= MAX_SERVICE_NAME_LENGTH
        assert validate_service_name(name) == name
        assert HASHED.fullmatch(name), name

    def test_it_is_the_same_unit_every_time(self) -> None:
        assert _name("postgresql", LONG) == _name("postgresql", LONG)

    def test_what_is_kept_of_the_name_is_its_start_so_a_person_can_read_it(self) -> None:
        assert _name("postgresql", LONG).startswith("noust-backup-db-postgresql-a_database_with_")

    def test_two_databases_that_share_their_whole_visible_start_are_two_units(self) -> None:
        names = {_name("postgresql", LONG[:-1] + suffix) for suffix in "abcdefghij"}

        assert len(names) == 10

    def test_one_database_of_two_engines_is_two_units(self) -> None:
        assert _name("postgresql", LONG) != _name("mysql", LONG)

    def test_a_managed_instance_of_an_engine_is_one_more_engine(self) -> None:
        name = _name("postgresql@pg16", LONG)

        assert len(name) <= MAX_SERVICE_NAME_LENGTH
        assert name != _name("postgresql", LONG)

    def test_a_name_with_a_dot_never_collides_with_a_database_because_a_database_has_none(
        self,
    ) -> None:
        # A database name is letters, digits, _, $ and -, so the dot that comes before the hash
        # is a character no unhashed unit name carries.
        assert "." not in _name("postgresql", "d" * 30)
        assert "." in _name("postgresql", LONG)


class TestInstalling:
    @pytest.fixture
    def systemd_dir(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        path = tmp_path / "systemd"
        path.mkdir()
        monkeypatch.setattr(BackupScheduler, "SYSTEMD_DIR", path)
        return path

    def test_a_policy_for_a_long_database_is_scheduled_and_found_again_under_the_same_unit(
        self, runner: FakeRunner, systemd_dir: Path
    ) -> None:
        scheduler = BackupScheduler(verbose=False, runner=runner)

        unit = scheduler.install_database_timer("postgresql", LONG, "daily")

        assert unit == _name("postgresql", LONG)
        assert (systemd_dir / f"{unit}.timer").is_file()
        assert (systemd_dir / f"{unit}.service").is_file()
        assert runner.ran("systemctl", "enable", "--now", f"{unit}.timer")
        # The service still runs the database by its whole name.
        assert (
            f"db backup-run {LONG} --engine postgresql"
            in (systemd_dir / f"{unit}.service").read_text()
        )
        assert scheduler.remove_database_timer("postgresql", LONG) is True
        assert not (systemd_dir / f"{unit}.timer").exists()
