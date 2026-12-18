# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The monitor daemon: observability, not enforcement.

What this module used to do, running as root from a systemd unit: match a
regular expression against a command line, call the result malicious,
terminate the process tree, and hand the process working directory to
``shutil.rmtree`` (so any process with ``cwd=/tmp`` cost the machine ``/tmp``).

What it does now: read metrics, read the process table, read unit state, write
down what stands out, and tell somebody. It never signals a process and never
deletes a file. The one filesystem write it makes is its own systemd unit, at a
fixed path, and only when an operator runs ``noust monitor install``.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import quote

from noust.core import descriptors, paths
from noust.core.alerts.rules import AlertRules
from noust.core.config import SYSTEMD_DIR, Config
from noust.core.exceptions import MonitorError, NoustError
from noust.core.fs import SECRET_MODE, get_fs
from noust.core.logger import Logger
from noust.core.notification_state import NotificationState
from noust.core.notifications.composers import (
    compose_app_outside_unit,
    compose_app_recovered,
    compose_app_unreachable,
    compose_certificate,
    compose_disk,
    compose_disk_recovered,
    compose_unit_failure,
    compose_unit_recovered,
)
from noust.core.notifications.context import NotificationContext
from noust.core.notifications.model import Notification
from noust.core.notifier import Notifier
from noust.core.runner import CommandRunner, get_runner
from noust.core.store import App, get_store
from noust.core.utils import remove_file, write_file
from noust.deployers.helpers.php_fpm import is_php_fpm
from noust.managers.cert_manager import CertManager
from noust.managers.service_manager import ServiceManager
from noust.managers.unit_states import announces_its_own_failure
from noust.monitor.alert_engine import AlertEngine
from noust.monitor.collector import MetricsCollector, create_collector
from noust.monitor.email_notifier import EmailNotifier
from noust.monitor.metrics import (
    SYSTEMCTL_TIMEOUT,
    collect_resource_metrics,
    collect_service_health,
    list_processes,
)
from noust.monitor.models import (
    SEVERITY_WARNING,
    ProcessObservation,
    ResourceMetrics,
    ServiceHealth,
)
from noust.monitor.observation_store import DEFAULT_MAX_OBSERVATIONS, ObservationStore
from noust.monitor.observation_store import default_db_path as default_observations_path
from noust.monitor.reachability import (
    AppProbe,
    OutageTracker,
    busy_reason,
    probe_application,
)
from noust.monitor.signals import observe_processes
from noust.monitor.timeseries import EVENT_UNIT_FAILED, EVENT_UNIT_RECOVERED
from noust.monitor.unit_paths import read_write_line, store_directory
from noust.monitor.watch_backups import BackupWatch
from noust.monitor.watch_central import CentralWatch
from noust.monitor.watch_certs import CertRenewalWatch
from noust.monitor.watch_containers import ContainerWatch
from noust.monitor.watch_cron import CronWatch
from noust.monitor.watch_destinations import DestinationWatch
from noust.monitor.watch_domains import DomainExpiryWatch
from noust.monitor.watch_oom import OomWatch
from noust.monitor.watch_patches import PatchWatch
from noust.monitor.watch_probes import ProbeWatch
from noust.monitor.watch_recipes import RecipeWatch
from noust.monitor.watch_security import SecurityReleaseWatch
from noust.monitor.watch_tokens import TokenWatch
from noust.monitor.watch_webserver import WebServerWatch
from noust.monitor.watches import Watch, WatchServices, run_due
from noust.validators.environment import unit_command

#: Seconds between scans. A minute is enough for capacity planning and cheap
#: enough to leave running on a small box.
DEFAULT_SCAN_INTERVAL = 60

#: Past this, a unit that fails can stay down for minutes before anybody is
#: told. It is respected - an operator may want a quiet monitor - but
#: ``noust monitor status`` says what it costs. One production server ran with
#: 3600: an hour between a crash and its alert, at best.
SCAN_INTERVAL_WARNING_SECONDS = 300

#: Automatic restarts within one scan interval that make a crash loop even
#: when the scan happens to catch the unit up. Fewer than this, a unit that is
#: active again is a unit that recovered; as many, it is one that keeps dying.
CRASH_LOOP_RESTARTS = 3

#: Floor for the scan interval. Walking /proc for every process is the most
#: expensive thing this daemon does; doing it several times a second costs more
#: CPU than whatever it would observe.
MIN_SCAN_INTERVAL = 10

#: Percentages above which a process is written down as a heavy consumer.
DEFAULT_CPU_THRESHOLD = 80.0
DEFAULT_MEMORY_THRESHOLD = 80.0

#: How long observations are kept before they are purged.
DEFAULT_RETENTION_DAYS = 30

#: Retention is a housekeeping job, not a per-scan one. Running the delete once
#: an hour instead of once a minute keeps the scan loop to reads.
PURGE_INTERVAL_SECONDS = 3_600

#: After starting a run of the security checks, how long the monitor leaves it
#: to finish before starting another: a run takes seconds to a minute (the
#: package simulation), and a report that could not be kept is not retried
#: every scan.
SECURITY_RETRY_SECONDS = 300

#: Filesystem usage from which a disk is called out when ``monitor.disk_threshold``
#: does not say otherwise. Past this, a full disk is a matter of days.
DISK_ALERT_PERCENT = 90.0

#: Hours before a disk that stays over its threshold is announced again, when
#: ``monitor.disk_renotify_hours`` does not say otherwise (0: never, a message
#: per crossing, as before 4.0).
DISK_RENOTIFY_HOURS = 0.0

#: Lines of a failed unit's journal fetched for its notification; the renderers
#: show fewer, the console shows all.
JOURNAL_EXCERPT_LINES = 20

#: The operator's ceiling on when a certificate is spoken of: under this many days left, and only
#: once it is past the point where it is renewed (a third of its life, see
#: :mod:`noust.core.cert_life`). 14 catches a renewal that has been silently failing for two weeks
#: while still leaving time to fix it by hand. ``monitor.cert_warning_days`` replaces it.
CERT_EXPIRY_WARNING_DAYS = 14

#: Sidecar recording the last calendar day each certificate was warned about,
#: next to the observation database. A JSON file, not a store table: this is
#: the one piece of monitor state that has to survive a restart without a
#: schema migration of its own, and it is small enough that "read it, replace
#: it" is the whole implementation.
CERT_STATE_FILE_NAME = "cert-notifications.json"

#: Sidecar holding each application's run of failed probes and which outages
#: were announced, next to the observation database and for the same reason as
#: the certificate one: the daemon restarts on every upgrade, and an outage
#: must not be announced twice, or its end never told, because of that.
REACHABILITY_STATE_FILE_NAME = "app-reachability.json"

#: Sidecar holding the Compose stacks already announced as running outside
#: their units, so a restart of the daemon does not announce them again.
OUTSIDE_UNITS_STATE_FILE_NAME = "stacks-outside-units.json"

#: Applications asked whether they answer at the same time. Each probe may
#: wait out its own timeout, and one that hangs must not hold up the rest of
#: the scan.
REACHABILITY_PROBE_WORKERS = 8

#: Written when an operator disables or removes the monitor, and removed when
#: they enable it again. It is what lets a package upgrade install the monitor
#: by default on a server that never had it, yet leave alone one whose operator
#: turned it off: a disabled unit is visible on its own, a removed one is not.
DECLINED_MARKER_NAME = "monitor-declined"

#: The directory systemd sets up when it boots: its presence is how a program
#: knows there is a systemd to talk to (what ``sd_booted(3)`` checks).
SYSTEMD_RUNTIME_DIR = Path("/run/systemd/system")

#: What this package will not do, in the words used to check it. The CLI and the
#: web panel print these, and tests assert them against the package source.
MONITOR_SCOPE: tuple[str, ...] = (
    "Never signals, terminates or restarts a process.",
    "Never deletes or modifies a file, except the systemd unit it installs.",
    "Never sends data about the machine anywhere except the configured SMTP relay.",
    "Never inspects a process command line to decide anything about a process; the one "
    "title it reads is a PHP-FPM worker's, to tell which application's pool it belongs to.",
    "Keeps the busiest processes of each minute, with their command lines redacted, so a "
    "chart's stretch can be investigated; it never acts on them.",
)


