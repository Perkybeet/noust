# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether two builds on this server can see each other, and what Noust does when they could.

Every build runs as the same account, ``noust-build``, and ``PrivateUsers=yes`` puts each in a user
namespace of its own, so one cannot read another's ``/proc`` (its environment, its memory). Where
the kernel gives no user namespace (``user.max_user_namespaces=0``, a seccomp filter of the machine
or of the container Noust runs in), systemd 249 to 257 fail the unit with ``217/USER`` instead of
running it: measured, every build would stop. So the first sandboxed command of each build is
preceded by :func:`check`, which runs ``cat /proc/self/uid_map`` in a unit of its own with the
property. When it does not hold, the builds go on without it and one at a time:
the runner, as root and outside the unit, takes a lock before it starts each sandboxed command of a
build and lets it go when the unit has ended, so two are never running together and nothing in a
build can let it go early (a lock taken inside the unit would be the build's to release). The
build's log and ``noust health`` say so.

The runner reads :func:`strict_properties` and :func:`take_turn` for every strict command; what
they say is the last check's, process-wide, and until a check says otherwise the property stays.
"""

from __future__ import annotations

import fcntl
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from noust.core import paths
from noust.core.fs import get_fs

if TYPE_CHECKING:
    from noust.core.runner import CommandRunner, SandboxSpec

#: Level 1 of the build sandbox, each tested against a hostile postinstall (privilege model 5.2),
#: but for the user namespace (:data:`PRIVATE_USERS`), which :func:`strict_properties` adds.
_STRICT_PROPERTIES: tuple[str, ...] = (
    "PrivateDevices=yes",
    "ProtectSystem=strict",
    "ProtectKernelTunables=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelLogs=yes",
    "ProtectControlGroups=yes",
    "ProtectClock=yes",
    "ProtectHostname=yes",
    "RestrictSUIDSGID=yes",
    "RestrictNamespaces=yes",
    "LockPersonality=yes",
    "RestrictRealtime=yes",
)

#: Keeps two builds, both noust-build, out of each other's /proc. systemd 249 and up.
PRIVATE_USERS = "PrivateUsers=yes"

#: How often a build waiting for its turn looks whether it was cancelled.
_TURN_POLL = 0.5

#: A line of ``uid_map`` that maps every uid: the machine's own user namespace.
_WHOLE_RANGE = "4294967295"

_log = logging.getLogger(__name__)
_lock = threading.Lock()
_isolated: bool | None = None  # None: this process has not checked


@dataclass(frozen=True)
class Isolation:
    """
    What the last check found.

    Attributes:
        isolated: Whether a build gets a user namespace of its own here.
        evidence: What the probe printed, or how its unit ended.
    """

    isolated: bool
    evidence: str


def strict_properties(private_users: bool | None = None) -> tuple[str, ...]:
    """
    Return the level-1 properties of a strict sandbox.

    Args:
        private_users: Whether to give the unit a user namespace; None says what the last check
            found.

    Returns:
        The properties, ``PrivateUsers=yes`` first when it is given.
    """
    wanted = isolated() if private_users is None else private_users
    return ((PRIVATE_USERS,) if wanted else ()) + _STRICT_PROPERTIES


def waits(spec: SandboxSpec) -> bool:
    """
    Tell whether a command waits for every other build's before it starts.

    Args:
        spec: The command's confinement.

    Returns:
        True for a strict command of the build account without a user namespace of its own that
        nobody types into. What runs as an application's own account (a migration, a deploy hook,
        a command from the console) is another uid, whose processes a build cannot read anyway.
    """
    return (
        spec.strict
        and spec.user == paths.BUILD_ACCOUNT
        and not spec.interactive
        and PRIVATE_USERS not in strict_properties(spec.private_users)
    )


def take_turn(spec: SandboxSpec, cancel: threading.Event | None = None) -> int | None:
    """
    Wait until no other build's command runs, when the command is one that waits.

    The lock is this process's, as root, on a file the build cannot write: a build gets no way to
    let it go before its unit ends.

    Args:
        spec: The command's confinement.
        cancel: Set when the operation is cancelled.

    Returns:
        The lock, for :func:`end_turn`; None when the command does not wait, or when the operation
        was cancelled while it waited (the runner then refuses to start the command).
    """
    if not waits(spec):
        return None
    try:
        paths.BUILD_LOCK_FILE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        fd = os.open(
            paths.BUILD_LOCK_FILE, os.O_RDONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
        )
    except OSError as exc:
        # The build still runs, as it did before there was a turn; the log says it did not wait.
        _log.warning("A build did not wait for the others: the lock could not be opened: %s", exc)
        return None
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if cancel is not None and cancel.wait(_TURN_POLL):
                # Cancelled while it waited: the runner refuses to start what it was waiting for.
                os.close(fd)
                return None
            if cancel is None:
                time.sleep(_TURN_POLL)


def end_turn(fd: int | None) -> None:
    """
    Let the next build's command start.

    Args:
        fd: What :func:`take_turn` returned.
    """
    if fd is not None:
        os.close(fd)


def isolated() -> bool:
    """
    Tell what the last check found.

    A process that has not checked itself (the console's one-off commands in an application,
    a health check's command) follows what the last build on this machine recorded, so a unit it
    starts is not refused where the builds' were; True when nothing was recorded.

    Returns:
        Whether a build gets a user namespace of its own here.
    """
    with _lock:
        known = _isolated
    return shared_namespace() is None if known is None else known


def check(runner: CommandRunner, spec: SandboxSpec) -> Isolation:
    """
    Find out, inside a sandbox like the build's, whether it gets a user namespace of its own.

    Args:
        runner: The runner.
        spec: The sandbox; it is run with the user namespace whatever the last check found.

    Returns:
        What was found, also kept for the runner and recorded for ``noust health`` (the record is
        removed when the namespace holds again).
    """
    from dataclasses import replace

    probe = replace(spec, private_users=True, name="isolation-check", pty=False, interactive=False)
    done = runner.run(["cat", "/proc/self/uid_map"], sandbox=probe, timeout=60, check=False)
    mapped = done.stdout.strip()
    # The unit failed (systemd 249 to 257 end it with 217/USER), or it ran in the machine's own
    # namespace (a systemd that ignores the property). Anything else is a namespace of its own.
    holds = done.success and _WHOLE_RANGE not in mapped.split()
    evidence = (
        mapped
        if done.success
        else (done.stderr or done.stdout).strip() or f"its unit ended with status {done.exit_code}"
    )
    global _isolated
    with _lock:
        _isolated = holds
    _record(holds, evidence)
    return Isolation(isolated=holds, evidence=" ".join(evidence.split()))


def _record(holds: bool, evidence: str) -> None:
    """
    Keep what the check found where ``noust health`` reads it.

    On tmpfs: a reboot forgets it, and the next build checks again.

    Args:
        holds: Whether the namespace held.
        evidence: What the probe said.
    """
    marker = paths.BUILD_ISOLATION_FILE
    fs = get_fs()
    try:
        if holds:
            fs.remove(marker)
            return
        fs.make_dir(marker.parent, mode=0o755)
        fs.write_text(marker, " ".join(evidence.split()) + "\n", mode=0o644)
    except OSError as exc:
        # The builds still wait for each other; only noust health may not know.
        _log.warning("What the build's check found was not recorded: %s", exc)


def shared_namespace() -> str | None:
    """
    Say whether the last build found no user namespace of its own, for ``noust health``.

    Returns:
        What its check printed or how it ended, or None when it found one (or no build has run
        since the machine started).
    """
    try:
        return paths.BUILD_ISOLATION_FILE.read_text(encoding="utf-8").strip() or "no answer"
    except FileNotFoundError:
        return None
    except OSError as exc:
        _log.warning("What the last build's check found could not be read: %s", exc)
        return None
