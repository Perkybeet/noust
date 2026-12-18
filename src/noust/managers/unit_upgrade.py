# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What ``noust setup units`` writes again in the units an earlier version left, without restarting.

Two things, both about a unit that loads an application's variables: a one-time task's settle
line, which ran as root with them (:meth:`CronManager.move_settle_hooks`), and every
``EnvironmentFile=`` of an application's file, which systemd read as root
(:mod:`noust.core.unit_env_guard`). The packages run it at the update and the console when it
starts, for an installation nobody updates through a package.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from noust.core.exceptions import NoustError
from noust.core.unit_env_guard import guard_units, unreadable

_log = logging.getLogger(__name__)


@dataclass
class UnitsWritten:
    """
    What a pass wrote again.

    Attributes:
        settled: The one-time tasks that now settle from a unit of their own.
        guarded: The units that now load an application's files through copies (or, with
            ``remove``, directly again).
        unreadable: The unit, file and reason of each file whose copy is not made: that unit
            will not start until the file is put right.
    """

    settled: list[str] = field(default_factory=list)
    guarded: list[str] = field(default_factory=list)
    unreadable: list[tuple[str, str, str]] = field(default_factory=list)


def bring_up_to_date(*, remove: bool = False) -> UnitsWritten:
    """
    Write the units again and tell systemd, starting and stopping nothing.

    Args:
        remove: Make every unit load its files directly again, before going back to a version
            earlier than 4.4.

    Returns:
        What was written.
    """
    from noust.managers.cron_manager import CronManager
    from noust.managers.service_manager import ServiceManager

    services = ServiceManager()
    written = UnitsWritten()
    if not remove:
        written.settled = CronManager().move_settle_hooks()
    written.guarded = guard_units(services.fs, services.SYSTEMD_DIR, remove=remove)
    if written.guarded:
        services.daemon_reload()
    if not remove:
        written.unreadable = unreadable(services.SYSTEMD_DIR)
    return written


def at_console_start() -> None:
    """Make a pass when the console starts; a failure is a line of the log, never a console that does not."""
    try:
        written = bring_up_to_date()
    except (NoustError, OSError) as exc:
        _log.warning("The units of an earlier version were not written again: %s", exc)
        return
    if written.settled or written.guarded:
        _log.info(
            "Units written again: %s",
            ", ".join([*written.settled, *written.guarded]),
        )
    for unit, source, reason in written.unreadable:
        _log.warning("%s will not start until %s is put right: %s", unit, source, reason)
