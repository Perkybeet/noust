# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The seam through which Noust changes the filesystem.

:mod:`noust.core.runner` made ``--dry-run`` true for anything Noust *executes*.
It was not true for anything Noust *writes*, and an adversarial review proved
it: ``noust --dry-run backup delete <id> --force`` printed "no changes will be
made to this machine" and then deleted the archive, because the deletion is a
``Path.unlink`` and never went near a subprocess.

That is the same defect the flag was supposed to fix, one layer down. A
rehearsal that quietly performs half the operation is worse than no rehearsal,
because the operator now trusts it.

So mutations go through a :class:`FileSystem`, and ``--dry-run`` installs one
that refuses. Reads are not routed here: they change nothing, they are on every
hot path, and making every ``Path.exists()`` go through an object would buy
nothing but noise.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import grp
import os
import pwd
import shutil
import stat
from abc import ABC, abstractmethod
from collections.abc import Callable, Collection, Iterator
from pathlib import Path

from noust.core import rehearsal_scope

#: Mode for anything that holds a credential: config, tokens, .env files,
#: database dumps and the store.
SECRET_MODE = 0o600

#: Mode for a directory that holds secrets.
SECRET_DIR_MODE = 0o700

#: Called after each change :class:`RealFileSystem` makes, with the operation
#: (``write``, ``mkdir``, ``remove``...), the path and, for a move, a copy or a
#: link, the other path. The host action ledger (noust.core.audit.ledger)
#: listens here; a rehearsal changes nothing and so reports nothing.
_change_listeners: list[Callable[[str, Path, Path | None], None]] = []


def add_change_listener(listener: Callable[[str, Path, Path | None], None]) -> None:
    """
    Be told of every change the real filesystem makes.

    Args:
        listener: Called after each change. It must not raise: the change has
            already happened.
    """
    if listener not in _change_listeners:
        _change_listeners.append(listener)


def remove_change_listener(listener: Callable[[str, Path, Path | None], None]) -> None:
    """
    Stop telling a listener about changes.

    Args:
        listener: One passed to :func:`add_change_listener`.
    """
    if listener in _change_listeners:
        _change_listeners.remove(listener)


def _changed(operation: str, path: Path, destination: Path | None = None) -> None:
    for listener in tuple(_change_listeners):
        listener(operation, path, destination)


