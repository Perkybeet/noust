# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Making Noust's own copy of the console's packages again on a server whose console may be running.

:func:`noust.core.web_stack.renew_environment` builds, tries and puts the new copy live without
touching the console that runs: that console keeps the files it imported and starts using the new
copy the next time it starts. This adds what needs to know about the console, which the core layer
does not: how it runs, and restarting it where an update that already restarts it asks for it. A
console that does not come back on the new copy is put back on the one it had and restarted on
that, so a renewal never leaves the console down.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from noust.core import web_stack
from noust.core.exceptions import NoustError, ServiceError
from noust.core.fs import FileSystem
from noust.core.runner import CommandRunner
from noust.core.server_text import say
from noust.managers import console_service

log = logging.getLogger(__name__)

RunMode = Literal["service", "daemon", "none"]

#: What an update of Noust gives as the reason of the renewal it runs: it is recorded with the
#: command, and says that nobody typed it.
RENEW_REASON = "noust-self-update"

#: Seconds systemd waits for the renewal that follows an update: pip may take
#: :data:`~noust.core.web_stack.INSTALL_TIMEOUT` and the trial
#: :data:`~noust.core.web_stack.PROBE_TIMEOUT`, and the unit's default is 90 seconds.
RENEW_TIMEOUT = 1500

#: What may stand in a command that systemd reads: it expands ``%`` and ``$``, splits on ``;`` and
#: reads quotes, so a token that holds any of those is never put in the line.
_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9_./=:+@,-]+")


@dataclass(frozen=True)
class RenewalReport:
    """
    What renewing the copy did, and what it means for the console.

    Attributes:
        renewal: What was done to the copy.
        mode: How the console runs: ``service`` (``noust-web.service``), ``daemon`` (started in the
            background by hand) or ``none``. A console that runs keeps the previous copy until it
            restarts.
        restarted: Whether the console was restarted, and so runs on the new copy.
    """

    renewal: web_stack.Renewal
    mode: RunMode
    restarted: bool = False


def renew(
    *,
    restart: bool = False,
    dry_run: bool = False,
    runner: CommandRunner | None = None,
    fs: FileSystem | None = None,
    on_step: Callable[[str], None] | None = None,
    verbose: bool = False,
) -> RenewalReport:
    """
    Make the copy again and, if asked, restart the console on it.

    Args:
        restart: Restart the console when it runs as a service and the copy changed. Only for what
            already restarts it (an update of Noust); outside that the operator chooses when.
        dry_run: Say what would be done and change nothing.
        runner: Runs pip and the trial; the process-wide one by default.
        fs: Changes the directory; the process-wide one by default.
        on_step: Told what is being done.
        verbose: Whether to log verbosely.

    Returns:
        What was done.

    Raises:
        DependencyError: The copy could not be made; the one there was is as it was.
        ServiceError: The console did not come back on the new copy. The previous copy was put
            back and the console restarted on it.
    """
    renewal = web_stack.renew_environment(runner=runner, fs=fs, dry_run=dry_run, on_step=on_step)
    mode: RunMode = "none" if dry_run else console_service.console_run_mode(verbose)
    if dry_run or not renewal.changed or not restart or mode != "service":
        return RenewalReport(renewal, mode)
    (on_step or (lambda _text: None))("Restarting the console on the new packages")
    try:
        console_service.restart_console_service(verbose)
    except NoustError as exc:
        _go_back(renewal, exc, fs=fs, verbose=verbose)
    return RenewalReport(renewal, mode, restarted=True)


def _go_back(
    renewal: web_stack.Renewal, failure: NoustError, *, fs: FileSystem | None, verbose: bool
) -> None:
    """
    Put the previous copy back after a console that did not come back, and restart it on that.

    Args:
        renewal: The renewal whose copy the console did not start on.
        failure: What the restart said.
        fs: Writes the marker.
        verbose: Whether to log verbosely.

    Raises:
        ServiceError: Always: the renewal did not serve, with what the console said.
    """
    said = failure.output or failure.message
    if renewal.previous is not None:
        web_stack.activate_generation(
            renewal.previous,
            fs=fs,
            stamps=renewal.previous_stamps,
            lock_digest=renewal.previous_lock,
        )
        try:
            console_service.restart_console_service(verbose)
        except NoustError as again:
            log.error("The console did not start on the previous packages either: %s", again)
            said = f"{said}\n{again.output or again.message}"
    raise ServiceError.from_text(
        say("web_stack.restart_failed", unit=console_service.WEB_UNIT), output=said
    ) from failure


def update_renewal(*, restart: bool) -> tuple[str, ...] | None:
    """
    Say the command an update of Noust runs after its installation to renew the copy.

    It is the same command an operator types, so there is one way to renew: ``noust web install
    --renew``, run by the interpreter that is doing the update (the new code is on disk by the
    time it runs). It exists only where the console runs on Noust's own copy; a server whose own
    packages suffice, or that has no copy, updates as it always did.

    Args:
        restart: Restart the console on the new copy. For an installation whose package already
            restarted it (apt, dnf, yum, zypper), which then ran on the previous one; the others
            are restarted after the update ends, and find the new copy live.

    Returns:
        The argv, or None when there is nothing to renew.
    """
    if web_stack.environment_state().state not in ("ready", "incomplete", "other_python"):
        return None
    if web_stack.distribution_verdict().valid:
        return None
    argv = [sys.executable, "-m", "noust", "web", "install", "--renew"]
    if restart:
        argv.append("--restart")
    return (*argv, "--reason", RENEW_REASON)


def exec_line(argv: Sequence[str]) -> str | None:
    """
    Write a command as the line of a unit's ``ExecStopPost``, failure ignored.

    Args:
        argv: The command; its program an absolute path.

    Returns:
        ``-/usr/bin/python3 -m noust web install --renew``, or None when any token holds what
        systemd would read as something else (a space, a quote, ``%``, ``$``, ``;``): a path an
        operator chose must never become a second command. The leading dash is what keeps a
        renewal that failed from making a successful update a failed one.
    """
    if not argv or not argv[0].startswith("/"):
        return None
    if not all(_PLAIN_TOKEN.fullmatch(token) for token in argv):
        return None
    return "-" + " ".join(argv)
