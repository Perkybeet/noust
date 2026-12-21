# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A restore drill: prove the newest backup of an application comes back, without bringing it back.

A backup nobody has restored is a hope. ``noust backup verify`` proves an
archive is readable and unpackable; a drill goes on to what a bad day needs:

1. the backup's archive is **verified in depth** (checksum, signature, and the
   extractor a restore uses);
2. it is **unpacked** into a scratch directory and looked at (what application
   it holds, how many files);
3. **each database dump it carries is loaded into a temporary database** of the
   engine it came from, looked at, and dropped (the same test ``noust db
   backup-verify --restore-test`` runs, on the dumps inside the application's
   archive). The dump of a database that lives in a **Compose stack's container** is
   loaded into a throwaway container of the image it ran
   (:mod:`noust.managers.stack_drill`), and a **Redis or Valkey snapshot** into a second
   server on a private socket (:mod:`noust.managers.database.redis_drill`);
4. a **dated report** is kept and, when something fails, said.

What a drill never does: touch the application, its databases, its units or its
site, or start a second copy of the application. It says so in its report: the
files are proven to unpack and the data to load, not that a new server would
serve them (``noust restore-server --plan`` rehearses that part).

A drill runs by hand (``noust backup drill DOMAIN``), and a scheduled backup runs
one when the last good drill is older than ``backup.drill_days`` (30 by default; 0
turns it off), after the backup, in the same run. Its reports are rows of
``restore_drills`` (``schema_v14.BACKUPS_SQL``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from noust.core import audit
from noust.core.audit import Actor
from noust.core.config import Config
from noust.core.exceptions import BackupError, DatabaseError, NoustError
from noust.core.logger import Logger
from noust.core.restore_drills import DrillRecords, DrillReport, DrillStep
from noust.core.runner import CommandRunner, get_runner
from noust.core.store import NoustStore, get_store
from noust.core.timeutil import utc_now_iso
from noust.managers import sqlite_files
from noust.managers.backup_manager import BackupManager
from noust.managers.backup_ownership import backup_of, backups_of
from noust.managers.database.redis_drill import redis_restore_test
from noust.managers.stack_databases import StackDatabase
from noust.managers.stack_drill import restore_test_stack_dump

#: How a drill was started.
TRIGGER_MANUAL = "manual"
TRIGGER_SCHEDULE = "schedule"

#: How many days between the drills a schedule runs, when ``backup.drill_days`` is unset.
DEFAULT_DRILL_DAYS = 30

#: Engines whose snapshot replaces the whole instance: it is loaded into a second server.
_UNTESTABLE = frozenset({"redis", "valkey"})


def drill_days(config: Config | None = None) -> int:
    """
    Say how often a scheduled backup is followed by a drill.

    Args:
        config: The configuration; the default one when None.

    Returns:
        ``backup.drill_days`` (30 when unset), held to what a compliance framework asks where
        one does (ENS MEDIA, ISO/IEC 27001, NIS2, the GDPR ask for a month and for it not to be
        turned off): the ``restore_drill_days`` control. 0 for never.
    """
    from noust.core.compliance import resolve

    try:
        days = resolve.value("restore_drill_days", config)
    except (TypeError, ValueError):
        return DEFAULT_DRILL_DAYS
    return 0 if days is None else max(int(days), 0)


def drill_due(
    domain: str, *, store: NoustStore | None = None, config: Config | None = None
) -> bool:
    """
    Tell whether an application is due a drill.

    Args:
        domain: The application.
        store: The store.
        config: The configuration.

    Returns:
        True when drills are on and none passed within ``backup.drill_days``.
    """
    days = drill_days(config)
    if days <= 0:
        return False
    last = DrillRecords(store).last_good(domain)
    if last is None or not last.finished_at:
        return True
    try:
        finished = datetime.fromisoformat(last.finished_at)
    except ValueError:
        return True
    return datetime.now(timezone.utc) - finished > timedelta(days=days)


class RestoreDrill:
    """
    Run restore drills.

    Args:
        backups: The application backup manager.
        logger: Where progress is reported.
        store: The store.
        database_service: Builds the database service a dump is tried through;
            the real one by default.
        actor: Who runs it, for the audit trail.
        runner: Runs the throwaway containers a stack's dumps are tried in.
    """

    def __init__(
        self,
        backups: BackupManager | None = None,
        *,
        logger: Logger | None = None,
        store: NoustStore | None = None,
        database_service: Callable[[], Any] | None = None,
        actor: Actor | None = None,
        runner: CommandRunner | None = None,
    ) -> None:
        self.logger = logger or Logger()
        self.backups = backups or BackupManager()
        self.store = store or get_store()
        self._service = database_service
        self.actor = actor
        self._runner = runner

    def run(
        self,
        domain: str,
        *,
        backup_id: str | None = None,
        trigger: str = TRIGGER_MANUAL,
        on_step: Callable[[str], None] | None = None,
    ) -> DrillReport:
        """
        Rehearse restoring an application's backup, and keep the report.

        Never raises for what it finds: a failed check is the answer. It raises
        only for what makes a drill impossible to record.

        Args:
            domain: The application.
            backup_id: The backup to rehearse; the newest one when None.
            trigger: ``manual`` or ``schedule``.
            on_step: Told what is happening, for a job's progress.

        Returns:
            The report: ``ok`` when everything that was tried passed.
        """
        say = on_step or (lambda text: None)
        report = DrillReport(domain, backup_id, trigger, utc_now_iso("seconds"))
        try:
            self._rehearse(report, say)
        except NoustError as exc:
            report.steps.append(
                DrillStep("drill", False, f"{exc.message}\n{exc.details or ''}".strip())
            )
        report.finished_at = utc_now_iso("seconds")
        DrillRecords(self.store).save(report)
        audit.record(
            "restore_drill.run",
            actor=self.actor,
            target=f"app:{domain}",
            outcome="ok" if report.ok else "failure",
            details={
                "backup": report.backup_id,
                "trigger": trigger,
                "steps": [step.to_dict() for step in report.steps][:12],
            },
        )
        return report

    def _rehearse(self, report: DrillReport, say: Callable[[str], None]) -> None:
        """
        Do the steps, adding what each finds to the report.

        Args:
            report: The report being made.
            say: Reports progress.
        """
        try:
            chosen = (
                backup_of(self.backups, report.domain, report.backup_id)
                if report.backup_id
                else next(iter(backups_of(self.backups, report.domain)), None)
            )
        except BackupError:
            chosen = None
        if chosen is None:
            report.steps.append(
                DrillStep(
                    "backup",
                    False,
                    "There is no backup to rehearse"
                    + (
                        f": {report.backup_id} is not one of {report.domain}'s"
                        if report.backup_id
                        else ""
                    )
                    + ". Take one with: noust backup create "
                    + report.domain,
                )
            )
            return
        report.backup_id = chosen.id
        report.steps.append(DrillStep("backup", True, f"{chosen.id} ({chosen.size_human})"))

        say(f"Verifying {chosen.id}")
        verdict = self.backups.verify(chosen.id, deep=True)
        if not verdict.get("valid"):
            report.steps.append(
                DrillStep("archive", False, "; ".join(verdict.get("errors") or ["not valid"]))
            )
            return
        report.steps.append(
            DrillStep(
                "archive",
                True,
                f"checksum, signature and extraction pass ({verdict.get('file_count', 0)} files)",
            )
        )

        say("Unpacking it")
        with self.backups.unpacked(chosen.id) as unpacked:
            files = sum(1 for path in unpacked.root.rglob("*") if path.is_file())
            report.steps.append(
                DrillStep("unpack", True, f"{files} files unpacked with a restore's own rules")
            )
            self._sqlite(report, unpacked.root, say)
            self._databases(report, unpacked.dumps, unpacked.stack, say)
        report.steps.append(
            DrillStep(
                "application",
                True,
                "The application itself was not started: a drill proves the files unpack and "
                "the data loads. Rehearse a whole server with: noust restore-server --plan",
                skipped=True,
            )
        )

    def _sqlite(self, report: DrillReport, root: Path, say: Callable[[str], None]) -> None:
        """
        Ask SQLite whether each database kept in the unpacked files is sound.

        The files of an application that keeps its data in SQLite (a Vaultwarden, a Memos) are
        its database: a copy SQLite cannot read is a backup that does not bring the data back.
        It adds nothing for an application that keeps none.

        Args:
            report: The report being made.
            root: The unpacked backup.
            say: Reports progress.
        """
        found = sqlite_files.check_tree(root)
        if found:
            say(f"Checking {len(found)} SQLite database(s)")
        for result in found:
            if result.problems:
                detail = "\n".join(result.problems)
            elif not result.complete:
                detail = (
                    f"SQLite found nothing wrong up to where its {result.seconds:g} s ended; "
                    "run 'noust db sqlite check --full' on a restored copy for the whole file"
                )
            else:
                detail = f"SQLite's quick_check passes ({result.seconds:g} s)"
            report.steps.append(DrillStep(f"sqlite/{result.path}", result.ok, detail))

    def _stack(
        self,
        report: DrillReport,
        stack: tuple[tuple[StackDatabase, Path], ...],
        say: Callable[[str], None],
    ) -> None:
        """
        Load each dump of a Compose stack's own databases into a throwaway container.

        The stack's containers are the real ones, so a dump is tried in a container of the
        image it was taken from, on no network, and that container is removed
        (:mod:`noust.managers.stack_drill`).

        Args:
            report: The report being made.
            stack: Each database and the file holding its dump.
            say: Reports progress.
        """
        runner = self._runner or get_runner()
        for database, path in stack:
            say(f"Loading {database.label} into a throwaway container")
            outcome = restore_test_stack_dump(runner, database, path)
            report.steps.append(
                DrillStep(
                    f"stack/{database.service}", outcome.ok, outcome.detail, skipped=outcome.skipped
                )
            )

    def _databases(
        self,
        report: DrillReport,
        dumps: tuple[tuple[str, str, Any], ...],
        stack: tuple[tuple[StackDatabase, Path], ...],
        say: Callable[[str], None],
    ) -> None:
        """
        Load each database dump into a temporary database.

        Args:
            report: The report being made.
            dumps: ``(engine, database, file)`` for each dump the backup carries.
            stack: Each dump of a Compose stack's own databases, with its database.
            say: Reports progress.
        """
        from noust.managers.database.backup_verify import restore_test

        self._stack(report, stack, say)
        if not dumps:
            return
        service = self._database_service()
        for engine, database, path in dumps:
            label = f"{engine}/{database}"
            say(f"Loading {label} into a temporary database")
            try:
                manager = service.running(engine)
            except NoustError as exc:
                report.steps.append(
                    DrillStep(label, False, f"{exc.message} {exc.details or ''}".strip())
                )
                continue
            if manager.engine_type in _UNTESTABLE:
                # A snapshot replaces every key of its instance: it is loaded into a second
                # server of its own, never into the real one.
                programs = getattr(manager, "snapshot_programs", None)
                server, client = programs() if programs else ("redis-server", "redis-cli")
                loaded = redis_restore_test(
                    self._runner or get_runner(), path, server=server, client=client
                )
                report.steps.append(
                    DrillStep(label, loaded.ok, loaded.detail, skipped=loaded.skipped)
                )
                continue
            try:
                outcome = restore_test(manager, path)
            except (DatabaseError, OSError) as exc:
                report.steps.append(DrillStep(label, False, str(exc)))
                continue
            report.steps.append(DrillStep(label, outcome.ok, outcome.detail))

    def _database_service(self) -> Any:
        """
        Build the database service dumps are tried through.

        Returns:
            The service.
        """
        if self._service is not None:
            return self._service()
        from noust.managers.database.service import DatabaseService

        return DatabaseService(logger=self.logger)
