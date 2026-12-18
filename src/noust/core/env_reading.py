#!/usr/bin/python3 -I
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
An application's environment file, read with the rights of the account that owns it.

systemd reads ``EnvironmentFile=`` as root, and an application's ``.env`` is in a directory its own
account writes: that account could put there a link to another application's ``.env`` (or to any
file of the machine), and its next start would be given what that file says. So no unit Noust
writes loads a file of an application directly. It loads a copy root keeps under
:data:`COPIES`, made just before by ``noust-env@<path>.service``, which runs this file with the
path; and a build's transient unit loads a copy the runner makes the same way.

The copy is read as the account that owns the first directory of the path that root does not own
(the application's directory): whatever that account links or moves there, it reads nothing it
could not read itself. Two files that account cannot read are still read, as root, because root
put them where they are: under directories only root writes, and a file root owns, with no other
name, in the account's own directory (Noust writes an application's ``.env`` as root, 0600, when
its variables are edited; the next deployment hands it to the application). In both cases the
kernel is asked where the file it opened is, after opening it, so a link swapped in on the way
reads nothing.

This module is run by the system's ``python3`` from a copy Noust writes beside its data, so it
imports nothing but the standard library: a unit must start even if the installed Noust is a
different version, or no longer there.
"""

from __future__ import annotations

import logging
import os
import pwd
import stat
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

#: Where root keeps the copies: the same path as the file, under this directory.
COPIES = Path("/run/noust-env")

#: The largest file copied; an environment file is a few kilobytes.
LIMIT = 1 << 20

_MISSING = 3
_REFUSED = 4
_DENIED = 5


class Refused(ValueError):
    """The file is there and is not copied: unreadable to its owner, not a file, too large."""


def copy_of(source: str | Path) -> Path:
    """
    Name the copy of an environment file.

    Args:
        source: The file, an absolute path.

    Returns:
        Its copy under :data:`COPIES`.
    """
    return COPIES / os.path.normpath(str(source)).lstrip("/")


def reader_of(source: str | Path) -> int:
    """
    Decide which account a file is read as.

    Args:
        source: The file, an absolute path.

    Returns:
        The uid owning the first directory of the path that root does not own; 0 when root owns
        every one.

    Raises:
        FileNotFoundError: A directory of the path is not there.
    """
    current = Path("/")
    for part in Path(os.path.normpath(str(source))).parent.parts[1:]:
        current = current / part
        owner = os.lstat(current).st_uid
        if owner != 0:
            return owner
    return 0


def _read(source: str, placed: Callable[[int], None] | None = None) -> bytes:
    """
    Read a regular file, never waiting on a pipe or a device.

    Args:
        source: The file.
        placed: Judges the open file before a byte of it is read; None reads any.

    Returns:
        What it holds.

    Raises:
        FileNotFoundError: It is not there.
        Refused: It is not a regular file, it is larger than :data:`LIMIT`, or ``placed`` refused it.
        OSError: It cannot be opened.
    """
    fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused("it is not a regular file")
        if placed:
            placed(fd)
        chunks = []
        size = 0
        while size <= LIMIT:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > LIMIT:
            raise Refused(f"it is larger than {LIMIT} bytes")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _only_root_writes(fd: int) -> None:
    """
    Refuse an open file unless root alone could have put it where it is.

    Args:
        fd: The file, open.

    Raises:
        Refused: A directory of its real path is another account's, or others may write in it.
    """
    directory = os.path.dirname(os.readlink(f"/proc/self/fd/{fd}"))
    while True:
        info = os.lstat(directory)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise Refused(f"{directory} is written by others than root")
        if directory == "/":
            return
        directory = os.path.dirname(directory)


def _put_by_root(reader: int) -> Callable[[int], None]:
    """
    Accept an open file root owns, with no other name, in a directory of the account.

    Args:
        reader: The account the file is read for.

    Returns:
        The judge of an open file, for :func:`_read`.
    """

    def judge(fd: int) -> None:
        info = os.fstat(fd)
        directory = os.path.dirname(os.readlink(f"/proc/self/fd/{fd}"))
        if info.st_uid != 0 or info.st_nlink != 1 or os.lstat(directory).st_uid != reader:
            raise Refused(f"its owner (uid {reader}) cannot read it")

    return judge


def _in_its_directory(reader: int) -> Callable[[int], None]:
    """
    Accept an open file in a directory of the account: its own, or one root put there.

    Args:
        reader: The account the file is read for.

    Returns:
        The judge of an open file, for :func:`_read`.
    """
    put_by_root = _put_by_root(reader)

    def judge(fd: int) -> None:
        info = os.fstat(fd)
        directory = os.path.dirname(os.readlink(f"/proc/self/fd/{fd}"))
        if info.st_uid != reader or os.lstat(directory).st_uid != reader:
            put_by_root(fd)

    return judge


def read_in_place(source: str | Path) -> bytes | None:
    """
    Read an environment file for Noust itself, judging where the file it opened is.

    The process that asks has threads (the console), so it does not fork to read as the owner:
    root opens the file and reads it only when the kernel says it is in a directory of the account
    :func:`reader_of` names, and is that account's or put there by root. A link to another
    account's file, or to the system's, is refused, as :func:`read_as_owner` refuses it.

    Args:
        source: The file, an absolute path.

    Returns:
        What it holds, or None when it is not there.

    Raises:
        Refused: It is not a plain file, or it is not where its account keeps its own.
    """
    source = os.path.normpath(os.path.abspath(str(source)))
    if os.geteuid() != 0:
        return _as_root(source, None)
    try:
        uid = reader_of(source)
    except FileNotFoundError:
        return None
    return _as_root(source, _only_root_writes if uid == 0 else _in_its_directory(uid))


def read_as_owner(source: str | Path) -> bytes | None:
    """
    Read an environment file with the rights of the account :func:`reader_of` names.

    Args:
        source: The file, an absolute path.

    Returns:
        What it holds, or None when it is not there.

    Raises:
        Refused: It is there and that account cannot read it, or it is not a plain file.
    """
    source = os.path.normpath(str(source))
    try:
        uid = reader_of(source)
    except FileNotFoundError:
        return None
    if os.geteuid() != 0 or uid == 0:
        return _as_root(source, _only_root_writes if os.geteuid() == 0 else None)
    # Asked before the fork: the runner forks from a process with threads, and a child of one
    # must not take the locks a name lookup takes.
    try:
        account = pwd.getpwuid(uid)
        groups, gid = os.getgrouplist(account.pw_name, account.pw_gid), account.pw_gid
    except KeyError:
        groups, gid = [], uid
    readable, writable = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the child is measured on real machines
        os.close(readable)
        code = 0
        try:
            os.setgroups(groups)
            os.setgid(gid)
            os.setuid(uid)
            data = b"\0" + _read(source)
        except FileNotFoundError:
            data, code = b"", _MISSING
        except PermissionError:
            data, code = b"", _DENIED
        except (OSError, Refused) as exc:
            data = b"\1" + str(getattr(exc, "strerror", None) or exc).encode()
            code = _REFUSED
        with os.fdopen(writable, "wb") as out:
            out.write(data)
        os._exit(code)
    os.close(writable)
    with os.fdopen(readable, "rb") as given:
        data = given.read()
    _, status = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(status)
    if code == _MISSING:
        return None
    if code == _DENIED:
        return _as_root(source, _put_by_root(uid))
    if code == 0 and data[:1] == b"\0":
        return data[1:]
    reason = data[1:].decode(errors="replace") if data[:1] == b"\1" else f"exit {code}"
    raise Refused(f"its owner (uid {uid}) cannot read it: {reason}")


def _as_root(source: str, placed: Callable[[int], None] | None) -> bytes | None:
    """
    Read a file with this process's own rights.

    Args:
        source: The file.
        placed: What the open file must satisfy, for :func:`_read`.

    Returns:
        What it holds, or None when it is not there.

    Raises:
        Refused: It cannot be read, or ``placed`` refused it.
    """
    try:
        return _read(source, placed)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(exc.strerror or str(exc)) from exc


def _write_root_only(path: Path, data: bytes) -> None:
    """
    Write a file only root reads, replacing what was there at once.

    Args:
        path: The file.
        data: What it holds.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(data)
    os.replace(temporary, path)