def scan_interval_warning(interval: int) -> str | None:
    """
    Say what a long scan interval costs, when it is long enough to matter.

    Args:
        interval: The configured seconds between scans.

    Returns:
        A sentence for the operator, or None when the interval is short
        enough that a failure is noticed promptly.
    """
    if interval <= SCAN_INTERVAL_WARNING_SECONDS:
        return None
    minutes = interval / 60
    span = f"{minutes:.0f} minutes" if minutes >= 2 else f"{interval} seconds"
    return (
        f"The monitor scans every {interval}s: a unit that fails may go unnoticed for up "
        f"to {span}. Set monitor.scan_interval to {DEFAULT_SCAN_INTERVAL} "
        "(the default) to hear about it within a minute."
    )


@dataclass(frozen=True)
class UnitFailure:
    """
    Why a unit deserves an alert.

    Attributes:
        kind: ``failed``, ``crash_loop`` or ``stopped_on_failure``.
        title: One line naming the unit and what happened to it.
        detail: What systemd reported, in its own vocabulary.
    """

    kind: str
    title: str
    detail: str


def _exit_phrase(health: ServiceHealth) -> str:
    """
    Describe how a unit's last run ended, in systemd's own terms.

    Args:
        health: The unit's state.

    Returns:
        ``result exit-code, main process exit status 1``, or as much of it
        as systemd reported.
    """
    parts = [f"result {health.result or 'unknown'}"]
    if health.exec_main_status:
        parts.append(f"main process exit status {health.exec_main_status}")
    if health.result == "start-limit-hit":
        parts.append("systemd stopped restarting it after repeated failures")
    return ", ".join(parts)


def unit_failure(health: ServiceHealth, previous_restarts: int | None) -> UnitFailure | None:
    """
    Decide whether a unit failed, as opposed to being stopped on purpose.

    Any state but ``active`` used to count as down, so a unit an operator
    stopped alerted exactly like one that crashed. What counts now:

    - ``failed``: systemd gave up on it, or it has no restart policy.
    - A crash loop: ``NRestarts`` (automatic restarts only; a deliberate
      restart does not count) grew since the previous scan while the unit is
      waiting to be restarted, or grew by :data:`CRASH_LOOP_RESTARTS` or more
      whatever state the scan caught it in.
    - ``inactive`` after a run that did not end in ``success``.

    An ``inactive`` unit whose last run ended in ``success`` was stopped
    cleanly and is not a failure.

    Args:
        health: The unit's state this scan.
        previous_restarts: Its ``NRestarts`` at the previous scan, or None on
            the first scan that saw it.

    Returns:
        What to alert about, or None when there is nothing to.
    """
    unit = health.unit
    if health.active_state == "failed":
        return UnitFailure(
            "failed",
            f"Unit {unit} failed",
            f"systemd reports {unit} failed: {_exit_phrase(health)}.",
        )

    grew = 0
    if previous_restarts is not None and health.restarts is not None:
        grew = health.restarts - previous_restarts
    waiting = health.active_state == "activating" or health.sub_state == "auto-restart"
    if grew > 0 and (waiting or grew >= CRASH_LOOP_RESTARTS):
        return UnitFailure(
            "crash_loop",
            f"Unit {unit} is crash-looping",
            (
                f"systemd restarted {unit} {grew} time(s) since the previous check "
                f"({health.restarts} automatic restarts in total); it is "
                f"{health.active_state or 'unknown'}/{health.sub_state or 'unknown'}, "
                f"last run: {_exit_phrase(health)}."
            ),
        )

    if health.active_state == "inactive" and health.result not in ("", "success"):
        return UnitFailure(
            "stopped_on_failure",
            f"Unit {unit} stopped on a failure",
            f"systemd reports {unit} inactive after a run that failed: {_exit_phrase(health)}.",
        )
    return None


def _settled(health: ServiceHealth, previous_restarts: int | None) -> bool:
    """
    Decide whether a unit that was alerted about is fine again.

    Stricter than "not failing this scan": a crash-looping unit is caught up
    between two crashes now and then, and re-arming on that would send the
    same alert every other scan.

    Args:
        health: The unit's state this scan.
        previous_restarts: Its ``NRestarts`` at the previous scan.

    Returns:
        True when it is running and was not restarted since the previous
        scan, or was stopped cleanly.
    """
    if health.active_state == "inactive":
        return health.result in ("", "success")
    if health.active_state != "active":
        return False
    return (
        previous_restarts is None
        or health.restarts is None
        or (health.restarts <= previous_restarts)
    )


@dataclass
class MonitorConfig:
    """
    Monitor settings.

    There is deliberately no auto-terminate and no dry-run: with nothing
    destructive left to switch off, a dry-run flag would only imply that the
    other mode does something to the machine.

    Attributes:
        enabled: Whether the daemon should run at boot.
        scan_interval: Seconds between scans.
        cpu_threshold: CPU percentage above which a process is noted.
        memory_threshold: Memory percentage above which a process is noted.
        notify: Send observations by email.
        watch_units: Units checked each scan on top of every unit Noust
            manages, which are always watched.
        retention_days: How long observations are kept.
        max_observations: Hard ceiling on rows kept in the observation store.
        log_file: Where the daemon writes its log.
    """

    enabled: bool = False
    scan_interval: int = DEFAULT_SCAN_INTERVAL
    cpu_threshold: float = DEFAULT_CPU_THRESHOLD
    memory_threshold: float = DEFAULT_MEMORY_THRESHOLD
    notify: bool = False
    watch_units: tuple[str, ...] = field(default_factory=tuple)
    retention_days: int = DEFAULT_RETENTION_DAYS
    max_observations: int = DEFAULT_MAX_OBSERVATIONS
    log_file: Path | None = None

    def __post_init__(self) -> None:
        """Clamp the scan interval so a config typo cannot pin a CPU."""
        self.scan_interval = max(MIN_SCAN_INTERVAL, int(self.scan_interval))


