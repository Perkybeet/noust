# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Backup scheduler for Noust.

Creates and manages systemd timers for automated application backups.

There used to be two renderers here: the Jinja one, which goes through the
escaped templates, and an f-string fallback twenty lines below it that
interpolated the domain and the calendar expression verbatim. A domain
containing a newline turned the second one into arbitrary directives in a
root-owned unit file, which is the exact injection the templates were fixed for.
Only the Jinja renderer survives, and the values it receives are validated
before they reach it.

Unit files are written and removed through :mod:`noust.core.fs`, for the same
reason systemctl goes through the runner: ``noust --dry-run backup schedule
delete`` used to unlink two root-owned unit files while announcing that it would
change nothing.
"""

from __future__ import annotations

import functools
import hashlib
import logging
import re
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jinja2 import TemplateError

from noust.central import require_server_role
from noust.core import paths
from noust.core.applock import AppBusyError
from noust.core.audit import record as audit_record
from noust.core.calendar_expr import SCHEDULE_ALIASES
from noust.core.config import SYSTEMD_DIR as _SYSTEMD_DIR
from noust.core.config import Config
from noust.core.exceptions import BackupError, NoustError, ValidationError
from noust.core.fs import FileSystem, get_fs
from noust.core.logger import Logger
from noust.core.notifications.composers import (
    compose_backup_completed,
    compose_backup_failed,
    compose_backup_schedule_missing,
    compose_drill_failed,
    compose_drill_passed,
)
from noust.core.notifications.context import NotificationContext
from noust.core.notifications.model import Notification
from noust.core.notifier import Notifier
from noust.core.runner import CommandRunner, get_runner
from noust.core.server_text import say
from noust.core.store import BackupScheduleRecord, get_store
from noust.core.templates import text_environment
from noust.core.utils import domain_to_app_name, find_noust_executable
from noust.managers.backup_destinations import BackupDestinationManager
from noust.managers.backup_failures import record_failure
from noust.managers.backup_manager import SCHEDULED_TAG, BackupManager, BackupMetadata
from noust.managers.backup_priority import current_priority, with_priority
from noust.managers.backup_sending import Sender
from noust.managers.backup_timer_options import TimerOptions, TimerOptionsStore, with_options
from noust.managers.database.scope import ALL_DATABASES, timer_label
from noust.managers.supervision import keeps_alive_with_docker
from noust.validators.domain import validate_domain
from noust.validators.names import (
    MAX_SERVICE_NAME_LENGTH,
    resolve_within,
    validate_app_name,
    validate_service_name,
)

#: Deadline for a systemctl verb. Nothing here talks to the network.
_SYSTEMCTL_TIMEOUT = 60

#: How long a scheduled backup waits for a deploy, update or restore holding
#: the application's lock before giving up, and how often it looks again. A
#: nightly backup that collides with a deploy should be late, not lost.
_LOCK_WAIT_SECONDS = 1800
_LOCK_RETRY_SECONDS = 30

#: What only a service unit rewritten for 2.2 runs. A unit without it still
#: runs the 2.1 ``backup create`` line and is rewritten on the next listing.
_RUN_SCHEDULE_COMMAND = "backup run-schedule"

#: Unit files are world readable and root writable, like every other unit.
_UNIT_MODE = 0o644

#: Longest calendar expression Noust accepts. systemd's own parser is stricter
#: still; this only bounds what reaches it.
_MAX_CALENDAR_LENGTH = 128

#: Characters a systemd calendar expression is built from. Anything else -
#: newlines above all - would let a schedule append a directive to the unit.
_CALENDAR_ALPHABET = set("0123456789*-/,:. ")

#: How a timer unit's description names the application it backs up. The
#: description is rendered by this module's own template, so reading the
#: domain back out of it is reading this module's own writing.
_DESCRIPTION_PREFIX = "Noust backup timer for "

#: How a database policy's timer names itself. It is a different description
#: from an application's so :meth:`BackupScheduler.list_schedules` can tell them
#: apart by what the unit says, not by a guess on its name: an application
#: called ``db-postgresql-shop`` would otherwise be taken for a database.
_DATABASE_DESCRIPTION_PREFIX = "Noust database backup timer for "

#: The same for the timers of an application's data (``noust backup volumes``) and
#: of Noust's own state (``noust self-backup``): neither is an application's
#: schedule, so :meth:`BackupScheduler.list_schedules` neither shows nor adopts them.
_VOLUME_DESCRIPTION_PREFIX = "Noust volume backup timer for "
_SELF_DESCRIPTION_PREFIX = "Noust self-backup timer for "

#: The timer that sends an engine's archived write-ahead log to its destinations and takes its
#: base backups (``noust db pitr``).
_PITR_DESCRIPTION_PREFIX = "Noust point-in-time recovery timer for "

#: The timer of the retention sweep (:mod:`noust.managers.backup_sweep`), which every backup
#: policy's timer brings along: it prunes what a run that failed or a timer that stopped did not.
_SWEEP_DESCRIPTION_PREFIX = "Noust backup sweep timer for "

#: When it runs: after the nightly backups, before the day.
SWEEP_CALENDAR = "*-*-* 04:30:00"

#: The timer that sends again the copies that were made and could not be sent
#: (:mod:`noust.managers.backup_resend`). The first copy that is owed brings it along.
_RESEND_DESCRIPTION_PREFIX = "Noust backup resend timer for "

#: How often it looks: every five minutes. What is owed is tried a quarter of an hour, an hour and four hours
#: after it failed, so the look has to be finer than the shortest wait; a look with nothing due is one query.
RESEND_CALENDAR = "*-*-* *:0/5:00"

#: How often it runs: the log is sent as it is archived, a minute behind at the most per run.
PITR_CALENDAR = "*-*-* *:0/5:00"

#: The unit of Noust's own state backup. An application's units are named after
#: its domain, which always has a dot and so a dash: this name has none.
SELF_BACKUP_UNIT = f"{paths.BACKUP_UNIT_PREFIX}self"

#: The unit of the retention sweep, named like Noust's own state's: no application has it.
SWEEP_UNIT = f"{paths.BACKUP_UNIT_PREFIX}sweep"

#: The unit of the resend, named the same way.
RESEND_UNIT = f"{paths.BACKUP_UNIT_PREFIX}resend"

#: The ``OnCalendar`` expression inside systemd's ``TimersCalendar`` property,
#: which prints as ``{ OnCalendar=*-*-* 02:00:00 ; next_elapse=... }``.
_ON_CALENDAR = re.compile(r"OnCalendar=([^;}]+)")


def validate_calendar(schedule: str) -> str:
    """
    Expand a schedule alias and refuse anything a unit file must not contain.

    This is the single definition of what Noust will write after ``OnCalendar=``
    in a root-owned unit: :meth:`BackupScheduler._validate` and the web API's
    request model both call it, so the panel cannot accept an expression the
    scheduler would refuse.

    Args:
        schedule: Alias from :data:`SCHEDULE_ALIASES` or a systemd calendar
            expression.

    Returns:
        The expansion of the alias, or the expression itself.

    Raises:
        BackupError: If the expression is empty, too long, or contains a
            character that could become a systemd directive.
    """
    calendar = SCHEDULE_ALIASES.get(schedule, schedule)
    if not calendar or len(calendar) > _MAX_CALENDAR_LENGTH:
        raise BackupError.from_text(
            say("backup_scheduler.backup_schedule_empty_too", items=", ".join(SCHEDULE_ALIASES))
        )
    # Weekday prefixes such as "Mon" are the only letters a calendar
    # expression needs, so letters are allowed but nothing else is.
    if any(not (char.isalpha() or char in _CALENDAR_ALPHABET) for char in calendar):
        raise BackupError.from_text(
            say("backup_scheduler.invalid_backup_schedule", calendar=f"{calendar!r}")
        )
    return calendar


@dataclass
class BackupSchedule:
    """
    Configuration for a scheduled backup.

    Attributes:
        domain: Domain of the application to back up.
        app_name: Application name, used to build the unit names.
        schedule: Alias from :data:`SCHEDULE_ALIASES` or a systemd calendar
            expression.
        include_databases: Ask the scheduled run for database dumps.
        retention_count: Backups this schedule made to keep. None keeps the
            2.1 behaviour: ``backup.max_per_app`` over every backup of the
            application.
        retention_days: Maximum age, in days, of a backup this schedule made;
            None for no age limit.
        retention_bytes: The most the backups this schedule made may weigh together;
            None for no limit by size.
        remote_only: Delete each scheduled backup from this server once every
            destination holds it and its upload was checked (a small disk). It
            needs a destination: there would be nowhere to keep the backup.
        tags: Tags attached to the backups this schedule creates.
        options: The time limit and time zone of the timer
            (:class:`~noust.managers.backup_timer_options.TimerOptions`).
        destinations: Remote copies to push each scheduled backup to, as
            ``{"name", "retention_count", "retention_days", "retention_gb"}`` per destination
            - the same shape :attr:`noust.core.store.BackupScheduleRecord.destinations`
            stores.
    """

    domain: str
    app_name: str
    schedule: str
    include_databases: bool = True
    retention_count: int | None = 7
    retention_days: int | None = 30
    retention_bytes: int | None = None
    remote_only: bool = False
    tags: list[str] = field(default_factory=lambda: [SCHEDULED_TAG, "auto"])
    destinations: list[dict[str, Any]] = field(default_factory=list)
    options: TimerOptions = field(default_factory=TimerOptions)

    @property
    def on_calendar(self) -> str:
        """
        Return the schedule as a systemd ``OnCalendar`` expression.

        Returns:
            The expansion of the alias, or the expression itself.
        """
        return SCHEDULE_ALIASES.get(self.schedule, self.schedule)

    @property
    def timer_name(self) -> str:
        """
        Return the systemd timer unit name.

        Returns:
            The unit name without its ``.timer`` suffix.
        """
        return f"{paths.BACKUP_UNIT_PREFIX}{self.app_name}"

    @property
    def service_name(self) -> str:
        """
        Return the systemd service unit name.

        Returns:
            The unit name without its ``.service`` suffix.
        """
        return f"{paths.BACKUP_UNIT_PREFIX}{self.app_name}"


class BackupScheduler:
    """
    Manager for scheduled backups using systemd timers.

    Creates timer/service unit pairs that trigger ``noust backup create`` on a
    configurable schedule. Noust requires root, so unit files are written
    directly and systemctl is invoked without sudo.
    """

    SYSTEMD_DIR = _SYSTEMD_DIR

    def __init__(
        self,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
    ) -> None:
        """
        Initialize the scheduler.

        Args:
            verbose: Enable verbose logging.
            runner: Command runner used for systemctl. Defaults to the
                process-wide runner.
            fs: Filesystem used to write and remove unit files. Defaults to the
                process-wide one, so ``--dry-run`` reaches the unit files too.
        """
        self.verbose = verbose
        self.logger = Logger(verbose=verbose)
        self._runner = runner
        self._fs = fs
        # Systemd units are not markup; the templates escape what matters through _escape.j2.
        self.jinja_env = text_environment("templates/systemd")

    @property
    def runner(self) -> CommandRunner:
        """
        Return the command runner used for every external command.

        Returns:
            The injected runner, or the process-wide one.
        """
        return self._runner or get_runner()

    @property
    def fs(self) -> FileSystem:
        """
        Return the filesystem used for every unit file this scheduler owns.

        Returns:
            The injected filesystem, or the process-wide one.
        """
        return self._fs or get_fs()

    @property
    def options(self) -> TimerOptionsStore:
        """
        Returns:
            The time limit and time zone of every timer.
        """
        return TimerOptionsStore(get_store())

    def _systemctl(self, *args: str) -> Any:
        """
        Run a systemctl verb through the shared runner.

        Args:
            args: Arguments after the ``systemctl`` program name.

        Returns:
            The command outcome.
        """
        return self.runner.run(["systemctl", *args], timeout=_SYSTEMCTL_TIMEOUT)

    def _validate(self, schedule: BackupSchedule) -> tuple[str, str, str]:
        """
        Check every value that is about to be written into a unit file.

        Args:
            schedule: The schedule to validate.

        Returns:
            The normalised domain, application name and calendar expression.

        Raises:
            BackupError: If the domain, the application name or the calendar
                expression is not something Noust is willing to write into a
                root-owned unit file.
        """
        try:
            domain = validate_domain(schedule.domain)
            app_name = validate_app_name(schedule.app_name or domain_to_app_name(domain))
            validate_service_name(f"{paths.BACKUP_UNIT_PREFIX}{app_name}")
        except NoustError as exc:
            raise BackupError.from_text(
                say("backup_scheduler.schedule_backup_application", exc=str(exc))
            ) from exc

        return domain, app_name, validate_calendar(schedule.schedule)

    def _unit_path(self, unit_name: str) -> Path:
        """
        Resolve a unit file name inside the systemd directory.

        Args:
            unit_name: File name including its suffix.

        Returns:
            The path to write, guaranteed to stay under
            :attr:`SYSTEMD_DIR`.

        Raises:
            SecurityError: If the name escapes the systemd directory.
        """
        return resolve_within(self.SYSTEMD_DIR, unit_name)

    @staticmethod
    def _is_backup_unit(path: Path, suffix: str) -> bool:
        """
        Args:
            path: A unit file.
            suffix: ``.service`` or ``.timer``.

        Returns:
            Whether it is one of the units a backup schedule is made of (an application's, a
            database's, a volume's, the self-backup's, the sweep's or the point-in-time upkeep).
        """
        return path.suffix == suffix and path.name.startswith(
            (paths.BACKUP_UNIT_PREFIX, paths.LEGACY_BACKUP_UNIT_PREFIX)
        )

    def _decorate(self, path: Path, content: str) -> str:
        """
        Give a unit what every backup unit has beyond its template.

        The service a backup runs in gets the priority the configuration asks for
        (:mod:`noust.managers.backup_priority`) and its time limit; its timer gets its time zone
        (:mod:`noust.managers.backup_timer_options`).

        Args:
            path: The unit file.
            content: The unit's text.

        Returns:
            The text to write.
        """
        if self._is_backup_unit(path, ".service"):
            return with_options(
                with_priority(content, current_priority()),
                self.options.get(path.stem),
                kind="service",
            )
        if self._is_backup_unit(path, ".timer"):
            return with_options(content, self.options.get(path.stem), kind="timer")
        return content

    def _write_unit(self, path: Path, content: str) -> None:
        """
        Write a unit file as root.

        The service a backup runs in is written at the priority the configuration asks for
        (:mod:`noust.managers.backup_priority`); this is the one place, so no unit is missed.

        Args:
            path: Destination unit file.
            content: Rendered unit content.

        Raises:
            BackupError: If the file cannot be written.
        """
        content = self._decorate(path, content)
        try:
            self.fs.write_text(path, content, mode=_UNIT_MODE)
        except OSError as exc:
            raise BackupError.from_text(
                say("backup_scheduler.failed_write_unit_file", exc=str(exc), path=str(path))
            ) from exc

    def create_schedule(self, schedule: BackupSchedule) -> bool:
        """
        Create or replace a backup schedule: its timer, service and store row.

        Scheduling the same domain again rewrites all three, which is also
        how a schedule is changed - there is one code path for "create" and
        "update", the same way :meth:`~noust.core.store.NoustStore.save_backup_schedule`
        is itself an upsert.

        Args:
            schedule: Backup schedule configuration.

        Returns:
            True if the schedule was created.

        Raises:
            BackupError: If a value is unusable, the timer's name is another's,
                a unit cannot be written or the timer cannot be enabled.
        """
        require_server_role("application_backups")
        domain, app_name, calendar = self._validate(schedule)
        if schedule.remote_only and not schedule.destinations:
            raise ValidationError.from_text(
                say("backup_scheduler.schedule_keeps_nothing_server"), field="remote_only"
            )
        checked = BackupSchedule(
            domain=domain,
            app_name=app_name,
            schedule=calendar,
            options=schedule.options,
            include_databases=schedule.include_databases,
            retention_count=schedule.retention_count,
            retention_days=schedule.retention_days,
            retention_bytes=schedule.retention_bytes,
            remote_only=schedule.remote_only,
            tags=list(schedule.tags),
            destinations=list(schedule.destinations),
        )

        self._require_own_timer(checked)
        if self._timers():
            self._install_timer(checked)

        # The timer's service now runs `noust backup run-schedule DOMAIN`,
        # which reads everything - include_databases, retention, destinations
        # - from this row; the unit file itself carries none of it.
        get_store().save_backup_schedule(
            BackupScheduleRecord(
                app_domain=domain,
                schedule=calendar,
                include_databases=checked.include_databases,
                retention_count=checked.retention_count,
                retention_days=checked.retention_days,
                retention_bytes=checked.retention_bytes,
                remote_only=checked.remote_only,
                destinations=checked.destinations,
            )
        )

        self.logger.info(f"Created backup schedule: {checked.timer_name}")
        self.logger.info(f"  Schedule: {checked.on_calendar}")
        self._ensure_sweep_timer()
        return True

    def _is_app_timer(self, domain: str, timer_name: str) -> bool:
        """
        Tell an application's own timer from any other of the same name.

        ``noust-backup-vol-shop-example-com`` is the application ``vol-shop.example.com``'s and the
        data of ``shop.example.com``'s: the timer's description says which it is.

        Args:
            domain: The application's domain.
            timer_name: What its timer is called.

        Returns:
            True when there is no timer of that name, or it backs up this application. One whose
            description somebody rewrote is the application's unless the name is another timer's.
        """
        path = self._unit_path(f"{timer_name}.timer")
        if self._is_ours(path, f" timer for {domain.strip().lower()}\n"):
            return True
        return self._is_ours(path, "") and not (
            self._is_ours(path, " timer for ") or timer_name in self._names_of_others(domain)
        )

    def _names_of_others(self, domain: str) -> set[str]:
        """
        Args:
            domain: An application.

        Returns:
            The timers of what is not that application, there or not yet: the data of the others,
            the databases and what is the server's.
        """
        store = get_store()
        names = {SELF_BACKUP_UNIT, SWEEP_UNIT, RESEND_UNIT, self.pitr_timer_name("postgresql")}
        names |= {
            self.volume_timer_name(app.domain) for app in store.list_apps() if app.domain != domain
        }
        return names | {
            self.database_timer_name(db.engine, db.name) for db in store.list_databases()
        }

    def _require_own_timer(self, schedule: BackupSchedule) -> None:
        """
        Refuse to schedule an application under a name that is another timer's, there or not yet.

        Args:
            schedule: The validated schedule.

        Raises:
            BackupError: The timer there is another's, or the name is the one that the data of another
                application, a database or something of the server's would have. A timer the
                application has already is changed as before.
        """
        name = schedule.timer_name
        if self._timers() and self._unit_path(f"{name}.timer").is_file():
            own = self._is_app_timer(schedule.domain, name)
        else:
            own = name not in self._names_of_others(schedule.domain)
        if not own:
            raise BackupError.from_text(
                say("backup_scheduler.timer_is_anothers", name=name, domain=schedule.domain)
            )

    def _timers(self) -> bool:
        """
        Returns:
            Whether systemd keeps this machine's timers. Where it does not (the central of a NAS) the
            rows of the store are the schedule and the central's own scheduler runs them
            (:mod:`noust.central.scheduler`): nothing is written for systemd.
        """
        return not keeps_alive_with_docker()

    def _install_timer(self, checked: BackupSchedule) -> None:
        """
        Write and enable the timer and the service of an application's backup schedule.

        Args:
            checked: The validated schedule.

        Raises:
            BackupError: A unit cannot be written or the timer cannot be enabled.
        """
        timer_path = self._unit_path(f"{checked.timer_name}.timer")
        service_path = self._unit_path(f"{checked.service_name}.service")

        self.options.set(checked.timer_name, checked.options)
        self._write_unit(timer_path, self.render_timer(checked))
        self._write_unit(service_path, self.render_service(checked))

        self._systemctl("daemon-reload")

        result = self._systemctl("enable", "--now", f"{checked.timer_name}.timer")
        if not result.success:
            raise BackupError.from_text(
                say(
                    "backup_scheduler.failed_enable_timer_timer",
                    timer_name=str(checked.timer_name),
                    value=str(
                        result.stderr.strip() or "Check 'systemctl status' for details." or ""
                    ),
                )
            )

    def remove_schedule(self, domain: str) -> bool:
        """
        Remove a backup schedule.

        Args:
            domain: Application domain.

        Returns:
            True if the schedule was removed.

        Raises:
            BackupError: If the domain does not yield a usable unit name, so a
                crafted domain cannot make this delete an unrelated unit.
        """
        validated_domain, app_name, _ = self._validate(
            BackupSchedule(domain=domain, app_name=domain_to_app_name(domain), schedule="daily")
        )
        timer_name = f"{paths.BACKUP_UNIT_PREFIX}{app_name}"

        if not self._is_app_timer(validated_domain, timer_name):
            # Only the row is this application's: the units of that name back up something else.
            get_store().delete_backup_schedule(validated_domain)
            return True
        if self._timers():
            self._systemctl("stop", f"{timer_name}.timer")
            self._systemctl("disable", f"{timer_name}.timer")

            for suffix in (".timer", ".service"):
                path = self._unit_path(f"{timer_name}{suffix}")
                try:
                    self.fs.remove(path)
                except OSError as exc:
                    self.logger.warning(f"Could not remove {path}: {exc}")

            self._systemctl("daemon-reload")
        get_store().delete_backup_schedule(validated_domain)
        self.options.delete(timer_name)

        self.logger.info(f"Removed backup schedule: {timer_name}")
        return True

    def list_schedules(self) -> list[dict[str, str]]:
        """
        List all Noust backup schedules, adopting any that predate schema v10.

        ``list-timers`` only finds the units; every value comes from
        ``systemctl show``, whose ``Property=value`` lines are a stable
        contract. The human columns of ``list-timers`` are not: they shift
        with locale and systemd version, and splitting them on whitespace is
        how the next run used to be reported as the word "Sat".

        A timer with no matching store row - one created before 2.2, or by a
        server restored from an old backup - is adopted here: a row is
        created from what systemd itself reports, with no retention of its
        own (``backup.max_per_app``, as 2.1 applied) and no destinations,
        and its service unit rewritten to run ``noust backup run-schedule
        DOMAIN`` instead of the ``backup create`` line it used to carry. A
        timer whose domain could not be read from its own description is
        left exactly as it is: it keeps running its 2.1 command, and a row
        filed under a guessed domain would make every backup it takes lose
        the application's databases.

        Returns:
            One dictionary per timer: ``timer`` and ``app_name`` from the unit
            name, ``domain`` read back from the unit's own description,
            ``next_run`` and ``last_run`` as systemd prints them (``pending``
            and ``never`` when it prints nothing), ``schedule`` (the raw
            ``TimersCalendar`` property) and ``on_calendar`` (the expression
            inside it) when the unit can be inspected, ``retention_count``
            / ``retention_days`` from the store row (empty string when unset),
            and ``include_databases`` (``"true"``/``"false"``) from it too.
        """
        if not self._timers():
            from noust.central.scheduler import listing

            return listing()
        result = self._systemctl(
            "list-timers",
            "--no-legend",
            "--no-pager",
            f"{paths.BACKUP_UNIT_PREFIX}*",
        )

        schedules: list[dict[str, str]] = []
        if not result.success:
            return schedules

        for line in result.stdout.strip().splitlines():
            # The columns vary; the one fact safely in the line is the unit
            # name, so it is found by its suffix rather than by position.
            unit = next((part for part in line.split() if part.endswith(".timer")), None)
            if unit is None:
                continue

            timer_name = unit[: -len(".timer")]
            app_name = timer_name.removeprefix(paths.BACKUP_UNIT_PREFIX)
            schedule_info: dict[str, str] = {
                "timer": timer_name,
                "app_name": app_name,
                "domain": app_name,
                "next_run": "pending",
                "last_run": "never",
            }

            domain_read = False
            detail = self._systemctl(
                "show",
                unit,
                "--property=Description,TimersCalendar,LastTriggerUSec,NextElapseUSecRealtime",
            )
            if detail.success:
                properties: dict[str, str] = {}
                for prop_line in detail.stdout.splitlines():
                    key, separator, value = prop_line.partition("=")
                    if separator:
                        properties[key] = value.strip()

                calendar = properties.get("TimersCalendar", "")
                if calendar:
                    schedule_info["schedule"] = calendar
                    match = _ON_CALENDAR.search(calendar)
                    if match:
                        schedule_info["on_calendar"] = match.group(1).strip()

                description = properties.get("Description", "")
                if description.startswith(
                    (
                        _DATABASE_DESCRIPTION_PREFIX,
                        _VOLUME_DESCRIPTION_PREFIX,
                        _SELF_DESCRIPTION_PREFIX,
                        _PITR_DESCRIPTION_PREFIX,
                        _SWEEP_DESCRIPTION_PREFIX,
                        _RESEND_DESCRIPTION_PREFIX,
                    )
                ):
                    # A database's, a volume policy's or Noust's own timer (see
                    # install_database_timer, install_volume_timer): their own
                    # listings show them, not this one.
                    continue
                if description.startswith(_DESCRIPTION_PREFIX):
                    schedule_info["domain"] = description[len(_DESCRIPTION_PREFIX) :]
                    domain_read = True

                next_run = properties.get("NextElapseUSecRealtime", "")
                if next_run and next_run != "n/a":
                    schedule_info["next_run"] = next_run
                last_run = properties.get("LastTriggerUSec", "")
                if last_run and last_run != "n/a":
                    schedule_info["last_run"] = last_run

            if not domain_read:
                self.logger.warning(
                    f"Could not read the domain of {unit} from systemd; it was left as it is "
                    "and keeps running its own command. List the schedules again once "
                    f"'systemctl show {unit}' answers."
                )
                schedules.append(schedule_info)
                continue

            self._adopt(schedule_info)
            record = get_store().get_backup_schedule(schedule_info["domain"])
            if record is not None:
                schedule_info["retention_count"] = (
                    str(record.retention_count) if record.retention_count is not None else ""
                )
                schedule_info["retention_days"] = (
                    str(record.retention_days) if record.retention_days is not None else ""
                )
                schedule_info["retention_gb"] = (
                    f"{record.retention_bytes / 1024**3:g}"
                    if record.retention_bytes is not None
                    else ""
                )
                schedule_info["include_databases"] = "true" if record.include_databases else "false"
                schedule_info["remote_only"] = "true" if record.remote_only else "false"
                options = self.options.get(timer_name)
                if options.max_runtime_seconds:
                    schedule_info["max_runtime_seconds"] = str(options.max_runtime_seconds)
                if options.timezone:
                    schedule_info["timezone"] = options.timezone

            schedules.append(schedule_info)

        return schedules

    def _adopt(self, schedule_info: dict[str, str]) -> None:
        """
        Give a legacy timer a store row and rewrite it to call run-schedule.

        The row is created once per domain: a schedule the store already
        knows about keeps its retention and destinations exactly as they are.
        The service unit is checked every time, so a rewrite that failed
        (a read-only ``/etc``, a full disk) is retried on the next listing
        instead of leaving the timer on its 2.1 command for good.

        Args:
            schedule_info: One entry as :meth:`list_schedules` builds it, with
                ``domain`` read from the unit and ``app_name`` resolved.
        """
        store = get_store()
        domain = schedule_info["domain"]
        if store.get_backup_schedule(domain) is None:
            on_calendar = schedule_info.get("on_calendar") or "daily"
            store.save_backup_schedule(
                BackupScheduleRecord(
                    app_domain=domain,
                    schedule=on_calendar,
                    include_databases=True,
                    retention_count=None,
                    retention_days=None,
                    destinations=[],
                )
            )

        try:
            service_path = self._unit_path(f"{schedule_info['timer']}.service")
            if not service_path.is_file():
                return
            if _RUN_SCHEDULE_COMMAND in service_path.read_text(encoding="utf-8"):
                return
            content = self.render_service(
                BackupSchedule(domain=domain, app_name=schedule_info["app_name"], schedule="daily")
            )
            self._write_unit(service_path, content)
            self._systemctl("daemon-reload")
        except (BackupError, OSError) as exc:
            self.logger.warning(
                f"Could not rewrite the service unit of the backup schedule for {domain} to "
                f"run-schedule: {exc}. It keeps running its 2.1 command (a backup with "
                "backup.max_per_app rotation and no destinations); listing the schedules "
                "again retries the rewrite."
            )

    def get_schedule(self, domain: str) -> BackupSchedule | None:
        """
        Get the schedule for a specific domain.

        Args:
            domain: Application domain.

        Returns:
            The schedule, merging the store row (retention, destinations)
            when one exists, or None when no timer is enabled for the domain.
            Retention the row does not set stays None.
        """
        app_name = domain_to_app_name(domain)
        timer_name = f"{paths.BACKUP_UNIT_PREFIX}{app_name}"

        record = get_store().get_backup_schedule(domain)
        if self._timers() and not (
            self._is_app_timer(domain, timer_name)
            and self._systemctl("is-enabled", f"{timer_name}.timer").success
        ):
            return None
        if record is None and not self._timers():
            return None
        if record is None:
            return BackupSchedule(
                domain=domain,
                app_name=app_name,
                schedule="unknown",
                retention_count=None,
                retention_days=None,
            )

        # None stays None: an adopted schedule has no retention of its own,
        # and inventing one here is how editing it used to prune backups.
        return BackupSchedule(
            domain=domain,
            app_name=app_name,
            schedule=record.schedule,
            include_databases=record.include_databases,
            retention_count=record.retention_count,
            retention_days=record.retention_days,
            retention_bytes=record.retention_bytes,
            remote_only=record.remote_only,
            destinations=list(record.destinations),
        )

    def _ensure_sweep_timer(self) -> None:
        """
        Make sure the retention sweep's timer exists, without ever failing the schedule that asked.

        The sweep is the backstop for a policy whose runs fail or stop, so every policy brings it
        along; a failure to install it is a warning, because the schedule itself was made.
        """
        timer_path = self._unit_path(f"{SWEEP_UNIT}.timer")
        if timer_path.is_file() and self._is_ours(timer_path, _SWEEP_DESCRIPTION_PREFIX):
            return
        try:
            self.install_unit_pair(
                SWEEP_UNIT,
                _SWEEP_DESCRIPTION_PREFIX,
                "the retention sweep",
                "backup-sweep-timer.j2",
                "backup-sweep-service.j2",
                SWEEP_CALENDAR,
                target="every backup policy",
            )
        except BackupError as exc:
            self.logger.warning(f"The retention sweep's timer could not be made: {exc}")

    def ensure_resend_timer(self) -> None:
        """
        Make sure the timer that sends again the copies that were not sent exists.

        The first copy that is owed brings it along (:func:`noust.managers.backup_sending.install_resend_timer`),
        once: a timer that is already Noust's is left as it is, and one that is not is never overwritten.

        Raises:
            BackupError: When the timer cannot be made.
        """
        timer_path = self._unit_path(f"{RESEND_UNIT}.timer")
        if timer_path.is_file() and self._is_ours(timer_path, _RESEND_DESCRIPTION_PREFIX):
            return
        self.install_unit_pair(
            RESEND_UNIT,
            _RESEND_DESCRIPTION_PREFIX,
            "the resend of copies that were not sent",
            "backup-resend-timer.j2",
            "backup-resend-service.j2",
            RESEND_CALENDAR,
            target="the copies that were not sent",
        )

    def apply_priority(self) -> list[str]:
        """
        Give every backup service already on this server the priority the configuration asks for.

        Units written before the priority existed, or before the operator changed it, are
        rewritten in place; a unit that already has the block, one that is not Noust's and a
        link are left alone. systemd is told once, when something changed.

        Returns:
            The file names of the units that were rewritten.

        Raises:
            ValidationError: A priority setting is not valid; nothing was rewritten.
        """
        current_priority()  # a setting that is not valid stops the whole pass, untouched
        changed: list[str] = []
        directory = self.SYSTEMD_DIR
        if not directory.is_dir():
            return changed
        for prefix in (paths.BACKUP_UNIT_PREFIX, paths.LEGACY_BACKUP_UNIT_PREFIX):
            for path in sorted(
                [*directory.glob(f"{prefix}*.service"), *directory.glob(f"{prefix}*.timer")]
            ):
                if path.is_symlink() or not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if not paths.carries_unit_marker(text):
                    continue
                if self._decorate(path, text) == text:
                    continue
                self._write_unit(path, text)
                changed.append(path.name)
        if changed:
            self._systemctl("daemon-reload")
        return changed

    # -- database policies ---------------------------------------------------

    @staticmethod
    def database_timer_name(engine: str, database: str) -> str:
        """
        Name the timer unit of a database's backup policy.

        A unit name may be 64 characters and a database 63, so a long database is cut and given
        a short hash of the engine and the whole name: the same database is always the same unit,
        and two that share a long start are two. A name that fits is never changed, because the
        timers already installed carry it. The dot before the hash is a character no database
        name has, so a cut name cannot be another database's.

        Args:
            engine: Canonical engine name.
            database: The database.

        Returns:
            The unit name without its suffix: ``noust-backup-db-<engine>-<database>``,
            ``noust-backup-db-<engine>--all`` for the policy that covers all of an engine's
            databases, or ``noust-backup-db-<engine>-<start of the database>.<hash>`` for a
            database whose name does not fit.
        """
        head = f"{paths.BACKUP_UNIT_PREFIX}db-{engine}-"
        label = timer_label(database)
        if len(head) + len(label) <= MAX_SERVICE_NAME_LENGTH:
            return f"{head}{label}"
        digest = hashlib.sha256(f"{engine}\0{database}".encode()).hexdigest()[:10]
        room = max(MAX_SERVICE_NAME_LENGTH - len(head) - len(digest) - 1, 0)
        return f"{head}{label[:room]}.{digest}"

    def _database_unit_paths(self, engine: str, database: str) -> tuple[str, Path, Path]:
        """
        Resolve the unit name and files of a database's timer.

        Args:
            engine: Canonical engine name.
            database: The database.

        Returns:
            The unit name, its timer file and its service file.

        Raises:
            BackupError: When the name cannot be a unit name: it is generated
                from these values, so they are restricted to characters that
                cannot become a systemd directive.
        """
        unit = self.database_timer_name(engine, database)
        try:
            validate_service_name(unit)
        except NoustError as exc:
            raise BackupError.from_text(
                say("backup_scheduler.schedule_backups_database", exc=str(exc))
            ) from exc
        return unit, self._unit_path(f"{unit}.timer"), self._unit_path(f"{unit}.service")

    def _is_ours(self, path: Path, prefix: str = _DATABASE_DESCRIPTION_PREFIX) -> bool:
        """
        Tell a timer Noust wrote for one purpose from any other unit of the same name.

        Args:
            path: A timer unit file.
            prefix: The description every timer of this kind carries, up to the end of the line when
                it is one application's.

        Returns:
            True when it does not exist or carries that description.
        """
        if not path.is_file():
            return True
        try:
            return prefix in path.read_text(encoding="utf-8")
        except OSError:
            return False

    def install_database_timer(
        self, engine: str, database: str, schedule: str, *, options: TimerOptions | None = None
    ) -> str:
        """
        Create or replace the timer that runs a database's backup policy.

        The service unit runs ``noust db backup-run DATABASE --engine ENGINE``, which
        reads everything else (retention, destinations, format) from the
        store, so the unit carries none of it and changing a policy only
        rewrites the calendar.

        Args:
            engine: Canonical engine name.
            database: The database.
            schedule: An alias of :data:`SCHEDULE_ALIASES` or a calendar expression.
            options: The timer's time limit and time zone; none when omitted (which clears
                what an earlier install set).

        Returns:
            The timer's unit name.

        Raises:
            BackupError: When a value is unusable, the unit name belongs to
                something that is not a database timer, a unit cannot be
                written or the timer cannot be enabled.
        """
        require_server_role("database_backups")
        calendar = validate_calendar(schedule)
        unit, timer_path, service_path = self._database_unit_paths(engine, database)
        if not self._is_ours(timer_path):
            raise BackupError.from_text(
                say("backup_scheduler.exists_database_backup_timer", name=str(timer_path.name))
            )
        target = f"{engine}/{database}"
        self.options.set(unit, options or TimerOptions())
        self._write_unit(
            timer_path, self._render("database-backup-timer.j2", target=target, schedule=calendar)
        )
        self._write_unit(
            service_path,
            self._render(
                "database-backup-service.j2",
                target=target,
                engine=engine,
                database=database,
                # The unit says --all: a '*' on a command line is a pattern to
                # whoever types it, and nothing a timer should depend on.
                all_databases="1" if database == ALL_DATABASES else "",
                noust=find_noust_executable() or "/usr/bin/noust",
            ),
        )
        self._systemctl("daemon-reload")
        result = self._systemctl("enable", "--now", f"{unit}.timer")
        if not result.success:
            raise BackupError.from_text(
                say(
                    "backup_scheduler.failed_enable_timer_timer_2",
                    unit=str(unit),
                    value=str(
                        result.stderr.strip() or "Check 'systemctl status' for details." or ""
                    ),
                )
            )
        self.logger.info(f"Created database backup schedule: {unit} ({calendar})")
        self._ensure_sweep_timer()
        return unit

    def remove_database_timer(self, engine: str, database: str) -> bool:
        """
        Remove the timer of a database's backup policy.

        Args:
            engine: Canonical engine name.
            database: The database.

        Returns:
            True when a timer was there to remove.

        Raises:
            BackupError: When the name cannot be a unit name.
        """
        unit, timer_path, service_path = self._database_unit_paths(engine, database)
        if not timer_path.is_file() or not self._is_ours(timer_path):
            return False
        self._systemctl("stop", f"{unit}.timer")
        self._systemctl("disable", f"{unit}.timer")
        for path in (timer_path, service_path):
            try:
                self.fs.remove(path)
            except OSError as exc:
                self.logger.warning(f"Could not remove {path}: {exc}")
        self._systemctl("daemon-reload")
        self.options.delete(unit)
        self.logger.info(f"Removed database backup schedule: {unit}")
        return True

    def database_timer_state(self, engine: str, database: str) -> dict[str, Any]:
        """
        Ask systemd about a database's timer.

        Args:
            engine: Canonical engine name.
            database: The database.

        Returns:
            ``installed`` (systemd has the unit loaded), ``next_run`` and
            ``last_run`` as systemd prints them (None when it prints nothing).
        """
        unit, _, _ = self._database_unit_paths(engine, database)
        result = self._systemctl(
            "show",
            f"{unit}.timer",
            "--property=LoadState,NextElapseUSecRealtime,LastTriggerUSec",
        )
        properties: dict[str, str] = {}
        if result.success:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition("=")
                if separator:
                    properties[key] = value.strip()
        next_run = properties.get("NextElapseUSecRealtime", "")
        last_run = properties.get("LastTriggerUSec", "")
        return {
            "installed": properties.get("LoadState") == "loaded",
            "next_run": next_run if next_run and next_run != "n/a" else None,
            "last_run": last_run if last_run and last_run != "n/a" else None,
            **self.options.get(unit).to_dict(),
        }

    # -- timers for what is not an application's own schedule ---------------

    def install_unit_pair(
        self,
        unit: str,
        prefix: str,
        what: str,
        timer_template: str,
        service_template: str,
        calendar: str,
        *,
        options: TimerOptions | None = None,
        **values: str,
    ) -> None:
        """
        Write, enable and start the timer and service of one scheduled job.

        Args:
            unit: The unit name without its suffix.
            prefix: The description its timer carries, which says it is ours.
            what: What the job is, for the errors.
            timer_template: The timer's template.
            service_template: The service's template.
            calendar: The validated ``OnCalendar`` expression.
            options: The timer's time limit and time zone; none when omitted.
            **values: What the templates are given besides the calendar.

        Raises:
            BackupError: When the name cannot be a unit's, the timer name
                belongs to something that is not this kind of timer, a unit
                cannot be written or the timer cannot be enabled.
        """
        try:
            validate_service_name(unit)
        except NoustError as exc:
            raise BackupError.from_text(
                say("backup_scheduler.schedule", exc=str(exc), what=what)
            ) from exc
        if not self._timers():
            self.logger.info(f"Scheduled: {unit} ({calendar}), run by the central's own scheduler")
            return
        timer_path = self._unit_path(f"{unit}.timer")
        service_path = self._unit_path(f"{unit}.service")
        if not self._is_ours(timer_path, prefix):
            raise BackupError.from_text(
                say(
                    "backup_scheduler.exists_timer_noust_wrote",
                    name=str(timer_path.name),
                    what=what,
                )
            )
        self.options.set(unit, options or TimerOptions())
        self._write_unit(timer_path, self._render(timer_template, schedule=calendar, **values))
        self._write_unit(
            service_path,
            self._render(
                service_template, noust=find_noust_executable() or "/usr/bin/noust", **values
            ),
        )
        self._systemctl("daemon-reload")
        result = self._systemctl("enable", "--now", f"{unit}.timer")
        if not result.success:
            raise BackupError.from_text(
                say(
                    "backup_scheduler.failed_enable_timer_timer_2",
                    unit=unit,
                    value=str(
                        result.stderr.strip() or "Check 'systemctl status' for details." or ""
                    ),
                )
            )
        self.logger.info(f"Created schedule: {unit} ({calendar})")

    def remove_unit_pair(self, unit: str, prefix: str) -> bool:
        """
        Stop and remove a scheduled job's timer and service, when Noust wrote them.

        Args:
            unit: The unit name without its suffix.
            prefix: The description its timer carries.

        Returns:
            True when a timer was there to remove.
        """
        if not self._timers():
            return False
        timer_path = self._unit_path(f"{unit}.timer")
        service_path = self._unit_path(f"{unit}.service")
        if not timer_path.is_file() or not self._is_ours(timer_path, prefix):
            return False
        self._systemctl("stop", f"{unit}.timer")
        self._systemctl("disable", f"{unit}.timer")
        for path in (timer_path, service_path):
            try:
                self.fs.remove(path)
            except OSError as exc:
                self.logger.warning(f"Could not remove {path}: {exc}")
        self._systemctl("daemon-reload")
        self.options.delete(unit)
        self.logger.info(f"Removed schedule: {unit}")
        return True

    def unit_state(self, unit: str) -> dict[str, Any]:
        """
        Ask systemd about one timer.

        Args:
            unit: The unit name without its suffix.

        Returns:
            ``installed``, ``next_run`` and ``last_run``, as
            :meth:`database_timer_state` says them.
        """
        if not self._timers():
            from noust.central.scheduler import state_of

            return {**state_of(unit), **self.options.get(unit).to_dict()}
        result = self._systemctl(
            "show",
            f"{unit}.timer",
            "--property=LoadState,NextElapseUSecRealtime,LastTriggerUSec",
        )
        properties: dict[str, str] = {}
        if result.success:
            for line in result.stdout.splitlines():
                key, separator, value = line.partition("=")
                if separator:
                    properties[key] = value.strip()
        next_run = properties.get("NextElapseUSecRealtime", "")
        last_run = properties.get("LastTriggerUSec", "")
        return {
            "installed": properties.get("LoadState") == "loaded",
            "next_run": next_run if next_run and next_run != "n/a" else None,
            "last_run": last_run if last_run and last_run != "n/a" else None,
            **self.options.get(unit).to_dict(),
        }

    @staticmethod
    def volume_timer_name(domain: str) -> str:
        """
        Name the timer unit of an application's volume backup policy.

        Args:
            domain: The application's domain.

        Returns:
            ``noust-backup-vol-<app name>``.
        """
        return f"{paths.BACKUP_UNIT_PREFIX}vol-{domain_to_app_name(domain)}"

    def install_volume_timer(
        self, domain: str, schedule: str, *, options: TimerOptions | None = None
    ) -> str:
        """
        Create or replace the timer that runs an application's volume backup policy.

        The service runs ``noust backup volumes run DOMAIN``, which reads the
        rest (targets, retention, destinations) from the store, so changing a
        policy only rewrites the calendar.

        Args:
            domain: The application's domain.
            schedule: An alias of :data:`SCHEDULE_ALIASES` or a calendar expression.
            options: The timer's time limit and time zone.

        Returns:
            The timer's unit name.

        Raises:
            BackupError: When a value is unusable or the timer cannot be made.
        """
        require_server_role("volume_backups")
        calendar = validate_calendar(schedule)
        try:
            domain = validate_domain(domain)
        except NoustError as exc:
            raise BackupError.from_text(
                say("backup_scheduler.schedule_backups_application", exc=str(str(exc) or ""))
            ) from exc
        unit = self.volume_timer_name(domain)
        self.install_unit_pair(
            unit,
            f"{_VOLUME_DESCRIPTION_PREFIX}{domain}\n",
            "this application's data",
            "volume-backup-timer.j2",
            "volume-backup-service.j2",
            calendar,
            options=options,
            target=domain,
            domain=domain,
        )
        self._ensure_sweep_timer()
        return unit

    def remove_volume_timer(self, domain: str) -> bool:
        """
        Remove the timer of an application's volume backup policy.

        Args:
            domain: The application's domain.

        Returns:
            True when a timer was there to remove.
        """
        return self.remove_unit_pair(
            self.volume_timer_name(domain), f"{_VOLUME_DESCRIPTION_PREFIX}{domain}\n"
        )

    def volume_timer_state(self, domain: str) -> dict[str, Any]:
        """
        Ask systemd about an application's volume backup timer.

        Args:
            domain: The application's domain.

        Returns:
            ``installed``, ``next_run`` and ``last_run``.
        """
        return self.unit_state(self.volume_timer_name(domain))

    def install_self_backup_timer(
        self, schedule: str, *, options: TimerOptions | None = None
    ) -> str:
        """
        Create or replace the timer that backs up Noust's own state.

        Args:
            schedule: An alias of :data:`SCHEDULE_ALIASES` or a calendar expression.
            options: The timer's time limit and time zone.

        Returns:
            The timer's unit name.

        Raises:
            BackupError: When the calendar is unusable or the timer cannot be made.
        """
        calendar = validate_calendar(schedule)
        self.install_unit_pair(
            SELF_BACKUP_UNIT,
            _SELF_DESCRIPTION_PREFIX,
            "Noust's own state",
            "self-backup-timer.j2",
            "self-backup-service.j2",
            calendar,
            options=options,
            target="this server",
        )
        return SELF_BACKUP_UNIT

    def remove_self_backup_timer(self) -> bool:
        """
        Remove the timer that backs up Noust's own state.

        Returns:
            True when a timer was there to remove.
        """
        return self.remove_unit_pair(SELF_BACKUP_UNIT, _SELF_DESCRIPTION_PREFIX)

    def self_backup_timer_state(self) -> dict[str, Any]:
        """
        Ask systemd about the timer of Noust's own state backup.

        Returns:
            ``installed``, ``next_run`` and ``last_run``.
        """
        return self.unit_state(SELF_BACKUP_UNIT)

    @staticmethod
    def pitr_timer_name(engine: str) -> str:
        """
        Name the timer of an engine's point-in-time recovery.

        Args:
            engine: Canonical engine name.

        Returns:
            ``noust-backup-pitr-<engine>``.
        """
        return f"{paths.BACKUP_UNIT_PREFIX}pitr-{engine}"

    def install_pitr_timer(self, engine: str) -> str:
        """
        Create or replace the timer that runs an engine's point-in-time recovery upkeep.

        The service runs ``noust db pitr run``, which reads everything else
        (when a base backup is due, what is kept, where the log is sent) from the store.

        Args:
            engine: Canonical engine name.

        Returns:
            The timer's unit name.

        Raises:
            BackupError: When the unit name belongs to something else, a unit cannot be
                written or the timer cannot be enabled.
        """
        require_server_role("point_in_time_recovery")
        unit = self.pitr_timer_name(engine)
        self.install_unit_pair(
            unit,
            _PITR_DESCRIPTION_PREFIX,
            "point-in-time recovery",
            "pitr-timer.j2",
            "pitr-service.j2",
            validate_calendar(PITR_CALENDAR),
            target=engine,
        )
        return unit

    def remove_pitr_timer(self, engine: str) -> bool:
        """
        Remove the timer of an engine's point-in-time recovery upkeep.

        Args:
            engine: Canonical engine name.

        Returns:
            True when a timer was there to remove.
        """
        return self.remove_unit_pair(self.pitr_timer_name(engine), _PITR_DESCRIPTION_PREFIX)

    def pitr_timer_state(self, engine: str) -> dict[str, Any]:
        """
        Ask systemd about the timer of an engine's point-in-time recovery upkeep.

        Args:
            engine: Canonical engine name.

        Returns:
            ``installed``, ``next_run`` and ``last_run``.
        """
        return self.unit_state(self.pitr_timer_name(engine))

    def _render(self, template_name: str, **values: str) -> str:
        """
        Render one of the escaped systemd templates.

        Args:
            template_name: File name of the template.
            values: Values passed to the template.

        Returns:
            The rendered unit file.

        Raises:
            BackupError: If the template is missing or fails to render.
        """
        try:
            template = self.jinja_env.get_template(template_name)
            return template.render(**values)
        except TemplateError as exc:
            raise BackupError.from_text(
                say(
                    "backup_scheduler.failed_render_systemd_template",
                    exc=str(exc),
                    template_name=template_name,
                )
            ) from exc

    def render_timer(self, schedule: BackupSchedule) -> str:
        """
        Render the systemd timer unit file.

        Args:
            schedule: Schedule to render.

        Returns:
            The unit file content, with every interpolated value escaped.

        Raises:
            BackupError: If the template cannot be rendered.
        """
        return self._render(
            "backup-timer.j2",
            domain=schedule.domain,
            schedule=schedule.on_calendar,
        )

    def render_service(self, schedule: BackupSchedule) -> str:
        """
        Render the systemd service unit file.

        Args:
            schedule: Schedule to render.

        Returns:
            The unit file content, with every interpolated value escaped.

        Raises:
            BackupError: If the template cannot be rendered.
        """
        # The machine's own noust: systemd has no PATH of the operator's, and a
        # pip install puts it in /usr/local/bin, where /usr/bin/noust misses it.
        return self._render(
            "backup-service.j2",
            domain=schedule.domain,
            noust=find_noust_executable() or "/usr/bin/noust",
        )


def _notify_backup(config: Config, notification: Notification) -> None:
    """
    Tell the operator what a scheduled backup did.

    :meth:`~noust.core.notifier.Notifier.notify` already isolates a failing
    channel and never raises, so there is nothing further to guard here.

    Args:
        config: Configuration to deliver through - the caller's own, so the
            channel settings and the switches are read from the same snapshot
            the caller composed ``notification`` with.
        notification: What happened, composed by
            :mod:`noust.core.notifications.composers`.
    """
    Notifier(config).notify(notification)


def _create_when_free(
    backup_manager: BackupManager, domain: str, record: BackupScheduleRecord
) -> Any:
    """
    Take the scheduled backup, waiting for an operation that holds the lock.

    :meth:`BackupManager.create` holds the application's lock; a deploy or an
    update running when the timer fires would otherwise cost the night's
    backup. The wait is bounded, and giving up raises the lock's own error.

    Args:
        backup_manager: Manager the backup is taken through.
        domain: Application domain.
        record: The schedule.

    Returns:
        The new backup's metadata.

    Raises:
        AppBusyError: The lock was still held after :data:`_LOCK_WAIT_SECONDS`.
        NoustError: The backup itself failed.
    """
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    while True:
        try:
            return backup_manager.create(
                domain=domain,
                include_databases=record.include_databases,
                retention_count=record.retention_count,
                retention_days=record.retention_days,
                retention_bytes=record.retention_bytes,
                tags=[SCHEDULED_TAG, "auto"],
                retention_tag=SCHEDULED_TAG,
            )
        except AppBusyError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_LOCK_RETRY_SECONDS)


def _rotate_schedule(
    backup_manager: BackupManager, domain: str, record: BackupScheduleRecord
) -> int:
    """
    Apply a schedule's retention to the backups it made.

    Args:
        backup_manager: Manager the backups belong to.
        domain: Application domain.
        record: The schedule.

    Returns:
        How many backups were deleted; 0 when the schedule sets no limit.
    """
    if (
        record.retention_count is None
        and record.retention_days is None
        and not record.retention_bytes
    ):
        return 0
    return backup_manager.rotate_by_policy(
        domain_to_app_name(domain),
        max_count=record.retention_count or backup_manager.max_backups,
        max_age_days=record.retention_days,
        tag=SCHEDULED_TAG,
        max_bytes=record.retention_bytes,
    )


def _prune_after_failure(
    backup_manager: BackupManager, domain: str, record: BackupScheduleRecord
) -> None:
    """
    Apply a schedule's retention after a run that could not take its backup.

    Args:
        backup_manager: Manager the backups belong to.
        domain: Application domain.
        record: The schedule.
    """
    try:
        _rotate_schedule(backup_manager, domain, record)
    except (NoustError, OSError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning(
            "Could not apply the retention of %s after a failed run: %s", domain, exc
        )


def sweep_application_retention(backup_manager: BackupManager | None = None) -> dict[str, int]:
    """
    Apply every application schedule's retention now, whether or not its last run went well.

    Args:
        backup_manager: The manager to rotate through; the real one by default.

    Returns:
        For each application that lost backups, how many.
    """
    manager = backup_manager or BackupManager()
    deleted: dict[str, int] = {}
    for record in get_store().list_backup_schedules():
        count = _rotate_schedule(manager, record.app_domain, record)
        if count:
            deleted[record.app_domain] = count
    return deleted


def _moment(value: str | None) -> datetime | None:
    """
    Read a sidecar's timestamp as a naive local time, as backups write them.

    Args:
        value: An ISO 8601 timestamp, or None.

    Returns:
        The moment, or None when there is none or it cannot be read.
    """
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment.astimezone().replace(tzinfo=None) if moment.tzinfo else moment


def verification_due(
    backups: Sequence[BackupMetadata], *, days: int, now: datetime | None = None
) -> bool:
    """
    Report whether an application's backups need a verification now.

    Args:
        backups: Its backups.
        days: How old the newest good verification may be.
        now: The moment to judge at; the clock by default.

    Returns:
        True when no backup was verified good within ``days``.
    """
    horizon = (now or datetime.now()) - timedelta(days=days)
    for backup in backups:
        verified = _moment(backup.last_verified_at)
        if backup.verified_ok and verified is not None and verified >= horizon:
            return False
    return True


def verify_days(config: Config) -> int:
    """
    How often a schedule proves its backups restorable (ENS mp.info.6.r1).

    ``backup.verify_days`` (0 turns it off), capped by the security profile's
    value where a compliance framework asks for it (ENS MEDIA does), where it
    cannot be turned off.

    Args:
        config: The configuration.

    Returns:
        Days; 0 for never.
    """
    from noust.core.compliance import resolve

    days = resolve.value("backup_verify_days", config)
    return 0 if days is None else int(days)


def _verify_when_due(
    backup_manager: BackupManager, metadata: BackupMetadata, config: Config
) -> dict[str, Any] | None:
    """
    Deep-verify the backup just taken when the last good verification is too old.

    The verification is the one ``noust backup verify`` runs (the archive
    unpacked with the extractor a restore uses), recorded on the backup and
    as a ``backups.verify`` audit event: the evidence that restoration is
    tested regularly.

    Args:
        backup_manager: The manager that took it.
        metadata: The backup just taken.
        config: The configuration.

    Returns:
        The verification's result, or None when none was due.
    """
    days = verify_days(config)
    # A rehearsal wrote no archive to verify.
    if days <= 0 or backup_manager.get_backup(metadata.id) is None:
        return None
    others = [
        backup
        for backup in backup_manager.list_backups(domain=metadata.domain)
        if backup.id != metadata.id
    ]
    if not verification_due(others, days=days):
        return None
    return backup_manager.verify(metadata.id, deep=True)


def _drill_when_due(
    domain: str, backup_id: str, config: Config, ctx: NotificationContext
) -> dict[str, Any] | None:
    """
    Rehearse restoring the backup just taken when the last good drill is too old.

    A drill that fails is said (``backup_failed``) and kept in the report; it
    does not fail the schedule's own run, whose backup was taken and sent.

    Args:
        domain: The application.
        backup_id: The backup just taken.
        config: The configuration.
        ctx: The notification context.

    Returns:
        The drill's report, or None when none was due.
    """
    from noust.managers.restore_drill import TRIGGER_SCHEDULE, RestoreDrill, drill_due

    try:
        if not drill_due(domain, config=config):
            return None
        report = RestoreDrill().run(domain, backup_id=backup_id, trigger=TRIGGER_SCHEDULE)
    except (NoustError, OSError, sqlite3.Error) as exc:
        _notify_backup(config, compose_drill_failed(domain, backup_id, str(exc), ctx))
        return {"ok": False, "summary": str(exc)}
    if report.ok:
        _notify_backup(config, compose_drill_passed(domain, backup_id, ctx))
    else:
        _notify_backup(config, compose_drill_failed(domain, backup_id, report.summary, ctx))
    return report.to_dict()


def run_schedule(
    domain: str,
    *,
    verbose: bool = False,
    runner: CommandRunner | None = None,
    fs: FileSystem | None = None,
) -> dict[str, Any]:
    """
    Perform everything an application's backup schedule promises.

    Reads the schedule from the store, takes a local backup with its own
    retention applied, then pushes it to every configured destination, each
    with its own retention - continuing past one destination's failure so the
    others still receive their copy. This is what the hidden ``noust backup
    run-schedule DOMAIN`` runs, and it is what every scheduled timer's
    service unit now calls instead of a bare ``noust backup create``, so a
    schedule's retention and its destinations are applied for real rather
    than only recorded.

    A schedule's retention only ever deletes backups a schedule made (tagged
    :data:`~noust.managers.backup_manager.SCHEDULED_TAG`); a manual,
    pre-deploy or rollback-safety backup is never its to delete.

    With no store row - a store that moved, was reset or was restored from an
    older copy while the timer kept firing - the backup is still taken, the
    way 2.1 took it (databases included, ``backup.max_per_app`` rotation, no
    destinations), and the operator is told the row is missing. Stopping every
    backup silently because a row went missing is the one outcome worse than
    running without its settings.

    Args:
        domain: Application domain the schedule belongs to.
        verbose: Enable verbose logging on the managers this composes.
        runner: Command runner, injected for tests.
        fs: Filesystem, injected for tests.

    Returns:
        A summary: the local backup's id, the outcome of each destination
        push, ``verification`` (the deep verification run when the last good
        one was older than ``backup.verify_days``, else None) and
        ``schedule_missing`` when the row was not found.

    Raises:
        BackupError: When the local backup itself fails (there is nothing to
            push without one), it failed its verification (nothing is sent),
            or at least one destination could not be sent the backup - the
            local backup is kept either way.
        AppBusyError: Another operation held the application's lock for
            longer than a scheduled backup waits.
    """
    store = get_store()
    config = Config()
    ctx = NotificationContext.from_config(config)
    record = store.get_backup_schedule(domain)
    schedule_missing = record is None
    if record is None:
        _notify_backup(config, compose_backup_schedule_missing(domain, ctx))
        record = BackupScheduleRecord(
            app_domain=domain,
            schedule="unknown",
            include_databases=True,
            retention_count=None,
            retention_days=None,
            destinations=[],
        )

    backup_manager = BackupManager(verbose=verbose, runner=runner, fs=fs)
    destination_manager = BackupDestinationManager(runner=runner)
    sender = Sender(config=config)

    # What an earlier night could not send goes first, before this run takes a copy of its own: it
    # waits for no clock, and when the destination is still down this goes on all the same.
    _send_what_is_owed(domain, runner)

    try:
        metadata = _create_when_free(backup_manager, domain, record)
    except NoustError as exc:
        # No new backup, so the retention that frees room for the next one is what is left to do.
        _prune_after_failure(backup_manager, domain, record)
        failure_id = record_failure("backup", domain, str(exc))
        _notify_backup(config, compose_backup_failed(domain, str(exc), ctx, failure_id=failure_id))
        raise

    result: dict[str, Any] = {
        "domain": domain,
        "backup_id": metadata.id,
        "destinations": {},
        "schedule_missing": schedule_missing,
        "verification": _verify_when_due(backup_manager, metadata, config),
    }
    verification = result["verification"]
    if verification is not None and not verification.get("valid"):
        # An archive that does not verify is not sent: remote retention would
        # make room for it by deleting a good copy.
        problem = "; ".join(verification.get("errors") or []) or "it did not verify"
        message = f"backup {metadata.id} failed its verification: {problem}"
        failure_id = record_failure("backup", domain, message)
        _notify_backup(config, compose_backup_failed(domain, message, ctx, failure_id=failure_id))
        raise BackupError.from_text(
            say(
                "backup_scheduler.scheduled_backup_failed_verification",
                domain=domain,
                id=str(metadata.id),
                problem=str(problem),
            )
        )
    failures: list[tuple[str, str]] = []
    pending: list[str] = []
    for destination in record.destinations:
        name = destination.get("name")
        if not name:
            continue
        # A copy that does not arrive is owed, not failed (Sender): kept here, sent again by itself
        # and said once for the destination when it matters. str(error) is "message\n  Details: ...";
        # for a BackupError raised by BackupDestinationManager.push, details is rclone's own stderr,
        # already scrubbed of the destination's secrets.
        outcome = sender.send(
            "app",
            metadata.id,
            domain,
            name,
            copy_created_at=metadata.created_at,
            push=functools.partial(
                destination_manager.push,
                metadata,
                name,
                retention_count=destination.get("retention_count"),
                retention_days=destination.get("retention_days"),
                retention_gb=destination.get("retention_gb"),
                backup_manager=backup_manager,
            ),
        )
        result["destinations"][name] = outcome.entry()
        if outcome.deferred:
            pending.append(name)
        elif not outcome.ok:
            failures.append((name, outcome.error or ""))

    if failures:
        # Each destination's own error, rclone's words included: a timer run
        # with no notification channel has only this, in its journal.
        raise BackupError.from_text(
            say(
                "backup_scheduler.backup_taken_sent",
                domain=domain,
                items=", ".join(name for name, _ in failures),
                items2="\n".join(f"{name}: {error}" for name, error in failures),
            )
        )

    result["drill"] = _drill_when_due(domain, metadata.id, config, ctx)

    # Every destination holds the archive and checked it on arrival, and the checks that read
    # the local file (verification, the drill) are done: the copy a small disk cannot afford
    # goes. A backup that did not reach every destination raised above and stays.
    result["kept_locally"] = True
    result["removed_after_sending"] = []
    if record.remote_only and result["destinations"] and not pending:
        backup_manager.delete(metadata.id)
        audit_record(
            "backups.delete",
            target=f"backup:{metadata.id}",
            details={"domain": domain, "reason": "remote_only"},
        )
        result["removed_after_sending"] = [metadata.id]
        result["kept_locally"] = False

    # The heartbeat: off unless the operator switched backup_success on. Only a
    # backup that went everywhere it was meant to counts as one.
    if not pending:
        _notify_backup(
            config,
            compose_backup_completed(
                domain,
                metadata.id,
                ctx,
                size_bytes=metadata.size_bytes,
                destinations=list(result["destinations"]),
            ),
        )
    return result


def _send_what_is_owed(domain: str, runner: CommandRunner | None) -> None:
    """
    Send the copies of an application that an earlier run could not send, before this one's own.

    A store that cannot be read, or a send that fails, never stops the run: what could not be sent
    stays owed and the new copy is taken all the same.

    Args:
        domain: The application.
        runner: The runner the sends go through.
    """
    from noust.managers.backup_resend import Resender

    try:
        Resender(runner=runner).run(only=("app", domain))
    except (NoustError, OSError, sqlite3.Error) as exc:
        logging.getLogger(__name__).warning(
            "Could not send the copies of %s that were owed before this run: %s", domain, exc
        )