class FileSystem(ABC):
    """Changes the filesystem. The only thing in the codebase that may."""

    @abstractmethod
    def write_text(
        self,
        path: Path,
        content: str,
        *,
        mode: int = 0o644,
        owner: tuple[int, int] | None = None,
    ) -> None:
        """
        Write a text file, replacing it atomically.

        A partially written unit file or nginx config is worse than none: the
        next daemon-reload or reload picks it up. Writing to a temporary file
        in the same directory and renaming makes the change all-or-nothing.

        Args:
            path: File to write.
            content: What to write.
            mode: Permissions to create it with. Use SECRET_MODE for anything
                holding a credential; the mode is applied at creation, not
                afterwards, so the file is never briefly world-readable.
            owner: The uid and gid the file must end up with. They are given
                to the temporary file through its descriptor before it takes
                the path's place, because a chown by name afterwards follows
                whatever an account controlling the directory swapped in.
        """

    @abstractmethod
    def write_bytes(self, path: Path, content: bytes, *, mode: int = 0o644) -> None:
        """
        Write a binary file, replacing it atomically, under the same rules as ``write_text``.

        Args:
            path: File to write.
            content: What to write.
            mode: Permissions to create it with, applied at creation (SECRET_MODE for anything
                holding a key).
        """

    @abstractmethod
    def make_dir(
        self, path: Path, *, mode: int = 0o755, parents: bool = True, exist_ok: bool = True
    ) -> None:
        """
        Create a directory.

        Args:
            path: Directory to create.
            mode: Permissions, applied to every level this call creates.
            parents: Create missing parents.
            exist_ok: Accept a directory that is already there. False makes
                the creation of the leaf a claim: exactly one caller can win
                it, which is how two deploys racing for the same release name
                end up in different directories instead of the same one.

        Raises:
            FileExistsError: exist_ok is False and the path already exists.
        """

    @abstractmethod
    def remove(self, path: Path, *, missing_ok: bool = True) -> None:
        """
        Delete a file.

        Args:
            path: File to delete.
            missing_ok: Do not complain when it is already gone.
        """

    @abstractmethod
    def remove_tree(self, path: Path) -> None:
        """
        Delete a directory and everything under it.

        Args:
            path: Directory to delete.
        """

    @abstractmethod
    def move(self, source: Path, destination: Path) -> None:
        """
        Move a file or directory.

        Args:
            source: What to move.
            destination: Where to move it.
        """

    @abstractmethod
    def rename(self, source: Path, destination: Path) -> None:
        """
        Rename a file or directory in one step, on the same filesystem only.

        Unlike :meth:`move`, which falls back to copying and deleting when the
        two paths are on different filesystems, this fails instead: a copy
        interrupted halfway leaves two partial trees, and the callers that
        need a rename (a directory swapped in place) must be able to say
        "this was not done" rather than "this was half done".

        Args:
            source: What to rename.
            destination: Its new name, which must not exist as a non-empty
                directory.

        Raises:
            OSError: ``EXDEV`` when the paths are on different filesystems,
                or whatever rename(2) reports.
        """

    @abstractmethod
    def copy_tree(
        self,
        source: Path,
        destination: Path,
        *,
        skip: Collection[str] = (),
        files_only: bool = False,
    ) -> None:
        """
        Copy a directory recursively, through no symbolic link.

        Root copies trees whose content another account writes (an
        application's directory, what a build left). Both directories are
        opened without following a link and everything under them is reached
        from those descriptors, so neither a link that is there nor one swapped
        in while the copy runs takes a read or a write anywhere else. A link
        inside the source is copied as the link it is.

        Args:
            source: Directory to copy. Its parents are the caller's to trust.
            destination: Where to copy it; created when it is not there,
                and merged into, a file of the same name replaced, when it is.
            skip: Names left out, at any level (``.git``, ``node_modules``).
            files_only: Leave out what is not a file, a directory or a link: the socket or the
                pipe a running application made in its tree, which means nothing in a copy.

        Raises:
            OSError: ``ELOOP`` when the source, the destination or a directory
                already in the destination is a symbolic link, ``EINVAL`` for
                an entry that is not a file, a directory or a link without
                ``files_only``, or what the system reports.
        """

    @abstractmethod
    def chmod(
        self, path: Path, mode: int, *, follow_symlinks: bool = True, within: Path | None = None
    ) -> None:
        """
        Change permissions.

        Args:
            path: What to change.
            mode: New mode.
            follow_symlinks: False for any path found in a tree Noust does not
                control (a repository, a release, ``shared/``): the change is
                made to the entry itself, and a symbolic link is refused, so a
                link committed as ``.env`` cannot make root change the mode of
                the file it points at.
            within: The tree, above ``path``, that another account writes in: every directory
                from it down is reached from the one before and never through a link, so one
                swapped for a link while this runs leads nowhere. Implies that the entry itself
                is not followed. None trusts the directories.

        Raises:
            OSError: ``ELOOP`` when ``follow_symlinks`` is False and ``path``
                is a symbolic link, or when a directory below ``within`` is one.
        """

    @abstractmethod
    def set_owner(self, path: Path, *, user: str, group: str, mode: int) -> None:
        """
        Give an existing file or directory to an account, and set its mode.

        The entry is pinned without following a symbolic link and both
        changes are made to that inode, never by name: a chown or chmod by
        name in a directory another account controls follows a link swapped
        in between a check and the change, which hands root's files (say
        ``/etc/shadow``) to that account.

        Args:
            path: The entry.
            user: Account that must own it.
            group: Group that must own it.
            mode: Permission bits; setuid, setgid and sticky are never set.

        Raises:
            KeyError: When the account or the group does not exist.
            OSError: ``ELOOP`` when the entry is a symbolic link, or what the
                open, the chown or the chmod report.
        """

    @abstractmethod
    def own_entry(self, path: Path, *, within: Path, owner: tuple[int, int]) -> bool:
        """
        Give a directory or a file of a tree another account writes in to an owner.

        That account can replace any entry of the tree, at any level, between a look and a
        change. So the entry is reached from ``within`` down with no link on the way, and what it
        is, whose it is and the change itself are asked and made of the one inode that was
        reached.

        Args:
            path: The entry, below ``within``.
            within: The tree. Its own parents are the caller's to trust.
            owner: The uid and gid it must have.

        Returns:
            Whether it changed (or would have, in a rehearsal). False, and nothing is done, for
            one that is already its, that is not there, that is reached through a link or is one,
            that is a file with another name elsewhere, or that is anything else.

        Raises:
            OSError: What the system reports of the change.
        """

    @abstractmethod
    def symlink(
        self,
        target: Path,
        link: Path,
        *,
        owner: tuple[int, int] | None = None,
        within: Path | None = None,
    ) -> None:
        """
        Create a symbolic link, atomically replacing one that is already there.

        Anything that follows the path while it changes sees either the old
        target or the new one, never nothing. That is what lets a release swap
        happen under a running service and nginx: removing the old link first
        and creating the new one leaves a window in which ``current`` does not
        exist.

        Args:
            target: What the link points at, stored verbatim: a relative target
                stays relative, so the tree it lives in can be moved.
            link: The link to create.
            owner: The uid and gid the link itself belongs to, set before it takes its
                place (a web server that follows a link only to what the link's owner owns
                never sees it with another). None leaves it this process's; a process that
                is not root cannot give it away and leaves it too.
            within: The tree, above ``link``, that another account writes in; see :meth:`chmod`.

        Raises:
            OSError: ``ELOOP`` when a directory below ``within`` is a symbolic link, or what the
                system reports.
        """


