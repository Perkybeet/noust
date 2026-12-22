# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Ownership hand-over for deployed trees.

The whole deployment runs as root, but the generated unit runs as the
configured service user. That user must be able to write into the app
directory: pnpm creates a temporary file in the project root on every
``pnpm run``, and Next.js writes into ``.next`` at runtime, so a root-owned
tree fails at start with EACCES and systemd restarts it forever.

This is the one implementation both the base pipeline and the monorepo
deployer use; it used to exist only in the monorepo deployer, which is why
every other app type shipped with the bug above.
"""

from __future__ import annotations

import errno
import os
import stat
from collections.abc import Iterable
from pathlib import Path

from noust.core.env_reading import Refused, where_it_is
from noust.core.fs import SECRET_MODE, FileSystem, get_fs
from noust.core.logger import Logger
from noust.core.runner import CommandRunner

#: Deadline for the recursive chown and chmod over a deployed tree.
_PERMISSIONS_TIMEOUT = 60

#: GNU's chown on the releases that ship another as ``chown``, which depend on its package.
GNU_CHOWN = Path("/usr/bin/gnuchown")


def chown_tree(owner: str, tree: Path, *, held_by: str | None = None) -> list[str]:
    """
    Build the command that gives a whole tree to an account, and nothing outside it.

    The account that writes in the tree is often running while it changes hands, and can swap a
    directory for a link at any moment. GNU's chown opens each directory from the one it is in,
    refusing a link; the one Ubuntu 26.04 ships as ``chown`` (uutils) follows it, and goes on
    changing owners wherever it leads. That release always has GNU's beside it (:data:`GNU_CHOWN`).

    Args:
        owner: ``user:group``, by name or by number.
        tree: The tree.
        held_by: Change only what this ``user:group`` holds.

    Returns:
        The argv.
    """
    program = str(GNU_CHOWN) if GNU_CHOWN.exists() else "chown"
    return [program, "-R", *([f"--from={held_by}"] if held_by else []), owner, str(tree)]


def hand_over_tree(
    app_path: Path,
    *,
    user: str,
    group: str,
    runner: CommandRunner,
    fs: FileSystem,
    logger: Logger,
    env_files: Iterable[Path] = (),
) -> None:
    """
    Make ``user`` the owner of the deployed tree, keeping secrets private.

    Args:
        app_path: Root of the deployed application.
        user: Account the service runs as.
        group: Group the service runs as.
        runner: Runner the chown and chmod execute through.
        fs: Filesystem used to restore the mode of the secret files.
        logger: Logger for the non-fatal failures.
        env_files: Files holding secrets whose mode must come back to 0600
            after the recursive chmod.
    """
    result = runner.run(
        chown_tree(f"{user}:{group}", app_path),
        timeout=_PERMISSIONS_TIMEOUT,
    )
    # Not fatal: the build is good, and an app that never writes runs fine. One
    # that does fails with EACCES in its own log, far from here, so this is the
    # only place the operator can be told the cause.
    if not result.success:
        logger.warning(
            f"Could not hand {app_path} over to {user}:{group}; the service may fail "
            f"with EACCES: {result.stderr.strip()}"
        )

    # Directories need the execute bit and the built assets must stay readable
    # by the web server, whatever umask the fetch and the build left behind.
    #
    # As the account that has just been made the owner, never as root: its processes
    # can be writing in the tree (``shared/`` is in use while a release is built), and
    # chmod works by name, so a file swapped for a link under it would have its target's
    # mode changed. The account can only open up what is its own, and so can a Noust that
    # is not root (a central in a container), which has no other account to run it as.
    result = runner.run(
        ["chmod", "-R", "u+rwX,g+rX,o+rX", str(app_path)],
        timeout=_PERMISSIONS_TIMEOUT,
        user=user if os.geteuid() == 0 else None,
    )
    if not result.success:
        logger.warning(
            f"Could not make {app_path} readable by the web server: {result.stderr.strip()}"
        )

    # That -R also put o+r on the .env files, which hold the secrets this
    # deployment was given. The chown above has just made the service account
    # their owner, so 0600 is readable by the application and by nobody else.
    # The tree is a repository's, so a name here can be a link it committed:
    # neither the entry nor a directory of the tree above it is followed out
    # of the tree. A file named outside the tree (``shared/.env`` handed over
    # with a release) is Noust's own, and only its leaf is checked.
    for env_file in env_files:
        if env_file.is_symlink() or escapes(env_file, app_path):
            logger.warning(
                f"Left {env_file} alone: it is a symbolic link, or under one, that "
                "leads out of the application; the repository should not commit it"
            )
            continue
        if env_file.is_file():
            # The account that has just been given the tree can swap a directory of it for a link.
            within = app_path if env_file.is_relative_to(app_path) else None
            fs.chmod(env_file, SECRET_MODE, follow_symlinks=False, within=within)

    _settle_links_into(app_path, fs, logger)


def _settle_links_into(tree: Path, fs: FileSystem, logger: Logger) -> None:
    """
    Give the links Noust made into a release it has just handed over the release's new owner.

    ``current``, ``workers`` and the colours belong to the owner of what they lead into, and the
    web server follows them only while that holds: a release handed over after it was activated (a
    restore, a deploy hook run in the sandbox) would otherwise be served by none of them.

    Args:
        tree: What was handed over.
        fs: Filesystem the links are made through.
        logger: Logger for a link that could not be made again.
    """
    from noust.core.appdir.releases import RELEASES_DIR, ReleaseManager

    if tree.parent.name != RELEASES_DIR or tree.is_symlink():
        return
    try:
        ReleaseManager(tree.parent.parent, fs=fs, logger=logger).own_links()
    except OSError as exc:
        logger.warning(f"The links into {tree} keep their owner: {exc}")


def escapes(path: Path, root: Path) -> bool:
    """
    Say whether a path named inside a tree leads out of it through a link.

    Args:
        path: The path as named.
        root: The tree.

    Returns:
        True when ``path`` is named under ``root`` but a directory link on
        the way takes it elsewhere. A path named outside ``root`` is not the
        tree's to judge, and is False.
    """
    return path.is_relative_to(root) and not is_inside(path, root)


def is_inside(path: Path, root: Path) -> bool:
    """
    Say whether a path stays inside a tree once every link on the way is followed.

    Args:
        path: A path under ``root`` as named, which may not exist yet.
        root: The tree.

    Returns:
        True when the directory holding ``path``, with every link on the way
        resolved, is ``root`` or under it. The leaf itself is not resolved:
        whether it may be a link is the caller's rule.
    """
    return path.parent.resolve().is_relative_to(root.resolve())


def read_inside(path: Path, root: Path, *, limit: int) -> bytes | None:
    """
    Read a file of a tree another account writes in, and nothing outside it.

    The check and the read are one: what is judged is where the descriptor that is read
    really is, so neither a link nor a directory swapped for one between the two takes
    the read anywhere else.

    Args:
        path: The file. A link that stays in the tree is followed.
        root: The tree.
        limit: The most bytes it may have.

    Returns:
        Its content; None when it is not there, is not a regular file, leads out of the
        tree or is larger than ``limit``.
    """
    try:
        real_root = root.resolve(strict=True)
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_relative_to(real_root):
        return None
    try:
        # O_NONBLOCK: opening a FIFO for reading would otherwise wait for a
        # writer; with it the open returns and fstat refuses the FIFO.
        descriptor = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    with os.fdopen(descriptor, "rb") as handle:
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                return None
            opened, _ = where_it_is(descriptor)
            if not Path(opened).is_relative_to(real_root):
                return None
            data = handle.read(limit + 1)
        except (OSError, Refused):
            return None
    return data if len(data) <= limit else None


def hand_over_file(
    path: Path,
    *,
    user: str,
    group: str,
    mode: int,
    logger: Logger,
    fs: FileSystem | None = None,
) -> bool:
    """
    Make ``user:group`` the owner of a single file or directory and set its mode.

    Unlike :func:`hand_over_tree`, a failure here is not something the caller
    can shrug off: a restore that goes on to report "restored" over a file
    still owned by root, or a database engine that reports success while its
    own account cannot read the snapshot it was just handed, is the silent
    failure CONTRIBUTING.md rule 2 exists to remove. So this returns whether it
    actually worked instead of only logging a warning.

    The change goes to the inode the path names when it is pinned, never to
    the path by name: these files live in directories other accounts own (an
    engine's data directory, an application's tree), and a ``chown`` by name
    after a check follows a link swapped in between the two, handing the
    file it points at - ``/etc/shadow`` - to that account.

    Args:
        path: File or directory to hand over.
        user: Account that must own it.
        group: Group that must own it.
        mode: Permission bits to apply; setuid, setgid and sticky are dropped.
        logger: Logger for the failure, when there is one.
        fs: Filesystem the change goes through; the process-wide one by default.

    Returns:
        True if the owner and the mode were both applied (or, in a rehearsal,
        would have been).
    """
    filesystem = fs or get_fs()
    try:
        filesystem.set_owner(path, user=user, group=group, mode=mode)
    except KeyError:
        logger.warning(f"Could not hand {path} over to {user}:{group}: no such account or group")
        return False
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            logger.warning(f"Refusing to hand {path} over: it is a symbolic link")
        else:
            logger.warning(f"Could not hand {path} over to {user}:{group}: {exc}")
        return False
    return True