def refresh(source: str | Path, copies: Path = COPIES) -> Path | None:
    """
    Make the copy of one environment file, or remove it when the file is not there.

    Args:
        source: The file, an absolute path.
        copies: The directory of the copies.

    Returns:
        The copy, or None when there is none.

    Raises:
        Refused: The file is there and is not copied (the old copy is removed too).
    """
    copy = copies / os.path.normpath(str(source)).lstrip("/")
    try:
        data = read_as_owner(source)
    except Refused:
        copy.unlink(missing_ok=True)
        raise
    if data is None:
        copy.unlink(missing_ok=True)
        return None
    _write_root_only(copy, data)
    return copy


def copies_for(sources: Iterable[Path], directory: Path, stem: str) -> tuple[Path, ...]:
    """
    Copy the environment files a transient unit loads, for it to load the copies instead.

    systemd would read each one as root; the copy is read as its owner (:func:`read_as_owner`).

    Args:
        sources: The files, each optional.
        directory: A directory only root writes.
        stem: What the copies' names start with; :func:`forget` removes them by it.

    Returns:
        The copies, in the same order, of the files that are there.

    Raises:
        Refused: One is there and is not copied.
    """
    made = []
    for index, source in enumerate(sources):
        data = read_as_owner(source)
        if data is not None:
            copy = directory / f"{stem}.{index}.app.env"
            _write_root_only(copy, data)
            made.append(copy)
    return tuple(made)


def forget(env_file: Path) -> None:
    """
    Remove a transient unit's environment file and the copies :func:`copies_for` made beside it.

    Args:
        env_file: ``<stem>.env``.
    """
    for path in (env_file, *env_file.parent.glob(f"{env_file.name[:-4]}.*.app.env")):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logging.getLogger(__name__).warning("%s was not removed: %s", path, exc)


def main(argv: Sequence[str]) -> int:
    """
    Make the copy of the file a ``noust-env@`` unit names.

    Args:
        argv: The program and the file's path.

    Returns:
        0 when the copy is made or there is nothing to copy; 1 when the file is refused, which
        fails the unit, and with it the start of the application's.
    """
    if len(argv) != 2 or not argv[1].startswith("/"):
        sys.stderr.write("usage: env-load /absolute/path/of/.env\n")
        return 2
    try:
        copy = refresh(argv[1])
    except Refused as exc:
        sys.stderr.write(f"{argv[1]} is not loaded: {exc}\n")
        return 1
    sys.stdout.write(f"{argv[1]}: {'copied' if copy else 'not there, nothing to load'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
