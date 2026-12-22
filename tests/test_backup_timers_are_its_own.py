# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The timer of an application's backups is never the timer of something else.

Every backup timer is ``noust-backup-`` and a name: an application's, ``vol-`` and an application's,
``db-`` and a database's, ``self``, ``sweep``. So the application ``vol-shop.example.com`` has the timer
of the data of ``shop.example.com``. The scheduler looks at whose the timer is before it writes or
removes one, and an application at ``db.example.com`` is as good as any other.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from noust.core.exceptions import BackupError
from noust.core.runner import FakeRunner
from noust.core.store import App, BackupScheduleRecord, NoustStore, get_store
from noust.core.utils import domain_to_app_name
from noust.managers.backup_scheduler import BackupSchedule, BackupScheduler
from tests.support.teams_support import build_world

DATA, CALLED_ALIKE = "shop.example.com", "vol-shop.example.com"
UNIT = "noust-backup-vol-shop-example-com"


@pytest.fixture(autouse=True)
def _reset_store() -> Iterator[None]:
    NoustStore.reset_instance()
    yield
    NoustStore.reset_instance()


def app(domain: str) -> App:
    return get_store().create_app(App(domain=domain, app_type="nodejs", app_path="/srv/x"))


def daily(domain: str) -> BackupSchedule:
    return BackupSchedule(domain=domain, app_name=domain_to_app_name(domain), schedule="daily")


def on_disk(directory: Path, unit: str = UNIT) -> tuple[str, str]:
    return tuple(  # type: ignore[return-value]
        (directory / f"{unit}.{kind}").read_text() for kind in ("timer", "service")
    )


def stopped(runner: FakeRunner, unit: str = UNIT) -> bool:
    return any(
        call[1:2] in (("stop",), ("disable",)) and call[-1] == f"{unit}.timer"
        for call in runner.calls
    )


def test_an_application_does_not_overwrite_the_timer_of_anothers_data(
    scheduler: BackupScheduler, systemd_dir: Path
) -> None:
    app(DATA)
    app(CALLED_ALIKE)
    scheduler.install_volume_timer(DATA, "daily")
    before = on_disk(systemd_dir)

    with pytest.raises(BackupError) as refused:
        scheduler.create_schedule(daily(CALLED_ALIKE))

    assert refused.value.coded is not None
    assert refused.value.coded.code == "backup_scheduler.timer_is_anothers"
    assert DATA not in str(refused.value).replace(CALLED_ALIKE, "")
    assert on_disk(systemd_dir) == before
    assert get_store().get_backup_schedule(CALLED_ALIKE) is None


def test_nor_does_it_remove_it(
    scheduler: BackupScheduler, systemd_dir: Path, runner: FakeRunner
) -> None:
    app(DATA)
    app(CALLED_ALIKE)
    scheduler.install_volume_timer(DATA, "daily")
    get_store().save_backup_schedule(
        BackupScheduleRecord(app_domain=CALLED_ALIKE, schedule="daily")
    )
    before = on_disk(systemd_dir)
    runner.calls.clear()

    assert scheduler.get_schedule(CALLED_ALIKE) is None
    scheduler.remove_schedule(CALLED_ALIKE)

    assert on_disk(systemd_dir) == before
    assert not stopped(runner)
    assert get_store().get_backup_schedule(CALLED_ALIKE) is None


def test_the_name_is_kept_for_the_data_before_its_timer_is_there(
    scheduler: BackupScheduler, systemd_dir: Path
) -> None:
    app(DATA)
    app(CALLED_ALIKE)

    with pytest.raises(BackupError):
        scheduler.create_schedule(daily(CALLED_ALIKE))
    scheduler.install_volume_timer(DATA, "daily")

    assert f"timer for {DATA}\n" in on_disk(systemd_dir)[0]


def test_the_data_of_two_applications_called_alike_have_one_timer_and_it_is_the_firsts(
    scheduler: BackupScheduler, systemd_dir: Path, runner: FakeRunner
) -> None:
    scheduler.install_volume_timer(DATA, "daily")
    before = on_disk(systemd_dir)
    runner.calls.clear()

    with pytest.raises(BackupError):
        scheduler.install_volume_timer("shop-example.com", "daily")
    assert scheduler.remove_volume_timer("shop-example.com") is False

    assert on_disk(systemd_dir) == before
    assert not stopped(runner)


@pytest.mark.parametrize("domain", ["db.example.com", "vol.example.com", "self.example.com"])
def test_a_domain_that_only_begins_like_a_timer_is_scheduled_changed_and_unscheduled(
    scheduler: BackupScheduler, systemd_dir: Path, domain: str
) -> None:
    app(domain)
    app(DATA)
    unit = f"noust-backup-{domain.replace('.', '-')}"

    scheduler.create_schedule(daily(domain))
    scheduler.create_schedule(replace(daily(domain), schedule="weekly"))

    assert f"timer for {domain}\n" in on_disk(systemd_dir, unit)[0]
    scheduler.remove_schedule(domain)
    assert not (systemd_dir / f"{unit}.timer").exists()


def test_a_timer_it_has_already_is_changed_even_if_the_name_is_disputed(
    scheduler: BackupScheduler, systemd_dir: Path
) -> None:
    app(CALLED_ALIKE)
    scheduler.create_schedule(daily(CALLED_ALIKE))
    app(DATA)

    scheduler.create_schedule(replace(daily(CALLED_ALIKE), schedule="weekly"))

    assert f"timer for {CALLED_ALIKE}\n" in on_disk(systemd_dir)[0]


def test_over_the_api_another_teams_timer_is_not_there_to_delete(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scheduler: BackupScheduler,
    systemd_dir: Path,
    runner: FakeRunner,
) -> None:
    world = build_world(tmp_path, monkeypatch)
    for domain, team in ((DATA, "acme"), (CALLED_ALIKE, "globex")):
        target = world.targets[team]
        world.store.create_app(
            App(
                domain=domain,
                app_type="nodejs",
                app_path=f"/srv/{team}",
                project_id=target.project_id,
                environment_id=target.environment_id,
            )
        )
    scheduler.install_volume_timer(DATA, "daily")
    before = on_disk(systemd_dir)

    answer = world.client.delete(f"/api/backup-schedules/{CALLED_ALIKE}", headers=world.as_("bob"))

    assert answer.status_code == 404
    assert on_disk(systemd_dir) == before


def test_a_timer_whose_description_somebody_rewrote_is_still_its_applications(
    scheduler: BackupScheduler, systemd_dir: Path
) -> None:
    app(DATA)
    scheduler.create_schedule(daily(DATA))
    timer = systemd_dir / "noust-backup-shop-example-com.timer"
    timer.write_text("[Unit]\nDescription=The nightly copy\n[Timer]\n")

    scheduler.create_schedule(replace(daily(DATA), schedule="weekly"))
    timer.write_text("[Unit]\nDescription=The nightly copy\n[Timer]\n")
    scheduler.remove_schedule(DATA)

    assert not timer.exists()