@contextlib.contextmanager
def _directory_of(path: Path, within: Path | None) -> Iterator[int]:
    """
    Open the directory an entry is in, from a tree another account writes in down to it.

    ``O_NOFOLLOW`` judges the last name of a path and no other: with a path of several levels
    that account swaps a directory in the middle for a link after it was looked at. Here each is
    opened from the descriptor of the one it is in.

    Args:
        path: The entry.
        within: The tree; None opens the parent by its path, trusting it.

    Yields:
        The descriptor of the parent.

    Raises:
        ValueError: The entry is not below ``within``.
        OSError: ``ELOOP`` when one of the directories is a symbolic link, or what the open reports.
    """
    if within is None:
        steps: tuple[str, ...] = ()
        current = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    else:
        steps = path.relative_to(within).parts[:-1]
        if ".." in steps or path == within:
            raise ValueError(f"{path} is not an entry of {within}")
        current = _open_directory(within, None, str(within))
    try:
        for step in steps:
            below = _open_directory(step, current, str(path))
            os.close(current)
            current = below
        yield current
    finally:
        os.close(current)


def _chmod_entry(path: Path, mode: int, within: Path | None = None) -> None:
    """
    Change the mode of a directory entry without following a symbolic link.

    Linux has no lchmod, and a check followed by a chmod leaves a window in
    which the entry can be swapped for a link. So the entry is opened with
    ``O_PATH | O_NOFOLLOW``, which pins the inode without reading it (a FIFO
    or a device is never opened for real), and the mode is changed through
    the descriptor's ``/proc`` alias, which names that inode and nothing else.

    Args:
        path: The entry.
        mode: New mode.
        within: The tree above it that another account writes in, or None.

    Raises:
        OSError: ``ELOOP`` when the entry is a symbolic link, or what the
            open or the chmod report.
    """
    with _directory_of(path, within) as parent:
        descriptor = os.open(path.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    try:
        if stat.S_ISLNK(os.fstat(descriptor).st_mode):
            raise OSError(
                errno.ELOOP, "refusing to change the mode through a symbolic link", str(path)
            )
        os.chmod(f"/proc/self/fd/{descriptor}", mode)
    finally:
        os.close(descriptor)


#: The permission bits Noust ever hands out: setuid, setgid and sticky are
#: never carried onto a file or directory it gives to another account.
_PERMISSION_BITS = 0o777


def _set_owner_entry(path: Path, uid: int, gid: int, mode: int) -> None:
    """
    Change the owner and mode of a directory entry without following a link.

    Same technique as :func:`_chmod_entry`: the inode is pinned with
    ``O_PATH | O_NOFOLLOW`` and changed through the descriptor's ``/proc``
    alias, so a link swapped in after the open changes nothing.

    Args:
        path: The entry.
        uid: New owner.
        gid: New group.
        mode: New mode; anything beyond the permission bits is dropped.

    Raises:
        OSError: ``ELOOP`` when the entry is a symbolic link, or what the
            open, the chown or the chmod report.
    """
    descriptor = os.open(path, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if stat.S_ISLNK(os.fstat(descriptor).st_mode):
            raise OSError(
                errno.ELOOP, "refusing to change the owner through a symbolic link", str(path)
            )
        alias = f"/proc/self/fd/{descriptor}"
        os.chown(alias, uid, gid)
        # After the chown: chown(2) clears setuid and setgid, and the mode
        # asked for must be the last word.
        os.chmod(alias, mode & _PERMISSION_BITS)
    finally:
        os.close(descriptor)


def _own_entry(path: Path, within: Path, owner: tuple[int, int]) -> bool:
    """
    Give an entry to an owner, asking and changing the one inode it was reached as.

    Args:
        path: The entry.
        within: The tree above it that another account writes in.
        owner: The uid and gid.

    Returns:
        Whether it changed; see :meth:`FileSystem.own_entry`.

    Raises:
        OSError: What the chown or the chmod report.
    """
    try:
        with _directory_of(path, within) as parent:
            descriptor = os.open(path.name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOENT, errno.ENOTDIR):
            return False
        raise
    try:
        found = os.fstat(descriptor)
        directory = stat.S_ISDIR(found.st_mode)
        if found.st_uid == owner[0] or not (
            directory or (stat.S_ISREG(found.st_mode) and found.st_nlink == 1)
        ):
            return False
        alias = f"/proc/self/fd/{descriptor}"
        os.chown(alias, owner[0], owner[1])
        if not directory:
            # chown(2) drops setuid and may keep setgid: neither is given to another account.
            os.chmod(alias, stat.S_IMODE(found.st_mode) & _PERMISSION_BITS)
        return True
    finally:
        os.close(descriptor)


#: How a directory of a tree another account writes in is opened: itself, never what a link names.
_PLAIN_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _open_directory(name: str | Path, parent: int | None, shown: str) -> int:
    """
    Open a directory that is not a link.

    Args:
        name: Its name in ``parent``, or its path.
        parent: The descriptor of the directory it is in; None for a path.
        shown: Its path, for the error.

    Returns:
        The descriptor, which is the caller's to close.

    Raises:
        OSError: ``ELOOP`` when it is a symbolic link, or what the open reports.
    """
    try:
        return os.open(name, _PLAIN_DIRECTORY, dir_fd=parent)
    except OSError as exc:
        # Linux answers ENOTDIR for a link when both flags are given.
        if exc.errno in (errno.ELOOP, errno.ENOTDIR) and stat.S_ISLNK(
            os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
        ):
            raise OSError(errno.ELOOP, "refusing to go through a symbolic link", shown) from exc
        raise


def _copy_directory(
    source_parent: int | None,
    source: str | Path,
    target_parent: int | None,
    target: str | Path,
    source_shown: str,
    target_shown: str,
    skip: frozenset[str],
    files_only: bool,
) -> None:
    """
    Copy a directory into another, every entry reached from the descriptor of the one it is in.

    Args:
        source_parent: The descriptor of the directory the source is in; None for a path.
        source: The source's name in it.
        target_parent: The same for the target.
        target: The target's name in it.
        source_shown: The source's path, for an error.
        target_shown: The target's path, for an error.
        skip: Names left out, at any level.
        files_only: Whether a socket, a pipe or a device is left out instead of refused.

    Raises:
        OSError: See :meth:`FileSystem.copy_tree`.
    """
    reading = _open_directory(source, source_parent, source_shown)
    try:
        with contextlib.suppress(FileExistsError):
            os.mkdir(target, SECRET_DIR_MODE, dir_fd=target_parent)
        writing = _open_directory(target, target_parent, target_shown)
        try:
            for name in sorted(set(os.listdir(reading)) - skip):
                here, there = f"{source_shown}/{name}", f"{target_shown}/{name}"
                kind = os.stat(name, dir_fd=reading, follow_symlinks=False).st_mode
                if stat.S_ISDIR(kind):
                    _copy_directory(reading, name, writing, name, here, there, skip, files_only)
                elif stat.S_ISLNK(kind):
                    _copy_link(reading, writing, name)
                elif stat.S_ISREG(kind) or not files_only:
                    _copy_file(reading, writing, name, here)
            _copy_metadata(reading, writing)
        finally:
            os.close(writing)
    finally:
        os.close(reading)


def _copy_link(reading: int, writing: int, name: str) -> None:
    """
    Copy a symbolic link as the link it is, in place of whatever has its name.

    Args:
        reading: The directory it is in.
        writing: The directory it goes to.
        name: Its name in both.
    """
    temporary = f".{os.urandom(8).hex()}.noust-tmp"
    os.symlink(os.readlink(name, dir_fd=reading), temporary, dir_fd=writing)
    placed = False
    try:
        os.replace(temporary, name, src_dir_fd=writing, dst_dir_fd=writing)
        placed = True
    finally:
        if not placed:
            os.unlink(temporary, dir_fd=writing)


def _copy_file(reading: int, writing: int, name: str, shown: str) -> None:
    """
    Copy a regular file, in place of whatever has its name.

    Written under a name nobody can have planted and renamed over the final one, so an entry
    already there, a link included, is replaced and never written through.

    Args:
        reading: The directory it is in.
        writing: The directory it goes to.
        name: Its name in both.
        shown: Its path, for an error.

    Raises:
        OSError: ``EINVAL`` for anything but a regular file.
    """
    # O_NONBLOCK: a FIFO must be recognised, not waited on.
    original = os.open(
        name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=reading
    )
    with os.fdopen(original, "rb") as given:
        if not stat.S_ISREG(os.fstat(given.fileno()).st_mode):
            raise OSError(errno.EINVAL, "not a file, a directory or a link", shown)
        temporary = f".{os.urandom(8).hex()}.noust-tmp"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
        copy = os.open(temporary, flags, SECRET_MODE, dir_fd=writing)
        placed = False
        try:
            with os.fdopen(copy, "wb") as taken:
                if not _shares_content(given.fileno(), taken.fileno()):
                    shutil.copyfileobj(given, taken, 1024 * 1024)
                    taken.flush()
                _copy_metadata(given.fileno(), taken.fileno())
            os.replace(temporary, name, src_dir_fd=writing, dst_dir_fd=writing)
            placed = True
        finally:
            if not placed:
                os.unlink(temporary, dir_fd=writing)


#: ``ioctl(target, FICLONE, source)``: the target shares the source's blocks (btrfs, XFS).
_FICLONE = 0x40049409


def _shares_content(source: int, target: int) -> bool:
    """
    Make a copy share its original's blocks, on a filesystem that can.

    Args:
        source: The original's descriptor.
        target: The copy's, empty.

    Returns:
        Whether it has its content now; False leaves it empty.
    """
    try:
        fcntl.ioctl(target, _FICLONE, source)
    except OSError:
        return False
    return True


def _copy_metadata(source: int, target: int) -> None:
    """
    Give a copy the times, the extended attributes and the mode of its original.

    The copy belongs to whoever makes it, so a file never keeps setuid or setgid: on a file of
    another account they would make a program of root's out of one that account wrote.

    Args:
        source: The original's descriptor.
        target: The copy's.
    """
    found = os.fstat(source)
    for attribute in _extended_attributes(source):
        try:
            os.setxattr(target, attribute, os.getxattr(source, attribute))
        except OSError as exc:
            if exc.errno not in _NO_SUCH_ATTRIBUTE:
                raise
    mode = stat.S_IMODE(found.st_mode)
    os.fchmod(target, mode if stat.S_ISDIR(found.st_mode) else mode & _PERMISSION_BITS)
    os.utime(target, ns=(found.st_atime_ns, found.st_mtime_ns))


#: What a filesystem answers for an attribute it does not keep, or will not let be set.
_NO_SUCH_ATTRIBUTE = frozenset(
    {errno.ENOTSUP, errno.ENODATA, errno.EINVAL, errno.EPERM, errno.EACCES}
)


def _extended_attributes(descriptor: int) -> list[str]:
    """
    List the extended attributes of an open file.

    Args:
        descriptor: The file.

    Returns:
        Their names; none where the filesystem keeps none.
    """
    try:
        return os.listxattr(descriptor)
    except OSError as exc:
        if exc.errno in _NO_SUCH_ATTRIBUTE:
            return []
        raise


class RealFileSystem(FileSystem):
    """Actually changes the filesystem."""

    def write_text(
        self,
        path: Path,
        content: str,
        *,
        mode: int = 0o644,
        owner: tuple[int, int] | None = None,
    ) -> None:
        self._write_atomically(path, content.encode("utf-8"), mode=mode, owner=owner)

    def write_bytes(self, path: Path, content: bytes, *, mode: int = 0o644) -> None:
        self._write_atomically(path, content, mode=mode, owner=None)

    def _write_atomically(
        self, path: Path, content: bytes, *, mode: int, owner: tuple[int, int] | None
    ) -> None:
        """
        Put ``content`` at ``path`` in one step, never through a link.

        Args:
            path: File to write.
            content: What to write.
            mode: Permissions to create it with.
            owner: The uid and gid it must end up with, or None.
        """
        path.parent.mkdir(parents=True, exist_ok=True)

        # A fixed temporary name is a predictable path an attacker can plant a
        # symlink at: O_CREAT alone would then follow it and write wherever it
        # points, as root. O_EXCL refuses an existing entry of any kind, and
        # O_NOFOLLOW refuses a symlink, so neither a squatted regular file nor
        # a squatted link can redirect the write. A random suffix on top means
        # a loser of that race retries rather than failing.
        temporary = path.with_name(f".{path.name}.{os.urandom(6).hex()}.noust-tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW

        # The mode is set at creation. A chmod afterwards leaves a window in
        # which a file holding a database password is world-readable.
        descriptor = os.open(temporary, flags, mode)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                if owner is not None:
                    # Through the descriptor and before the rename: the
                    # directory may be another account's, and nothing after
                    # os.replace may touch the path by name.
                    os.fchown(handle.fileno(), owner[0], owner[1])
                    os.fchmod(handle.fileno(), mode & _PERMISSION_BITS)
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        _changed("write", path)

    def make_dir(
        self, path: Path, *, mode: int = 0o755, parents: bool = True, exist_ok: bool = True
    ) -> None:
        if not parents:
            path.mkdir(mode=mode, exist_ok=exist_ok)
            _changed("mkdir", path)
            return
        # pathlib applies the mode only to the leaf and creates the parents
        # with the process umask, which is how a 0700 secrets directory ends up
        # under a 0755 one.
        missing = []
        current = path
        while not current.exists() and current != current.parent:
            missing.append(current)
            current = current.parent
        if not missing and not exist_ok:
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(path))
        # The leaf is created last and without exist_ok, so a racer that
        # creates it after the walk above makes this call fail rather than
        # both callers believing the directory is theirs.
        for directory in reversed(missing):
            directory.mkdir(mode=mode)
        if missing:
            _changed("mkdir", path)

    def remove(self, path: Path, *, missing_ok: bool = True) -> None:
        path.unlink(missing_ok=missing_ok)
        _changed("remove", path)

    def remove_tree(self, path: Path) -> None:
        shutil.rmtree(path)
        _changed("remove_tree", path)

    def move(self, source: Path, destination: Path) -> None:
        shutil.move(str(source), str(destination))
        _changed("move", source, destination)

    def rename(self, source: Path, destination: Path) -> None:
        os.rename(source, destination)
        _changed("rename", source, destination)

    def copy_tree(
        self,
        source: Path,
        destination: Path,
        *,
        skip: Collection[str] = (),
        files_only: bool = False,
    ) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        _copy_directory(
            None,
            source,
            None,
            destination,
            str(source),
            str(destination),
            frozenset(skip),
            files_only,
        )
        _changed("copy_tree", source, destination)

    def chmod(
        self, path: Path, mode: int, *, follow_symlinks: bool = True, within: Path | None = None
    ) -> None:
        if follow_symlinks and within is None:
            path.chmod(mode)
        else:
            _chmod_entry(path, mode, within)
        _changed("chmod", path)

    def set_owner(self, path: Path, *, user: str, group: str, mode: int) -> None:
        _set_owner_entry(path, pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid, mode)
        _changed("chown", path)

    def own_entry(self, path: Path, *, within: Path, owner: tuple[int, int]) -> bool:
        changed = _own_entry(path, within, owner)
        if changed:
            _changed("chown", path)
        return changed

    def symlink(
        self,
        target: Path,
        link: Path,
        *,
        owner: tuple[int, int] | None = None,
        within: Path | None = None,
    ) -> None:
        # rename(2) replaces the destination in one step, so the new link is
        # built beside the old one and renamed over it. The random suffix is
        # not for uniqueness alone: symlink(2) never follows or reuses an
        # existing entry, so a name planted in advance makes this fail instead
        # of redirecting it, and an unpredictable name makes planting useless.
        temporary = f"{link.name}.tmp-{os.urandom(6).hex()}"
        with _directory_of(link, within) as parent:
            os.symlink(target, temporary, dir_fd=parent)
            placed = False
            try:
                if owner is not None and os.geteuid() == 0:
                    # lchown: the link's own owner, never what it names.
                    os.chown(temporary, owner[0], owner[1], dir_fd=parent, follow_symlinks=False)
                # os.replace, not shutil.move: when the destination is a link to a
                # directory, move() puts the new link *inside* that directory.
                os.replace(temporary, link.name, src_dir_fd=parent, dst_dir_fd=parent)
                placed = True
            finally:
                if not placed:
                    os.unlink(temporary, dir_fd=parent)
        _changed("symlink", link, target)


class DryRunFileSystem(FileSystem):
    """
    Records what would have happened and does nothing.

    This is the other half of ``--dry-run``. Without it the flag is a claim the
    program cannot keep, which is worse than not offering it.
    """

    def __init__(self, on_skip: Callable[[str], None] | None = None):
        """
        Args:
            on_skip: Called with a description of each change not made.
        """
        self._on_skip = on_skip
        self.skipped: list[str] = []

    def skip(self, description: str) -> None:
        """
        Record a change a real run would have made that is not a file: one outside this server.

        Args:
            description: What would have happened.
        """
        self._skip(description)

    def _skip(self, description: str) -> None:
        """
        Record a change that a real run would have made.

        Args:
            description: What would have happened.
        """
        self.skipped.append(description)
        if self._on_skip is not None:
            self._on_skip(description)

    def write_text(
        self,
        path: Path,
        content: str,
        *,
        mode: int = 0o644,
        owner: tuple[int, int] | None = None,
    ) -> None:
        self._skip(f"would write {path} ({len(content)} bytes, mode {mode:o})")

    def write_bytes(self, path: Path, content: bytes, *, mode: int = 0o644) -> None:
        self._skip(f"would write {path} ({len(content)} bytes, mode {mode:o})")

    def make_dir(
        self, path: Path, *, mode: int = 0o755, parents: bool = True, exist_ok: bool = True
    ) -> None:
        self._skip(f"would create directory {path} (mode {mode:o})")

    def remove(self, path: Path, *, missing_ok: bool = True) -> None:
        self._skip(f"would delete {path}")

    def remove_tree(self, path: Path) -> None:
        self._skip(f"would delete directory {path} and everything under it")

    def move(self, source: Path, destination: Path) -> None:
        self._skip(f"would move {source} to {destination}")

    def rename(self, source: Path, destination: Path) -> None:
        self._skip(f"would rename {source} to {destination}")

    def copy_tree(
        self,
        source: Path,
        destination: Path,
        *,
        skip: Collection[str] = (),
        files_only: bool = False,
    ) -> None:
        self._skip(f"would copy {source} to {destination}")

    def chmod(
        self, path: Path, mode: int, *, follow_symlinks: bool = True, within: Path | None = None
    ) -> None:
        self._skip(f"would set {path} to mode {mode:o}")

    def set_owner(self, path: Path, *, user: str, group: str, mode: int) -> None:
        self._skip(f"would give {path} to {user}:{group} (mode {mode:o})")

    def own_entry(self, path: Path, *, within: Path, owner: tuple[int, int]) -> bool:
        self._skip(f"would give {path} to {owner[0]}:{owner[1]} if it is another account's")
        return True

    def symlink(
        self,
        target: Path,
        link: Path,
        *,
        owner: tuple[int, int] | None = None,
        within: Path | None = None,
    ) -> None:
        self._skip(f"would link {link} to {target}")


class RecordingFileSystem(RealFileSystem):
    """
    A real filesystem that also records what it did.

    Used in tests that want the changes to happen inside ``tmp_path`` and also
    want to assert on them.
    """

    def __init__(self) -> None:
        self.changes: list[tuple[str, Path]] = []

    def write_text(
        self,
        path: Path,
        content: str,
        *,
        mode: int = 0o644,
        owner: tuple[int, int] | None = None,
    ) -> None:
        self.changes.append(("write", path))
        super().write_text(path, content, mode=mode, owner=owner)

    def write_bytes(self, path: Path, content: bytes, *, mode: int = 0o644) -> None:
        self.changes.append(("write", path))
        super().write_bytes(path, content, mode=mode)

    def make_dir(
        self, path: Path, *, mode: int = 0o755, parents: bool = True, exist_ok: bool = True
    ) -> None:
        self.changes.append(("mkdir", path))
        super().make_dir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    def remove(self, path: Path, *, missing_ok: bool = True) -> None:
        self.changes.append(("remove", path))
        super().remove(path, missing_ok=missing_ok)

    def remove_tree(self, path: Path) -> None:
        self.changes.append(("remove_tree", path))
        super().remove_tree(path)

    def move(self, source: Path, destination: Path) -> None:
        self.changes.append(("move", source))
        super().move(source, destination)

    def rename(self, source: Path, destination: Path) -> None:
        self.changes.append(("rename", source))
        super().rename(source, destination)

    def copy_tree(
        self,
        source: Path,
        destination: Path,
        *,
        skip: Collection[str] = (),
        files_only: bool = False,
    ) -> None:
        self.changes.append(("copy_tree", source))
        super().copy_tree(source, destination, skip=skip, files_only=files_only)

    def chmod(
        self, path: Path, mode: int, *, follow_symlinks: bool = True, within: Path | None = None
    ) -> None:
        self.changes.append(("chmod", path))
        super().chmod(path, mode, follow_symlinks=follow_symlinks, within=within)

    def set_owner(self, path: Path, *, user: str, group: str, mode: int) -> None:
        self.changes.append(("chown", path))
        super().set_owner(path, user=user, group=group, mode=mode)

    def own_entry(self, path: Path, *, within: Path, owner: tuple[int, int]) -> bool:
        self.changes.append(("chown", path))
        return super().own_entry(path, within=within, owner=owner)

    def symlink(
        self,
        target: Path,
        link: Path,
        *,
        owner: tuple[int, int] | None = None,
        within: Path | None = None,
    ) -> None:
        self.changes.append(("symlink", link))
        super().symlink(target, link, owner=owner, within=within)


_default_fs: FileSystem | None = None


def get_fs() -> FileSystem:
    """
    Return the filesystem of the rehearsal this context is inside, else the process-wide one.

    The process-wide one is created, real, on first use.

    Returns:
        The active filesystem.
    """
    global _default_fs
    if _default_fs is None:
        _default_fs = RealFileSystem()
    return rehearsal_scope.current_filesystem() or _default_fs


def set_fs(filesystem: FileSystem | None) -> None:
    """
    Replace the process-wide filesystem.

    Args:
        filesystem: The filesystem to install, or None to reset to the real one.
    """
    global _default_fs
    _default_fs = filesystem


def is_rehearsal() -> bool:
    """
    Report whether this invocation is a dry run.

    Most code should not ask: routing a change through the filesystem or the
    command runner is enough, and both refuse on their own. This exists for
    the one kind of change neither seam covers, a write to the SQLite store,
    where the honest answer is to roll the transaction back rather than to
    pretend the seam owns it.

    Returns:
        True when a rehearsing filesystem is installed.
    """
    return isinstance(get_fs(), DryRunFileSystem)


def withhold_outside(said: object, description: str) -> bool:
    """
    Keep a change outside this server from being made while this is a rehearsal.

    What a client of another service changes there (a DNS record) passes neither the runner nor
    the filesystem. The client asks this first, and when the answer is True it does not send the
    change: a plan is told of it, and ``--dry-run`` says it as it says a command it did not run.

    Args:
        said: What would change, as a :class:`~noust.core.server_text.ServerText`, for a plan.
        description: The same in English, for ``--dry-run``.

    Returns:
        True when this is a rehearsal and the change must not be sent.
    """
    if not is_rehearsal():
        return False
    if not rehearsal_scope.note_outside(said):
        filesystem = get_fs()
        if isinstance(filesystem, DryRunFileSystem):
            filesystem.skip(description)
    return True