class ProcessMonitor:
    """
    Periodic observer of processes, resources and services.

    Every public method here either reads the machine or writes to the
    observation store. None of them changes the state of a process.
    """

    SERVICE_NAME = paths.MONITOR_UNIT

    def __init__(
        self,
        config: MonitorConfig | None = None,
        verbose: bool = False,
        store: Any | None = None,
        notifier: Any | None = None,
        runner: CommandRunner | None = None,
        event_notifier: Any | None = None,
        cert_manager: Any | None = None,
        cert_state_path: Path | None = None,
        service_manager: Any | None = None,
        metrics_collector: MetricsCollector | None = None,
        declined_path: Path | None = None,
        reachability_probe: Callable[[App], AppProbe | None] | None = None,
        reachability_state_path: Path | None = None,
        clock: Callable[[], float] = time.time,
        watches: list[Watch] | None = None,
        alert_engine: AlertEngine | None = None,
        notification_state: NotificationState | None = None,
    ) -> None:
        """
        Args:
            config: Monitor settings. Loaded from the global config if None.
            verbose: Enable verbose logging.
            store: Observation store. Created on first use if None.
            notifier: Email notifier. Created on first use if None.
            runner: Command runner. Defaults to the process-wide one.
            event_notifier: Multi-channel notifier for unit and disk events.
                Created on first use if None; tests inject a capture.
            cert_manager: Certificate manager, for the expiry check. Created
                on first use if None.
            cert_state_path: Where the per-certificate last-notified date is
                recorded. Defaults to a sidecar next to the observation
                store; tests point it at a sandbox.
            service_manager: Where the units Noust manages are listed from.
                Created on first use if None.
            metrics_collector: The sampler of the metrics history this daemon
                hosts while it runs. Created on first use if None; tests
                inject one so nothing samples the machine.
            declined_path: Where "the operator turned the monitor off" is
                remembered. Defaults to a file in the state directory.
            reachability_probe: Asks one application whether it answers; None
                is :func:`~noust.monitor.reachability.probe_application`, the
                health gate's own probe. Tests inject one so nothing is asked.
            reachability_state_path: Where each application's run of failed
                probes is kept between scans. Defaults to a sidecar next to
                the observation store.
            clock: Wall-clock seconds, which survive a restart where a
                monotonic clock does not. Tests move it.
            watches: The checks that run on a clock of their own (cron jobs,
                backups that did not run, updates, tokens). The 4.0 set when
                None; tests inject their own.
            alert_engine: Judges the user-defined alert rules every scan.
                Built over the metrics history when None.
            notification_state: What the watches remember between scans. The
                store's when None.
        """
        self.verbose = verbose
        self.logger = Logger(verbose=verbose)
        self.global_config = Config()
        self.config = config or self._load_config()
        self.runner = runner or get_runner()

        self._store = store
        self._notifier = notifier
        self._event_notifier = event_notifier
        self._cert_manager = cert_manager
        self._cert_state_path = cert_state_path
        self._service_manager = service_manager
        self._metrics = metrics_collector
        self._declined_path = declined_path
        self._reachability_probe = reachability_probe
        self._reachability_state_path = reachability_state_path
        self._reachability: OutageTracker | None = None
        self._clock = clock
        self._watches = (
            watches
            if watches is not None
            else [
                CronWatch(),
                BackupWatch(),
                DestinationWatch(),
                PatchWatch(),
                TokenWatch(),
                ProbeWatch(),
                WebServerWatch(),
                ContainerWatch(),
                SecurityReleaseWatch(),
                RecipeWatch(),
                CentralWatch(),
                CertRenewalWatch(),
                OomWatch(),
                DomainExpiryWatch(),
            ]
        )
        self._alert_engine = alert_engine
        self._notification_state = notification_state
        self._running = False
        # Far enough in the past that the first loop iteration purges once.
        self._last_purge = float("-inf")
        # When this daemon last had systemd run the security checks.
        self._security_started = float("-inf")
        # When this daemon last asked whether the network has upkeep to do.
        self._network_checked = float("-inf")
        # Transition memory for the notifier: a disk over the threshold or a
        # unit down is one event when it crosses, not one per scan, or a
        # sixty second interval becomes a message a minute to every channel.
        self._alerted_disks: set[str] = set()
        # When each disk over its threshold was last announced, for the
        # operator who wants a reminder every so many hours.
        self._disk_announced_at: dict[str, float] = {}
        # When the disks were last looked at, for monitor.disk_check_seconds.
        self._disks_checked_at = float("-inf")
        self._failed_units: set[str] = set()
        # The units whose failure was said by the command they run (a backup, a task), which the
        # timeline recorded and nobody is told again.
        self._said_itself: set[str] = set()
        # NRestarts per unit at the previous scan: a crash loop is the count
        # growing, which one reading cannot show.
        self._restart_counts: dict[str, int] = {}

    def _load_config(self) -> MonitorConfig:
        """
        Read monitor settings from the global configuration.

        Returns:
            The settings, with defaults for anything unset.
        """
        get = self.global_config.get
        return MonitorConfig(
            enabled=get("monitor.enabled", False),
            scan_interval=int(get("monitor.scan_interval", DEFAULT_SCAN_INTERVAL)),
            cpu_threshold=float(get("monitor.cpu_threshold", DEFAULT_CPU_THRESHOLD)),
            memory_threshold=float(get("monitor.memory_threshold", DEFAULT_MEMORY_THRESHOLD)),
            notify=bool(get("monitor.notify", False)),
            watch_units=tuple(get("monitor.watch_units", []) or ()),
            retention_days=int(get("monitor.retention_days", DEFAULT_RETENTION_DAYS)),
            max_observations=int(get("monitor.max_observations", DEFAULT_MAX_OBSERVATIONS)),
            log_file=Path(get("monitor.log_file", str(paths.LOG_DIR / "monitor.log"))),
        )

    @property
    def store(self) -> Any:
        """The observation store, opened on first use."""
        if self._store is None:
            self._store = ObservationStore(
                verbose=self.verbose,
                max_observations=self.config.max_observations,
            )
        return self._store

    @property
    def notifier(self) -> Any:
        """The email notifier, built on first use."""
        if self._notifier is None:
            self._notifier = EmailNotifier(verbose=self.verbose)
        return self._notifier

    @property
    def event_notifier(self) -> Any:
        """The multi-channel notifier, built on first use."""
        if self._event_notifier is None:
            self._event_notifier = Notifier(self.global_config)
        return self._event_notifier

    @property
    def cert_manager(self) -> Any:
        """The certificate manager, built on first use."""
        if self._cert_manager is None:
            self._cert_manager = CertManager(verbose=self.verbose, runner=self.runner)
        return self._cert_manager

    @property
    def service_manager(self) -> Any:
        """The service manager, built on first use."""
        if self._service_manager is None:
            self._service_manager = ServiceManager(verbose=self.verbose, runner=self.runner)
        return self._service_manager

    def _managed_units(self) -> list[str]:
        """
        List the units Noust manages, from the service manager's one definition.

        Returns:
            Their names. Empty, and logged, when they cannot be listed: the
            extras in ``watch_units`` are still checked.
        """
        try:
            units = self.service_manager.managed_units()
        except (NoustError, OSError) as exc:
            self.logger.warning(f"Could not list the units Noust manages: {exc}")
            return []
        return [unit.name for unit in units]

    def watched_units(self) -> list[str]:
        """
        Name every unit a scan checks.

        Every unit Noust manages, read again each scan so an application
        deployed since is watched without a restart, then the extras in
        ``monitor.watch_units``. With only the extras, which default to none,
        the monitor watched nothing and ``unit_failed`` never fired.

        Returns:
            Unit names, each once.
        """
        units = [*self._managed_units(), *self.config.watch_units]
        return list(dict.fromkeys(unit.removesuffix(".service") for unit in units if unit))

    def _publish(self, build: Callable[[NotificationContext], Notification]) -> None:
        """
        Compose one observation and hand it to the multi-channel notifier.

        The daemon runs for months, so the configuration is re-read from disk
        first: an operator enabling notifications in the panel, or changing
        the language or the server's name, reaches the next scan without a
        restart. Delivery problems are the notifier's to log and skip; a scan
        must never fail because an endpoint is down.

        Args:
            build: Composes the notification from the context (language,
                server name, console URL); usually
                ``lambda ctx: compose_x(..., ctx)``.
        """
        try:
            self.global_config.reload()
        except (NoustError, OSError) as exc:
            self.logger.debug(f"Configuration reload before notification failed: {exc}")
        self.event_notifier.notify(build(NotificationContext.from_config(self.global_config)))

    def _journal_of(self, unit: str) -> str | None:
        """
        Read the last lines of a unit's journal for a failure notification.

        Best effort: the excerpt is the most useful part of a unit failure
        and never worth losing the notification over.

        Args:
            unit: The unit's name.

        Returns:
            The journal text, or None when it could not be read (a unit that
            is not Noust's own, or journalctl failing).
        """
        try:
            journal: str = self.service_manager.logs(unit, lines=JOURNAL_EXCERPT_LINES)
        except (NoustError, OSError) as exc:
            self.logger.debug(f"Could not read the journal of {unit} for a notification: {exc}")
            return None
        return journal

    def collect_metrics(self) -> ResourceMetrics:
        """
        Read the machine's resource counters.

        Returns:
            A point-in-time reading.

        Raises:
            MonitorError: When psutil is not installed.
        """
        return collect_resource_metrics()

    def check_services(self, units: list[str] | None = None) -> list[ServiceHealth]:
        """
        Ask systemd about the units being watched.

        Args:
            units: Units to check. Defaults to :meth:`watched_units`.

        Returns:
            One health record per unit.
        """
        watched = list(units if units is not None else self.watched_units())
        if not watched:
            return []
        return collect_service_health(
            watched, runner=self.runner, service_manager=self.service_manager
        )

    def scan_once(self, cpu_sample_interval: float = 0.0) -> list[ProcessObservation]:
        """
        Take one look at the process table and record what stands out.

        Nothing is terminated and nothing is deleted: the return value and the
        observation store are the entire effect of a scan.

        Args:
            cpu_sample_interval: Seconds to spend sampling CPU usage. Zero in
                the daemon loop, where the previous scan is the reference
                point; a fraction of a second for a one-shot scan, which would
                otherwise see 0% CPU for every process.

        Returns:
            The observations made, warnings first.

        Raises:
            MonitorError: When the process table cannot be read.
        """
        processes = list_processes(cpu_sample_interval=cpu_sample_interval)
        self.logger.debug(f"Scanned {len(processes)} processes")

        observations = observe_processes(
            processes,
            cpu_threshold=self.config.cpu_threshold,
            memory_threshold=self.config.memory_threshold,
        )

        if not observations:
            self.logger.debug("Nothing worth reporting")
            return []

        warnings = sum(1 for o in observations if o.severity == SEVERITY_WARNING)
        self.logger.info(
            f"Noted {len(observations)} process(es) ({warnings} warning(s)). "
            "Report only: no process was signalled."
        )
        for observation in observations:
            self.logger.debug(
                f"  {observation.severity}: {observation.process.name} "
                f"(PID {observation.process.pid}) - {observation.detail}"
            )

        stored: list[int] = []
        try:
            stored = self.store.save_many(observations) or []
        except NoustError as exc:
            self.logger.error(f"Failed to persist observations: {exc}")
        except OSError as exc:
            self.logger.error(f"Failed to persist observations: {exc}")

        # Only new rows are worth an email. The store collapses a process that
        # keeps doing the same thing into one row per window, and the report
        # follows it: otherwise one busy process is a mail every scan interval.
        if self.config.notify and stored:
            try:
                self.notifier.send_observation_alert(observations)
            except NoustError as exc:
                self.logger.error(f"Failed to send observation report: {exc}")

        return observations

    def _log_metrics(self) -> None:
        """
        Record a one-line resource summary, best effort.

        Readings are not persisted: a time series would grow without bound for
        a panel that only ever shows the current value. The line goes to debug
        unless something is close enough to hurting to be worth a journal entry.
        """
        try:
            metrics = self.collect_metrics()
        except MonitorError as exc:
            self.logger.debug(f"Resource metrics unavailable: {exc}")
            return

        threshold = self._disk_threshold()
        disks = ", ".join(f"{d.mountpoint} {d.percent:.0f}%" for d in metrics.disks)
        summary = (
            f"CPU {metrics.cpu_percent:.1f}% | RAM {metrics.memory_percent:.1f}% | "
            f"procs {metrics.process_count} | disks: {disks or 'n/a'}"
        )

        full_disks = [d for d in metrics.disks if d.percent >= threshold]
        if full_disks or metrics.memory_percent >= self.config.memory_threshold:
            self.logger.warning(summary)
        else:
            self.logger.debug(summary)

        # The disks are judged no more often than monitor.disk_check_seconds:
        # a slow check is a longer wait for the message, not a different one.
        now = self._clock()
        if now - self._disks_checked_at >= self._disk_check_seconds():
            self._disks_checked_at = now
            self._notify_full_disks(full_disks, metrics.disks)

    def _disk_threshold(self) -> float:
        """
        Returns:
            The percentage from which a disk is announced:
            ``monitor.disk_threshold``, :data:`DISK_ALERT_PERCENT` when unset or
            not a number.
        """
        try:
            value = float(self.global_config.get("monitor.disk_threshold", DISK_ALERT_PERCENT))
        except (TypeError, ValueError):
            return DISK_ALERT_PERCENT
        return value if 1 <= value <= 100 else DISK_ALERT_PERCENT

    def _disk_check_seconds(self) -> float:
        """
        Returns:
            The least seconds between two looks at the disks
            (``monitor.disk_check_seconds``; 0, every scan, by default).
        """
        try:
            return max(float(self.global_config.get("monitor.disk_check_seconds", 0) or 0), 0.0)
        except (TypeError, ValueError):
            return 0.0

    def _disk_renotify_seconds(self) -> float:
        """
        Returns:
            Seconds before a disk that stays over its threshold is announced
            again (``monitor.disk_renotify_hours``); 0 never reminds.
        """
        try:
            hours = float(
                self.global_config.get("monitor.disk_renotify_hours", DISK_RENOTIFY_HOURS) or 0
            )
        except (TypeError, ValueError):
            return 0.0
        return max(hours, 0.0) * 3600

    def _notify_full_disks(
        self, full_disks: Sequence[Any], all_disks: Sequence[Any] | None = None
    ) -> None:
        """
        Publish ``disk_threshold`` for disks newly over the line, and its end.

        Transition-based: a filesystem already announced stays silent until
        it drops under the threshold and crosses it again, so a full disk is
        one message, not one per scan interval. The drop is announced too,
        once, so the alert closes instead of hanging open.

        Args:
            full_disks: The disks at or over :data:`DISK_ALERT_PERCENT`.
            all_disks: Every disk the scan read, to tell a disk that dropped
                back under the line from one that is no longer mounted.
        """
        threshold = self._disk_threshold()
        reminder = self._disk_renotify_seconds()
        now = self._clock()
        for disk in full_disks:
            if disk.mountpoint in self._alerted_disks:
                announced = self._disk_announced_at.get(disk.mountpoint, now)
                if not reminder or now - announced < reminder:
                    continue
            self._disk_announced_at[disk.mountpoint] = now
            self._publish(
                partial(
                    compose_disk,
                    disk.mountpoint,
                    disk.percent,
                    threshold,
                    used_bytes=disk.used_bytes,
                    total_bytes=disk.total_bytes,
                    free_bytes=disk.free_bytes,
                )
            )
        still_full = {disk.mountpoint for disk in full_disks}
        for disk in all_disks if all_disks is not None else []:
            if disk.mountpoint in self._alerted_disks and disk.mountpoint not in still_full:
                self._publish(partial(compose_disk_recovered, disk.mountpoint, disk.percent))
        self._alerted_disks = still_full
        for mountpoint in set(self._disk_announced_at) - still_full:
            del self._disk_announced_at[mountpoint]

    def _cert_notification_state_path(self) -> Path:
        """
        Where the last calendar day each certificate was warned about lives.

        Returns:
            The injected override, or a sidecar next to the observation
            database.
        """
        if self._cert_state_path is not None:
            return self._cert_state_path
        return Path(self.store.db_path).parent / CERT_STATE_FILE_NAME

    def _read_cert_notification_state(self) -> dict[str, str]:
        """
        Read which certificates were already warned about today.

        A read, not routed through the filesystem seam: nothing here changes
        a file, and the seam exists for mutations `--dry-run` might need to
        refuse.

        Returns:
            Certificate name to the ISO date it was last warned about. Empty
            when the file has never been written or cannot be parsed - a
            corrupt sidecar means "warn again", not "never warn again".
        """
        path = self._cert_notification_state_path()
        try:
            raw = path.read_text()
        except FileNotFoundError:
            return {}
        except OSError as exc:
            self.logger.debug(f"Could not read certificate notification state {path}: {exc}")
            return {}
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def _write_cert_notification_state(self, state: dict[str, str]) -> None:
        """
        Persist which certificates were warned about today.

        Args:
            state: Certificate name to the ISO date it was last warned about.
        """
        path = self._cert_notification_state_path()
        try:
            get_fs().write_text(path, json.dumps(state), mode=SECRET_MODE)
        except OSError as exc:
            self.logger.warning(f"Could not persist certificate notification state {path}: {exc}")

    def _cert_warning_days(self) -> int:
        """
        Returns:
            The days left from which a certificate is announced
            (``monitor.cert_warning_days``), :data:`CERT_EXPIRY_WARNING_DAYS`
            when unset or not a number.
        """
        try:
            value = int(
                self.global_config.get("monitor.cert_warning_days", CERT_EXPIRY_WARNING_DAYS)
            )
        except (TypeError, ValueError):
            return CERT_EXPIRY_WARNING_DAYS
        return value if value >= 1 else CERT_EXPIRY_WARNING_DAYS

    def _check_certificates(self) -> None:
        """
        Publish ``cert_expiring`` for a certificate that is late to renew.

        Late is past the point where it is renewed, a third of its life, and under the operator's
        ceiling (``monitor.cert_warning_days``): :meth:`~noust.core.cert_life.CertLife.announces`.
        At most once per certificate per calendar day: the day a warning last
        went out for a given certificate is kept in a small sidecar (see
        :meth:`_cert_notification_state_path`), so restarting the daemon
        twice in one day does not resend the same warning twice, and a
        certificate still short on time the next day is warned about again.
        A renewal that succeeds removes the certificate from the expiring
        set on its own; nothing here has to notice the renewal happened.
        """
        try:
            certificates = self.cert_manager.list_certificates()
        except NoustError as exc:
            self.logger.debug(f"Could not list certificates for the expiry check: {exc}")
            return

        today = date.today()
        state = self._read_cert_notification_state()
        changed = False
        window = self._cert_warning_days()

        for cert in certificates:
            life = cert.life()
            days_left = life.days_left
            # A certificate is late when it is past its renewal point; the operator's ceiling
            # only says how late the monitor lets it get before it speaks (item 172).
            if days_left is None or not life.announces(window):
                continue
            if state.get(cert.name) == today.isoformat():
                continue

            # days_left is not None, so the certificate has an expiry date.
            self._publish(
                partial(
                    compose_certificate,
                    cert.name,
                    cert.domains or [cert.name],
                    cert.expiry or "",
                    days_left,
                )
            )
            state[cert.name] = today.isoformat()
            changed = True

        if changed:
            self._write_cert_notification_state(state)

    def _report_services(self) -> None:
        """
        Log every watched unit that failed, and announce the failure once.

        A failure is what :func:`unit_failure` says it is: ``failed``, a
        crash loop, or a stop that did not end in success. A unit stopped on
        purpose is not one. The ``unit_failed`` event goes out once per
        outage; a unit that stays down is not repeated every scan, and one
        that settles (:func:`_settled`) re-arms.
        """
        down: set[str] = set()
        # Only a unit that was announced, was read this scan and is settled has
        # recovered: one that was deleted (not-found) or not answered for is
        # not "running again", it is just gone from the picture.
        recovered: set[str] = set()
        said_itself: set[str] = set()
        restarts: dict[str, int] = {}
        for health in self.check_services():
            previous = self._restart_counts.get(health.unit)
            if health.restarts is not None:
                restarts[health.unit] = health.restarts

            if health.load_state == "not-found":
                self.logger.warning(f"Watched unit {health.unit} does not exist")
                continue

            failure = unit_failure(health, previous)
            if failure is None:
                if health.unit in self._failed_units:
                    if _settled(health, previous):
                        recovered.add(health.unit)
                    else:
                        down.add(health.unit)
                continue

            self.logger.warning(f"{failure.title}: {failure.detail}")
            if failure.kind != "crash_loop" and announces_its_own_failure(
                health.unit, health.result
            ):
                # The command this unit runs said how it ended (a backup's, a task's) before it
                # exited: saying it again is the second message of one failure. It is recorded for
                # the timeline, once, and no alert is open for a recovery to close.
                said_itself.add(health.unit)
                if health.unit not in self._said_itself:
                    self._remember_unit_event(
                        EVENT_UNIT_FAILED, health.unit, failure.detail, failure.kind
                    )
                continue
            down.add(health.unit)
            if health.unit not in self._failed_units:
                self._remember_unit_event(
                    EVENT_UNIT_FAILED, health.unit, failure.detail, failure.kind
                )
                # failure.title and .detail are the log's own words, always
                # English. The notification is composed fresh from
                # noust.core.messages, keyed by the same failure.kind, with
                # what systemd reported (the result, the exit status, the
                # journal) carried through as facts and evidence rather than
                # retranslated.
                grew = (
                    health.restarts - previous
                    if health.restarts is not None and previous is not None
                    else 0
                )
                journal = self._journal_of(health.unit)
                self._publish(
                    partial(
                        compose_unit_failure,
                        failure.kind,
                        health.unit,
                        result=health.result,
                        exit_status=health.exec_main_status,
                        restarts=health.restarts,
                        restarts_grew=grew,
                        journal=journal,
                    )
                )
        for unit in sorted(recovered):
            # It failed, was announced, and is running again: close the alert.
            self._remember_unit_event(EVENT_UNIT_RECOVERED, unit, f"{unit} is running again.")
            self._publish(partial(compose_unit_recovered, unit))
        self._failed_units = down
        self._said_itself = said_itself
        self._restart_counts = restarts

    def _reachability_state_file(self) -> Path:
        """
        Where the run of failed probes of each application is kept.

        Returns:
            The injected override, or a sidecar next to the observation
            database.
        """
        if self._reachability_state_path is not None:
            return self._reachability_state_path
        return Path(self.store.db_path).parent / REACHABILITY_STATE_FILE_NAME

    def _reachability_tracker(self) -> OutageTracker:
        """
        Load, once, what the previous scans knew about each application.

        A file that is missing or cannot be read means "start counting", never
        "stop watching".

        Returns:
            The tracker every scan feeds.
        """
        if self._reachability is None:
            path = self._reachability_state_file()
            data: object = None
            try:
                data = json.loads(path.read_text())
            except FileNotFoundError:
                pass
            except (OSError, json.JSONDecodeError) as exc:
                self.logger.debug(f"Could not read the reachability state {path}: {exc}")
            self._reachability = OutageTracker.from_dict(data)
        return self._reachability

    def _write_reachability_state(self, state: dict[str, Any]) -> None:
        """
        Persist each application's run of failed probes.

        Args:
            state: What :meth:`OutageTracker.to_dict` returned.
        """
        path = self._reachability_state_file()
        fs = get_fs()
        try:
            fs.write_text(path, json.dumps(state), mode=SECRET_MODE)
        except OSError as exc:
            self.logger.warning(f"Could not persist the reachability state {path}: {exc}")

    def _unit_state(
        self, domain: str, units: Sequence[str], health: dict[str, ServiceHealth]
    ) -> str:
        """
        Say whether an application's units are in a state worth asking it anything.

        Only an application whose units run is asked whether it answers. One
        stopped on purpose is nobody's outage, and one that failed or keeps
        restarting is ``unit_failed``'s to tell; probing either would say the
        same thing twice or say it about a stop the operator asked for.

        Args:
            domain: The application, for the log.
            units: The units that serve it now.
            health: What systemd reported about them this scan, by unit.

        Returns:
            ``running``: ask it. ``stopped``: stopped on purpose, or nothing
            runs for it. ``unwell``: failed, restarting, or systemd said
            nothing about it.
        """
        if not units:
            return "stopped"
        states: set[str] = set()
        for unit in units:
            reading = health.get(unit)
            if reading is None or not reading.active_state:
                self.logger.debug(f"systemd said nothing about {unit}; {domain} is not asked")
                states.add("unwell")
            elif reading.load_state == "not-found":
                states.add("stopped")
            elif reading.active_state == "inactive" and reading.result in ("", "success"):
                states.add("stopped")
            elif reading.active_state == "active" and reading.sub_state != "auto-restart":
                states.add("running")
            else:
                states.add("unwell")
        if "unwell" in states:
            return "unwell"
        return "stopped" if "stopped" in states else "running"

    def _check_reachability(self) -> None:
        """
        Announce an application that stopped answering, and when it answers again.

        ``unit_failed`` is systemd giving a unit up; this is the other kind of
        outage, the one with the unit active (a hung process, a Compose
        container that died, a port that changed), which nothing announced
        (owner item 58). Each application whose units run is asked what the
        health gate asks; :class:`OutageTracker` decides when a run of
        failures is an outage (three, spanning a minute) and when it is over
        (the first answer). A Compose stack that publishes no port is judged
        by its containers.

        Not asked, and so never announced: an application being changed (a
        deploy, an update or a job holds it), one stopped on purpose, one
        whose unit failed, and one with nothing to ask (a static site).
        """
        store = get_store()
        try:
            apps = store.list_apps()
        except (NoustError, sqlite3.Error) as exc:
            self.logger.warning(f"Could not list the applications to check they answer: {exc}")
            return
        tracker = self._reachability_tracker()
        before = tracker.to_dict()
        now = self._clock()
        tracker.keep_only({app.domain for app in apps})

        candidates = [app for app in apps if not app.is_static and not is_php_fpm(app)]
        serving: dict[str, list[str]] = {}
        for app in candidates:
            try:
                serving[app.domain] = self.service_manager.serving_units(app)
            except (NoustError, OSError) as exc:
                self.logger.warning(f"Could not tell which unit serves {app.domain}: {exc}")
        health = {
            reading.unit: reading
            for reading in self.check_services(
                sorted({unit for units in serving.values() for unit in units})
            )
        }

        askable: list[App] = []
        stopped_stacks: list[App] = []
        for app in candidates:
            if app.domain not in serving:
                continue
            state = self._unit_state(app.domain, serving[app.domain], health)
            if state == "stopped":
                tracker.forget(app.domain)
                if app.app_type == "docker-compose" and serving[app.domain]:
                    stopped_stacks.append(app)
                continue
            if state == "unwell":
                tracker.hold(app.domain)
                continue
            try:
                busy = busy_reason(app.domain, store, now=now)
            except (NoustError, OSError, sqlite3.Error) as exc:
                # Asking while a deploy might be running would measure the
                # deploy; not asking costs one round.
                self.logger.warning(f"Could not tell whether {app.domain} is being changed: {exc}")
                tracker.hold(app.domain)
                continue
            if busy is not None:
                self.logger.debug(f"{app.domain} is not asked whether it answers: {busy}")
                tracker.hold(app.domain)
                continue
            askable.append(app)

        probe = self._reachability_probe or partial(probe_application, runner=self.runner)
        if askable:
            with ThreadPoolExecutor(
                max_workers=min(REACHABILITY_PROBE_WORKERS, len(askable))
            ) as pool:
                pending = [(app, pool.submit(probe, app)) for app in askable]
                for app, future in pending:
                    try:
                        found = future.result()
                    except (NoustError, OSError) as exc:
                        # What could not be found out counts for nothing: neither
                        # a failure nor an answer.
                        self.logger.warning(f"Could not check whether {app.domain} answers: {exc}")
                        continue
                    self._record_probe(tracker, app.domain, found, now)

        after = tracker.to_dict()
        if after != before:
            self._write_reachability_state(after)

        self._check_outside_units(stopped_stacks, serving, {app.domain for app in apps})

    def _outside_state_file(self) -> Path:
        """
        Where the stacks already announced as running outside their units are kept.

        Returns:
            A sidecar next to the reachability one.
        """
        return self._reachability_state_file().with_name(OUTSIDE_UNITS_STATE_FILE_NAME)

    def _announced_outside(self) -> set[str]:
        """
        Read which stacks were announced as running outside their units.

        Returns:
            Their domains; empty when nothing was announced or the file
            cannot be read, which at worst announces one again.
        """
        path = self._outside_state_file()
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            return set()
        except (OSError, json.JSONDecodeError) as exc:
            self.logger.debug(f"Could not read {path}: {exc}")
            return set()
        if not isinstance(data, list):
            return set()
        return {str(domain) for domain in data}

    def _check_outside_units(
        self, stopped_stacks: list[App], serving: dict[str, list[str]], known: set[str]
    ) -> None:
        """
        Announce, once, a Compose stack whose containers run while its unit is stopped.

        Someone ran ``docker compose up -d`` by hand (item 73): the site
        serves, so it is no outage, but Noust is not supervising it and a
        reboot may not bring it back. One ``docker ps`` covers every stack
        whose unit is stopped (and one ``docker inspect`` the restart policy of what runs, which
        decides what a reboot does); none is run when there is no such stack.
        Announced once per episode: a stack is announced again only after it
        stopped running outside its unit.

        Args:
            stopped_stacks: Stacks whose units are stopped on purpose.
            serving: The units that serve each application.
            known: Every application's domain, to forget the deleted ones.
        """
        from noust.deployers.compose_reclaim import OutsideStack, outside_stacks

        before = self._announced_outside()
        outside: dict[str, OutsideStack] = {}
        if stopped_stacks:
            try:
                outside = outside_stacks(stopped_stacks, runner=self.runner)
            except NoustError as exc:
                # Not knowing is not a change: what was announced stays so.
                self.logger.warning(f"Could not ask Docker which stacks run: {exc}")
                return
        announced = {domain for domain in before if domain in outside and domain in known}
        for domain, stack in sorted(outside.items()):
            if domain in announced:
                continue
            unit = (serving.get(domain) or [domain])[0]
            self.logger.warning(
                f"{domain} runs outside its unit {unit}: {', '.join(stack.containers)} run while "
                f"the unit is stopped; hand it back with: noust app reclaim {domain}"
            )
            self._publish(
                partial(
                    compose_app_outside_unit,
                    domain,
                    unit=unit,
                    containers=stack.containers,
                    reboot=stack.reboot,
                )
            )
            announced.add(domain)
        if announced != before:
            path = self._outside_state_file()
            fs = get_fs()
            try:
                fs.write_text(path, json.dumps(sorted(announced)), mode=SECRET_MODE)
            except OSError as exc:
                self.logger.warning(f"Could not persist {path}: {exc}")

    def _record_probe(
        self, tracker: OutageTracker, domain: str, found: AppProbe | None, now: float
    ) -> None:
        """
        Feed one probe to the tracker and announce what it decides.

        Args:
            tracker: The outage rule.
            domain: The application.
            found: What the probe found, or None when there was nothing to ask.
            now: Epoch seconds of this scan.
        """
        if found is None:
            tracker.forget(domain)
            return
        if found.ok:
            recovery = tracker.succeed(domain, now=now)
            if recovery is not None:
                self.logger.info(f"{domain} answers again after {recovery.down_for_s:.0f}s")
                self._publish(
                    partial(
                        compose_app_recovered,
                        domain,
                        down_for_s=recovery.down_for_s,
                        containers=found.containers,
                    )
                )
            return
        self.logger.warning(f"{domain} does not answer: {found.detail}")
        outage = tracker.fail(domain, found.detail, now=now)
        if outage is not None:
            self._publish(
                partial(
                    compose_app_unreachable,
                    domain,
                    since=datetime.fromtimestamp(outage.since, tz=timezone.utc),
                    probe=outage.probe,
                    containers=found.containers,
                )
            )

    def _watch_services(self) -> WatchServices:
        """
        Returns:
            What the monitor lends the checks that run on a clock of their own.
        """
        if self._notification_state is None:
            self._notification_state = NotificationState()
        return WatchServices(
            publish=self._publish,
            state=self._notification_state,
            runner=self.runner,
            config=self.global_config,
            clock=self._clock,
        )

    def _run_watches(self) -> None:
        """
        Run the checks whose time has come: cron jobs, backups that did not
        run, updates waiting and tokens about to expire.

        A watch that fails is logged and waits for its next turn; it never
        stops the scan (:func:`~noust.monitor.watches.run_due`).
        """
        try:
            ran = run_due(self._watches, self._watch_services())
        except (sqlite3.Error, OSError, NoustError) as exc:
            self.logger.warning(f"The monitor's checks could not run: {exc}")
            return
        if ran:
            self.logger.debug(f"Ran the checks: {', '.join(ran)}")

    def _evaluate_alerts(self) -> None:
        """
        Judge the user-defined alert rules against the recorded history.

        Not asked while nothing records the history: the rules read it, and a
        gap is not a calm.
        """
        try:
            if self._alert_engine is None:
                from noust.monitor.collector import open_store

                metrics = self._metrics.store if self._metrics is not None else open_store()
                self._alert_engine = AlertEngine(
                    AlertRules(), metrics, self._publish, clock=self._clock
                )
            report = self._alert_engine.evaluate()
        except (sqlite3.Error, OSError, NoustError) as exc:
            self.logger.warning(f"The alert rules could not be evaluated: {exc}")
            return
        if report.fired or report.resolved:
            self.logger.info(
                f"Alert rules: {report.fired} fired, {report.resolved} cleared, "
                f"{report.announced} announced"
            )

    def _deliver_due(self) -> None:
        """
        Try again the notifications that failed for a reason that may pass,
        and release those the quiet hours held.
        """
        sweep = getattr(self.event_notifier, "deliver_due", None)
        if sweep is None:
            return
        try:
            self.global_config.reload()
        except (NoustError, OSError) as exc:
            self.logger.debug(f"Configuration reload before delivering failed: {exc}")
        report = sweep()
        if report.delivered or report.retried or report.failed:
            self.logger.info(
                f"Notifications: {report.delivered} delivered late, {report.retried} "
                f"waiting, {report.failed} given up"
            )

    def run(self) -> None:
        """
        Observe the machine until :meth:`stop` is called.

        Scans, resource metrics and service checks all happen once per
        interval; old observations are purged hourly as they age out.
        """
        self._running = True
        interval = max(MIN_SCAN_INTERVAL, self.config.scan_interval)
        self.logger.info(f"Starting process monitor (scan every {interval}s, report only)")
        self._start_metrics()
        # The build units a process killed mid-build left behind.
        from noust.deployers.helpers.sandbox import sweep_at_start

        sweep_at_start()
        # On a central, every node is asked whether it answers while this
        # daemon runs, so an outage is announced with no console open.
        from noust.fleet.probe import start_probe

        fleet_probe = start_probe(daemon=True)

        try:
            while self._running:
                try:
                    self._log_metrics()
                    self._report_services()
                    self._check_reachability()
                    self._check_certificates()
                    self._run_watches()
                    self._evaluate_alerts()
                    self._deliver_due()
                    self._refresh_security_report()
                    self._run_network_maintenance()
                    self.scan_once()
                except NoustError as exc:
                    self.logger.error(f"Scan failed: {exc}")
                except OSError as exc:
                    self.logger.error(f"Scan failed to read the system: {exc}")

                self._purge_old_observations()

                for _ in range(interval):
                    if not self._running:
                        break
                    time.sleep(1)
        finally:
            fleet_probe.stop()
            self._stop_metrics()

        self.logger.info("Process monitor stopped")

    def _remember_unit_event(
        self, kind: str, unit: str, detail: str, reason: str | None = None
    ) -> None:
        """
        Keep a unit's failure or recovery beside the metrics it explains.

        The timeline of an interval (:mod:`noust.managers.timeline`) reads it
        back; the notification is not a record. Best effort: a database that
        cannot be written must not cost the announcement.

        Args:
            kind: ``unit_failed`` or ``unit_recovered``.
            unit: The unit.
            detail: The monitor's own sentence.
            reason: The failure's kind.
        """
        if self._metrics is None:
            return
        try:
            self._metrics.store.record_monitor_event(kind, unit, detail=detail, reason=reason)
        except (sqlite3.Error, OSError) as exc:
            self.logger.warning(f"Could not keep the {kind} event of {unit}: {exc}")

    def _start_metrics(self) -> None:
        """
        Start recording the metrics history, which this daemon hosts.

        The history used to be recorded by the console, so it stopped whenever
        the console did. It is recorded here now, in the daemon that runs for
        as long as the server does. A failure to open the database is logged and
        the monitor carries on: observing must not depend on charting.
        """
        try:
            if self._metrics is None:
                self._metrics = create_collector("daemon")
            self._metrics.start()
        except (OSError, sqlite3.Error, NoustError) as exc:
            self.logger.error(f"Metrics history is not being recorded: {exc}")
            self._metrics = None
            return
        self.logger.info("Recording the metrics history")

    def _stop_metrics(self) -> None:
        """Stop the metrics collector, handing its lease over."""
        if self._metrics is not None:
            self._metrics.stop()

    def stop(self) -> None:
        """Ask the monitor loop to finish the current interval and exit."""
        self._running = False

    def _refresh_security_report(self) -> None:
        """
        Have the hardening checks run when their report is missing, stale or old.

        So the Security tab has a report nobody had to ask for: hourly, and
        within a scan of a change made to sshd or the firewall. The checks run
        in a transient unit of their own (see
        :func:`~noust.managers.server.security_checks.refresh_command`): this
        daemon's sandbox is read-only for the tools they run.
        """
        from noust.managers.server import security_checks

        now = time.time()
        if now - self._security_started < SECURITY_RETRY_SECONDS:
            return
        report = security_checks.cached_report()
        if report is not None and not report.due(now):
            return
        self._security_started = now
        result = self.runner.run(security_checks.refresh_command(), timeout=60)
        if not result.success:
            self.logger.warning(
                "Could not start the security checks: "
                + ((result.stderr or result.stdout).strip() or f"exit {result.exit_code}")
            )

    def _run_network_maintenance(self) -> None:
        """
        Have the network's hourly upkeep run when it has something to do.

        The monitor is sandboxed read-only for the web server's files, so a transient
        unit does the work (see :mod:`noust.managers.network_maintenance`). Asked once an
        hour and only started when a record is waiting to be swept or Cloudflare's
        ranges, which a site trusts, are a week old.
        """
        from noust.managers import network_maintenance

        now = time.monotonic()
        if now - self._network_checked < network_maintenance.CHECK_INTERVAL_SECONDS:
            return
        self._network_checked = now
        if not network_maintenance.work_due():
            return
        result = self.runner.run(network_maintenance.refresh_command(), timeout=60)
        if not result.success:
            self.logger.warning(
                "Could not start the network maintenance: "
                + ((result.stderr or result.stdout).strip() or f"exit {result.exit_code}")
            )

    def _purge_old_observations(self) -> None:
        """
        Drop observations past the retention window, best effort.

        Throttled: with a 60 second interval this would otherwise be 1.440
        DELETE statements a day to remove rows that age out once.
        """
        now = time.monotonic()
        if now - self._last_purge < PURGE_INTERVAL_SECONDS:
            return
        self._last_purge = now

        try:
            self.store.purge_older_than(self.config.retention_days)
            self.store.enforce_limit()
        except NoustError as exc:
            self.logger.debug(f"Retention purge skipped: {exc}")
        except OSError as exc:
            self.logger.debug(f"Retention purge skipped: {exc}")

    @property
    def unit_path(self) -> Path:
        """Path of the systemd unit this monitor installs."""
        return SYSTEMD_DIR / f"{self.SERVICE_NAME}.service"

    def _noust_executable(self) -> str:
        """
        Locate the noust entry point for the unit's ExecStart.

        systemd has no PATH of its own, so a relative command in a unit file is
        a service that fails to start.

        Returns:
            An absolute path to the noust executable.

        Raises:
            MonitorError: When noust cannot be found on PATH.
        """
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if not directory:
                continue
            candidate = Path(directory) / paths.NAME
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate.resolve())

        raise MonitorError(
            "Could not find the noust executable to reference from the systemd unit",
            details="Install Noust system-wide (the distribution package, or pip install "
            "as root) before installing the service.",
        )

    def _unit_content(self) -> str:
        """
        Render the systemd unit.

        Returns:
            The unit file body.

        Raises:
            MonitorError: When the noust executable cannot be located.
        """
        noust_path = unit_command(self._noust_executable())

        return f"""# Noust process monitor and metrics recorder
# {paths.UNIT_MARKER}. Do not edit; reinstall with: noust monitor install

[Unit]
Description=Noust process and resource monitor
Documentation=https://github.com/Perkybeet/noust
After=network.target

[Service]
Type=simple
# Root without User=root: with NoNewPrivileges and a narrowed capability set,
# systemd 255 starts a User= service without CAP_SETUID (see noust-web).
Environment=HOME=/root USER=root LOGNAME=root
ExecStart={noust_path} monitor run
Restart=always
RestartSec=30
# The same number of open files as the console's unit (issue 19: the system's default of 1024 is
# what a console ran out of).
LimitNOFILE={descriptors.SERVICE_LIMIT}
# It samples every few seconds for as long as the server runs: it must never
# compete with the applications it is measuring.
Nice=10

# The monitor only reads the system, and writes its own databases; deny it the
# ability to do anything else.
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=read-only
# Its own writable /tmp: strict leaves /tmp and /var/tmp read-only, and SQLite
# spills a large sort into a temporary file there ("disk I/O error" otherwise).
PrivateTmp=true
# StateDirectory and LogsDirectory rather than ReadWritePaths: systemd creates
# these before the unit starts and adds them to the writable set itself.
# ReadWritePaths does neither, so on a machine where /var/lib/noust did not
# exist yet - which is every machine that installed the monitor before it had
# ever written a database - mounting the namespace failed outright. The unit
# exited 226/NAMESPACE and systemd restarted it every 30 seconds forever: one
# production server was found at 2379 consecutive failures, with the monitor
# never having run once.
StateDirectory={paths.NAME}
LogsDirectory={paths.NAME}
# The audit log, its key and its lock live in the configuration directory
# (3.0's web-audit.log, one chain with the console's), and 'monitor run' is on
# record like every command: without this, strict makes every event it writes
# fail with EROFS. The '-' makes a missing directory no error: it is created
# by the first command that records anything, 'noust monitor install' included.
ReadWritePaths=-{paths.config_dir()}
{self._store_paths()}PrivateDevices=true
RestrictSUIDSGID=true

StandardOutput=journal
StandardError=journal
SyslogIdentifier={self.SERVICE_NAME}

[Install]
WantedBy=multi-user.target
"""

    def _store_paths(self) -> str:
        """
        Write the lines that let the unit write the store where it is.

        StateDirectory covers a store in the state directory. One that never left the user's
        directory is read-only to a unit that does not open it, and the monitor failed on every
        write with "OSError: [Errno 30] Read-only file system" (item 229).

        Returns:
            The lines, ending in a newline, or nothing when the store is in the state directory,
            cannot be found or lives in a path a unit cannot carry.
        """
        try:
            directory = store_directory(get_store().db_path, paths.state_dir())
        except (NoustError, OSError, sqlite3.Error) as exc:
            self.logger.debug(f"The store was not found for the unit: {exc}")
            return ""
        line = None if directory is None else read_write_line(directory)
        if line is None:
            return ""
        return (
            "# The store is not in the state directory: its directory, and not only the file,\n"
            "# because SQLite makes its write-ahead log beside it.\n"
            f"{line}\n"
        )

    def install_service(self) -> bool:
        """
        Write the systemd unit and reload systemd.

        Returns:
            True when the unit was installed.

        Raises:
            MonitorError: When the unit cannot be written or systemd refuses.
        """
        if not write_file(self.unit_path, self._unit_content(), mode=0o644):
            raise MonitorError(
                f"Failed to write {self.unit_path}",
                details="Installing a systemd unit requires root: run with sudo.",
            )
        self._forget_declined()

        result = self.runner.run(["systemctl", "daemon-reload"], timeout=SYSTEMCTL_TIMEOUT)
        if not result.success:
            raise MonitorError(
                "systemd rejected the reload after installing the monitor unit",
                details=result.stderr or result.stdout,
            )

        self.logger.success(f"Monitor service installed: {self.unit_path}")
        return True

    def _systemctl(self, *args: str, action: str) -> bool:
        """
        Run a systemctl subcommand against the monitor unit.

        Args:
            args: Arguments after ``systemctl``.
            action: Human-readable action, used in the error message.

        Returns:
            True when systemctl succeeded.

        Raises:
            MonitorError: When systemctl failed.
        """
        result = self.runner.run(["systemctl", *args], timeout=SYSTEMCTL_TIMEOUT)
        if not result.success:
            raise MonitorError(
                f"Failed to {action} the monitor service",
                details=result.stderr or result.stdout or f"systemctl exited {result.exit_code}",
            )
        return True

    def enable_service(self) -> bool:
        """
        Enable the monitor unit and start it now.

        Returns:
            True when systemd accepted the change.

        Raises:
            MonitorError: When systemctl failed.
        """
        self._systemctl("enable", "--now", self.SERVICE_NAME, action="enable")
        self._forget_declined()
        self.logger.success("Monitor service enabled and started")
        return True

    def disable_service(self) -> bool:
        """
        Disable the monitor unit and stop it now.

        Returns:
            True when systemd accepted the change.

        Raises:
            MonitorError: When systemctl failed.
        """
        self._systemctl("disable", "--now", self.SERVICE_NAME, action="disable")
        self._remember_declined()
        self.logger.success("Monitor service disabled and stopped")
        return True

    def start_service(self) -> bool:
        """
        Start the monitor unit without enabling it at boot.

        Returns:
            True when systemd accepted the change.

        Raises:
            MonitorError: When systemctl failed.
        """
        self._systemctl("start", self.SERVICE_NAME, action="start")
        self.logger.success("Monitor service started")
        return True

    def stop_service(self) -> bool:
        """
        Stop the monitor unit without disabling it at boot.

        Returns:
            True when systemd accepted the change.

        Raises:
            MonitorError: When systemctl failed.
        """
        self._systemctl("stop", self.SERVICE_NAME, action="stop")
        self.logger.success("Monitor service stopped")
        return True

    def uninstall_service(self) -> bool:
        """
        Stop the monitor unit and delete the unit file Noust wrote.

        Returns:
            True when the unit is gone.

        Raises:
            MonitorError: When systemd refuses the reload.
        """
        # Disabling a unit that is already gone is not an error worth failing on.
        self.runner.run(
            ["systemctl", "disable", "--now", self.SERVICE_NAME],
            timeout=SYSTEMCTL_TIMEOUT,
        )

        # The only file this package ever deletes: a constant path, written by
        # install_service, removed on explicit operator request. Nothing here is
        # derived from observed process data.
        if self.unit_path.exists() and not remove_file(self.unit_path):
            raise MonitorError(
                f"Failed to delete {self.unit_path}",
                details="Removing a systemd unit requires root: run with sudo.",
            )

        result = self.runner.run(["systemctl", "daemon-reload"], timeout=SYSTEMCTL_TIMEOUT)
        if not result.success:
            raise MonitorError(
                "systemd rejected the reload after removing the monitor unit",
                details=result.stderr or result.stdout,
            )

        self._remember_declined()
        self.logger.success("Monitor service uninstalled")
        return True

    @property
    def declined_path(self) -> Path:
        """Where "the operator turned the monitor off" is remembered."""
        if self._declined_path is not None:
            return self._declined_path
        return paths.state_dir() / DECLINED_MARKER_NAME

    def _remember_declined(self) -> None:
        """
        Record that an operator turned the monitor off.

        A package upgrade installs the monitor by default; this is what makes
        it leave a monitor that was removed alone, the way a disabled unit
        already is.
        """
        try:
            get_fs().write_text(self.declined_path, "turned off by an operator\n", mode=0o644)
        except OSError as exc:
            self.logger.warning(f"Could not record that the monitor was turned off: {exc}")

    def _forget_declined(self) -> None:
        """Forget that an operator turned the monitor off: they just turned it on."""
        if self.declined_path.exists() and not remove_file(self.declined_path):
            self.logger.warning(f"Could not remove {self.declined_path}")

    def install_by_default(self) -> str:
        """
        Install and start the monitor when a package puts Noust on a server.

        The metrics history is recorded by the monitor, so a server should have
        it without the operator having to know: the package calls this on
        install and on upgrade. It never overrides a decision:

        - a monitor already installed is left as it is, enabled or disabled;
        - one an operator disabled or removed stays off (:meth:`declined_path`);
        - one that ran here before and is gone stays gone
          (:meth:`_ran_here_before`): 3.0's ``noust monitor uninstall`` left
          no marker, and the first upgrade to 3.1 must not read its absence
          as "never had one";
        - a machine without systemd (a container, a chroot) has nothing to
          install into.

        Returns:
            What happened: ``enabled``, ``installed`` (the unit is there),
            ``declined``, ``removed`` (it ran here before; now remembered as
            declined), ``no_systemd`` or ``no_psutil``.

        Raises:
            MonitorError: When the unit cannot be written or started.
        """
        if not SYSTEMD_RUNTIME_DIR.is_dir():
            return "no_systemd"
        if self.unit_path.exists():
            return "installed"
        if self.declined_path.exists():
            return "declined"
        if self._ran_here_before():
            self._remember_declined()
            return "removed"
        try:
            import psutil  # noqa: F401
        except ImportError:
            return "no_psutil"
        self.install_service()
        self.enable_service()
        return "enabled"

    def _ran_here_before(self) -> bool:
        """
        Whether a monitor ran on this server before and has since been removed.

        Asked only when there is no unit and no marker. The journal keeps the
        lines a monitor unit wrote after the unit file is deleted; and only a
        running monitor writes observations. Both are read, never changed. A
        journal rotated away and a monitor that never flagged a process leave
        no evidence: ``touch`` the marker (:meth:`declined_path`) to keep such
        a server's monitor off.

        Returns:
            True when either says a monitor ran here.
        """
        result = self.runner.run(
            [
                "journalctl",
                "--unit",
                f"{self.SERVICE_NAME}.service",
                "--lines",
                "1",
                "--quiet",
                "--no-pager",
                "--output",
                "cat",
            ],
            timeout=SYSTEMCTL_TIMEOUT,
        )
        if result.success and result.stdout.strip():
            return True
        return self._has_observations()

    def _has_observations(self) -> bool:
        """
        Whether the observation store holds anything a monitor recorded.

        Returns:
            True when it has at least one observation. A missing or
            unreadable file is no evidence either way.
        """
        path = self._store.db_path if self._store is not None else default_observations_path()
        if not path.is_file():
            return False
        try:
            connection = sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True)
            try:
                return (
                    connection.execute("SELECT 1 FROM observations LIMIT 1").fetchone() is not None
                )
            finally:
                connection.close()
        except sqlite3.Error as exc:
            self.logger.debug(f"Could not read {path}: {exc}")
            return False

    def get_service_status(self) -> dict[str, Any]:
        """
        Report what systemd knows about the monitor unit.

        Returns:
            Keys: installed, enabled, active, pid, uptime.
        """
        status: dict[str, Any] = {
            "installed": self.unit_path.exists(),
            "enabled": False,
            "active": False,
            "pid": None,
            "uptime": None,
        }
        if not status["installed"]:
            return status

        enabled = self.runner.run(
            ["systemctl", "is-enabled", self.SERVICE_NAME],
            timeout=SYSTEMCTL_TIMEOUT,
        )
        status["enabled"] = enabled.output in ("enabled", "enabled-runtime")

        active = self.runner.run(
            ["systemctl", "is-active", self.SERVICE_NAME],
            timeout=SYSTEMCTL_TIMEOUT,
        )
        status["active"] = active.output in ("active", "activating")

        shown = self.runner.run(
            [
                "systemctl",
                "show",
                self.SERVICE_NAME,
                "--property=MainPID,ActiveEnterTimestamp,ActiveState",
            ],
            timeout=SYSTEMCTL_TIMEOUT,
        )
        for line in shown.output.splitlines():
            key, _, value = line.partition("=")
            value = value.strip()
            if key == "MainPID" and value.isdigit() and value != "0":
                status["pid"] = int(value)
            elif key == "ActiveEnterTimestamp" and value:
                status["uptime"] = value
            elif key == "ActiveState" and value.lower() in ("active", "activating"):
                status["active"] = True

        return status
