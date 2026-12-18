# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The few steps a rehearsal does for real, because leaving them half done would change more.

A rehearsal (a plan, ``--dry-run``) runs the operation's own code over seams that change nothing:
the runner runs no command that changes something, the filesystem writes nothing, the store rolls
its writes back. That is wrong for one kind of step: a renewal that spends the credential it
renews. GitLab answers the renewal of an OAuth sign-in with a new pair and revokes the refresh
token it was given, so a rehearsal that asks for it and then throws the answer away leaves the
server holding a refresh token that no longer works, and the next real fetch of every repository
the connection reaches fails until an administrator connects again.

Such a step runs inside :func:`kept`, which steps out of the rehearsal for the length of the block:
the process-wide seams answer again (the real ones under ``--dry-run``), what it writes is written,
and the rehearsal resumes as it was when the block ends. Only the steps of :data:`KEPT` may, each
with the reason it cannot be rehearsed; ``tests/test_rehearsal_kept.py`` fails on a renewal that
spends a refresh token outside one, and on a step nobody uses.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from noust.core import rehearsal_scope
from noust.core.fs import DryRunFileSystem, FileSystem, RealFileSystem, get_fs, is_rehearsal
from noust.core.runner import CommandRunner, DryRunRunner, get_runner

#: Every step a rehearsal does for real, and why it cannot be rehearsed.
KEPT: dict[str, str] = {
    "gitlab.oauth_renewal": (
        "GitLab renews an OAuth sign-in by spending its refresh token: the answer is a new pair, "
        "and the refresh token it was given stops working, so the pair must be kept or the "
        "connection is lost."
    ),
}


def _real_runner(runner: CommandRunner) -> CommandRunner:
    """
    Args:
        runner: The process-wide runner.

    Returns:
        The runner a ``--dry-run`` wraps, or the runner itself.
    """
    if isinstance(runner, DryRunRunner):
        # The runner it was given for the commands that only look: the real one of the process.
        inner: CommandRunner = runner._inner
        return inner
    return runner


def _real_filesystem(filesystem: FileSystem) -> FileSystem:
    """
    Args:
        filesystem: The process-wide filesystem.

    Returns:
        A real filesystem in place of a ``--dry-run``'s, or the filesystem itself.
    """
    return RealFileSystem() if isinstance(filesystem, DryRunFileSystem) else filesystem


@contextmanager
def kept(step: str) -> Iterator[None]:
    """
    Do the block for real, even inside a rehearsal.

    Outside a rehearsal nothing changes. Inside one, the block runs over the process's real runner
    and filesystem, and is no rehearsal: what it does is done, not noted.

    Args:
        step: Which of :data:`KEPT` this is.

    Yields:
        Nothing.

    Raises:
        ValueError: The step is not one of :data:`KEPT`.
    """
    if step not in KEPT:
        raise ValueError(f"{step!r} is not a step a rehearsal does for real")
    if not is_rehearsal():
        yield
        return
    with rehearsal_scope.stepped_out(runner=None, fs=None):
        runner, filesystem = get_runner(), get_fs()
    with rehearsal_scope.stepped_out(runner=_real_runner(runner), fs=_real_filesystem(filesystem)):
        yield
