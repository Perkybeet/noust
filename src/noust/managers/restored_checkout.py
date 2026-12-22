# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What a restored tree keeps of the one it replaces: its git history, on the commit that came back.

No archive holds ``.git``, and a tree that was a checkout must stay one or its next update cannot be
made. The history kept is the replaced tree's, so it says the replaced tree's commit: left there, an
update would find nothing newer to bring and the application would go on serving what was restored,
for ever and with a success. So the checkout is put on the commit the backup was taken at, as
:meth:`~noust.managers.source_manager.SourceManager.checkout_commit` puts one: detached, with the
branch it goes back to remembered.
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from noust.core.appdir.permissions import chown_tree
from noust.core.exceptions import NoustError
from noust.core.fs import FileSystem
from noust.core.logger import Logger
from noust.core.runner import CommandRunner
from noust.managers.source_manager import (
    FOLLOW_BRANCH_KEY,
    SourceManager,
    foreign_git_config,
    validate_commit_id,
)

GIT_DIR = ".git"

#: Deadline for giving a history back to the account that had it.
_OWNER_TIMEOUT = 60

#: What is switched off for root's git in a history another account may have written.
_NO_PROGRAMS = ("core.hooksPath=/dev/null", "core.fsmonitor=false")


def carry_over(
    previous: Path,
    app_path: Path,
    names: Sequence[str],
    *,
    commit: str | None,
    fs: FileSystem,
    runner: CommandRunner,
    logger: Logger,
) -> None:
    """
    Copy top-level entries of the replaced tree into the restored one.

    Copied, not moved: the safety copy must stay whole, because it is what
    a restore that fails after the swap puts back.

    Args:
        previous: The safety copy of the replaced tree.
        app_path: The restored application directory.
        names: Top-level names to carry. One the archive brought back is
            left as the archive has it, and a link is never followed.
        commit: The commit the backup was taken at, when it says one.
        fs: Filesystem the copies are made through.
        runner: Runner git goes through.
        logger: Where a history that could not be put on its commit is reported.

    Raises:
        OSError: The copy failed; the caller puts the previous tree back.
    """
    for name in names:
        carried = previous / name
        target = app_path / name
        if carried.is_symlink() or not carried.exists() or os.path.lexists(target):
            continue
        logger.debug(f"Keeping {name} from the tree being replaced")
        if not carried.is_dir():
            # A worktree's .git is a one-line file naming its directory.
            fs.write_text(target, carried.read_text())
            continue
        fs.copy_tree(carried, target)
        if name != GIT_DIR:
            continue
        if commit:
            _put_on(app_path, commit, runner=runner, fs=fs, logger=logger)
        held = carried.lstat()
        if held.st_uid != os.geteuid():
            # Whoever could write it still can, and is still judged as such by what runs git there.
            result = runner.run(
                chown_tree(f"{held.st_uid}:{held.st_gid}", target), timeout=_OWNER_TIMEOUT
            )
            if not result.success:
                logger.warning(f"{target} is root's now: {result.stderr.strip()}")


def _put_on(
    app_path: Path, commit: str, *, runner: CommandRunner, fs: FileSystem, logger: Logger
) -> None:
    """
    Say in a restored tree's history that it is on a commit, touching no file that came back.

    A tracked file the archive left out (a committed ``build/``) is written from the commit.

    Args:
        app_path: The restored tree, with a history of this process's own.
        commit: The commit, as the backup records it.
        runner: Runner git goes through.
        fs: Filesystem of the source manager.
        logger: Where a history left as it was is reported.
    """
    refused = foreign_git_config(app_path)
    if refused:
        logger.warning(
            f"The history of {app_path} stays on the commit it had, since its configuration names "
            f"programs to run ({'; '.join(refused)})"
        )
        return
    source = SourceManager(runner=runner, fs=fs)
    source.logger = logger
    try:
        full = source._lookup_commit(app_path, validate_commit_id(commit))
    except NoustError as exc:
        logger.warning(f"The history of {app_path} stays on the commit it had: {exc}")
        return
    if full is None:
        logger.warning(
            f"The history of {app_path} does not have commit {commit[:12]}, which the backup was "
            "taken at, and stays on the one it had"
        )
        return
    branch = source._git(["symbolic-ref", "--quiet", "--short", "HEAD"], cwd=app_path)
    steps = [["config", FOLLOW_BRANCH_KEY, branch.stdout.strip()]] if branch.success else []
    steps += [
        ["update-ref", "--no-deref", "HEAD", full],
        ["reset", "--quiet", "--mixed"],
        ["checkout-index", "--all", "--quiet"],
    ]
    for step in steps:
        result = source._git(step, cwd=app_path, config=_NO_PROGRAMS)
        # checkout-index answers 1 when it leaves a file that is there, which is what is asked.
        if not result.success and step[0] != "checkout-index":
            logger.warning(f"git {step[0]} failed in {app_path}: {result.stderr.strip()}")
            return
    logger.substep(f"The checkout is on commit {full[:7]}, the one the backup was taken at")
