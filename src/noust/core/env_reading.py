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

A file that is where it is named, through no link but root's own and the ones Noust makes to a
release, with no other name, and that root put there or can be read by whoever has its directory or
one above it, is that application's own: root reads it (:func:`_in_its_place`). Whose the directories above are does not
matter, and must not: the packages of before 2.0 gave ``/var/www/apps`` to ``www-data``, and who
holds that directory already puts what they like in the place of any application in it.

Any other file is read as each account that has a directory of its path (:func:`readers_of`), and
all of them have to be given the same: whatever one of them links or moves there, it reads nothing
it could not read itself. Two files that account cannot read are still read, as root, because root put them where they are: under
directories only root writes, and a file root owns, with no other name, in the account's own
directory (Noust writes an application's ``.env`` as root, 0600, when its variables are edited; the
next deployment hands it to the application).

Whenever root reads, the kernel is asked where the file it opened is, after opening it, so a link
swapped in on the way reads nothing; and the answer is walked from ``/`` and has to lead to that very
file (:func:`where_it_is`).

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

#: The links to a release in an application's directory, and how many parts of a path each takes.
_RELEASE_LINKS = {"current": 1, "workers": 1, "colors": 2}

#: What Noust keeps in an application's directory (``core/appdir/releases.py``).
_LAYOUT = {"shared", "releases", *_RELEASE_LINKS}

#: What the name of an application's own account starts with (``app_identity.ACCOUNT_PREFIX``).
APPLICATION_ACCOUNT = "noust-app-"

#: How many times a file that was replaced while it was looked at is looked at again.
_TRIES = 20

_MISSING = 3
_REFUSED = 4
_DENIED = 5


class Refused(ValueError):
    """The file is there and is not copied: unreadable to its owner, not a file, too large."""


class _Moved(Refused):
    """The file opened is no longer the one that is there: Noust replaces an ``.env`` at once."""


def copy_of(source: str | Path) -> Path:
    """
    Name the copy of an environment file.

    Args:
        source: The file, an absolute path.

    Returns:
        Its copy under :data:`COPIES`.
    """
    return COPIES / os.path.normpath(str(source)).lstrip("/")


def readers_of(source: str | Path) -> list[int]:
    """
    Decide which accounts a file that may have been linked is read as.

    Args:
        source: The file, an absolute path.

    Returns:
        The uids owning a directory of the path that root does not own, or one a link of it
        leads through, each once; none when root owns every one. Any of them could have put a
        link on the way.

    Raises:
        FileNotFoundError: A directory of the path is not there.
    """
    current = Path("/")
    owners: list[int] = []
    for part in Path(os.path.normpath(str(source))).parent.parts[1:]:
        current = current / part
        real = Path(os.path.realpath(current))
        for each in (current, *reversed(real.parents), real):
            owner = os.lstat(each).st_uid
            if owner != 0 and owner not in owners:
                owners.append(owner)
    return owners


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


def _named_by(source: str, real: str) -> bool:
    """
    Say whether a file is where it is named, through no link but one of Noust's to a release.

    Args:
        source: The path it was opened by, normalised.
        real: Where the kernel says it is.

    Returns:
        True for the same path, and for one under ``current``, ``workers`` or ``colors/<name>`` of
        an application whose file is under one of its ``releases``.
    """
    if source == real:
        return True
    parts, found = source.split("/"), real.split("/")
    for index, part in enumerate(parts):
        after = index + _RELEASE_LINKS.get(part, 0)
        if (
            index < after < len(parts)
            and found[: index + 1] == [*parts[:index], "releases"]
            and found[index + 2 :] == parts[after:]
        ):
            return True
    return False


def where_it_is(fd: int) -> tuple[str, list[os.stat_result]]:
    """
    Say where an open file is, proved from ``/`` and through no link.

    The kernel names a file by the mounts it was opened through, which are not always the ones of
    this process: the name alone is not believed.

    Args:
        fd: The file, open.

    Returns:
        Its real path, and every directory of it from ``/`` down.

    Raises:
        _Moved: Another file is there now, or none.
        Refused: The system does not say where it is.
    """
    asked = os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        real = os.readlink(f"/proc/self/fd/{fd}")
    except OSError as exc:
        raise Refused(f"the system does not say where it is: {exc}") from exc
    if not real.startswith("/"):
        raise Refused(f"the system does not say where it is: {real}")
    *directories, name = real.split("/")[1:]
    current = os.open("/", asked | os.O_DIRECTORY)
    try:
        above = [os.fstat(current)]
        for each in directories:
            inner = os.open(each, asked | os.O_DIRECTORY, dir_fd=current)
            os.close(current)
            current = inner
            above.append(os.fstat(current))
        entry = os.stat(name, dir_fd=current, follow_symlinks=False)
    except OSError as exc:
        raise _Moved(f"it is not at {real}, where the system says: {exc.strerror}") from exc
    finally:
        os.close(current)
    info = os.fstat(fd)
    if (entry.st_dev, entry.st_ino) != (info.st_dev, info.st_ino):
        raise _Moved(f"it is not the file at {real}, where the system says it is")
    return real, above


def _settled(source: str) -> str:
    """
    Follow the links only root could have made (``/var/www`` moved to another disk).

    Args:
        source: The path, normalised.

    Returns:
        The same path without them, up to the first directory others than root write in.
    """
    done, pending = "/", source.split("/")[1:]
    for _ in range(100):
        info = os.lstat(done)
        if not pending or info.st_uid != 0 or info.st_mode & 0o022:
            break
        step = os.path.join(done, pending[0])
        if stat.S_ISLNK(os.lstat(step).st_mode):
            pending[:1] = os.readlink(step).split("/")
            if not pending[0]:
                done = "/"
            pending = [part for part in pending if part not in ("", ".")]
        elif pending[0] == "..":
            done, pending = os.path.dirname(done), pending[1:]
        else:
            done, pending = step, pending[1:]
    return os.path.normpath(os.path.join(done, *pending))


def _reads(uid: int, info: os.stat_result) -> bool:
    """
    Say whether an account can read a file by its owner, its group and its mode.

    Args:
        uid: The account.
        info: The file.

    Returns:
        True when it can.
    """
    if info.st_uid == uid or info.st_mode & 0o004:
        return True
    try:
        account = pwd.getpwuid(uid)
    except KeyError:
        return False
    return bool(info.st_mode & 0o040) and info.st_gid in os.getgrouplist(
        account.pw_name, account.pw_gid
    )


def _is_an_applications(uid: int) -> bool:
    """
    Say whether an account is the one of an application of Noust's.

    Args:
        uid: The account.

    Returns:
        True by its name.
    """
    try:
        return pwd.getpwuid(uid).pw_name.startswith(APPLICATION_ACCOUNT)
    except KeyError:
        return False


def _is_its_directorys(info: os.stat_result, real: str, above: list[os.stat_result]) -> bool:
    """
    Say whether a file is of whoever has its directory or one above, by who put it there.

    Args:
        info: The file.
        real: Its path.
        above: Every directory of that path, its own the last.

    Returns:
        False for the private file of an account that has neither the first of them that is not
        root's nor the last, for one under a directory of root's where others can rename what
        there is, and for anything another account keeps inside the directory of an application,
        which can rename it.
    """
    directory = above[-1]
    if any(
        each.st_uid == 0 and each.st_mode & 0o022 and not each.st_mode & 0o1000 for each in above
    ):
        return False
    owners = [each.st_uid for each in above if each.st_uid]
    if any(_is_an_applications(uid) for uid in {*owners} - {directory.st_uid}):
        return False
    # The application's directory, by what Noust keeps in it, and what is inside: from the first
    # that is not root's on, all of them are of one account.
    first = next((i for i, part in enumerate(real.split("/")[1:]) if part in _LAYOUT), len(above))
    inside = [each.st_uid for each in above[first:]]
    while inside and inside[0] == 0:
        del inside[0]
    if len(set(inside)) > 1:
        return False
    if directory.st_uid and info.st_uid == 0:
        return True
    if any(_reads(uid, info) for uid in {*owners[:1], *owners[-1:]}):
        return True
    return directory.st_uid == 0 and not directory.st_mode & 0o022


def _in_its_place(source: str) -> bytes | None:
    """
    Read, as root, a file that is the application's own by where it is and whose.

    The file is opened once, for no more than to ask about it, and that is what is judged and
    read: what is swapped meanwhile changes nothing.

    Args:
        source: The file, normalised.

    Returns:
        What it holds; None when it is not such a file, or is not there.

    Raises:
        Refused: It is larger than :data:`LIMIT`.
    """
    for _ in range(_TRIES):
        try:
            named = _settled(source)
            fd = os.open(named, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return None
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
                return None
            real, above = where_it_is(fd)
            if not _named_by(named, real) or not _is_its_directorys(info, real, above):
                return None
        except _Moved:
            continue
        except Refused:
            return None
        else:
            try:
                return _read(f"/proc/self/fd/{fd}")
            except OSError:
                return None
        finally:
            os.close(fd)
    return None


def _only_root_writes(fd: int) -> None:
    """
    Refuse an open file unless root alone could have put it where it is.

    Args:
        fd: The file, open.

    Raises:
        Refused: A directory of its real path is another account's, or others may write in it.
    """
    real, above = where_it_is(fd)
    if any(each.st_uid != 0 or each.st_mode & 0o022 for each in above):
        raise Refused(f"a directory of {real} is written by others than root")


def _linked_by_root(source: str) -> Callable[[int], None]:
    """
    Accept an open file only root could have put where it is, and only root have linked.

    Args:
        source: The path it was opened by, normalised.

    Returns:
        The judge of an open file, for :func:`_read`.
    """

    def judge(fd: int) -> None:
        _only_root_writes(fd)
        if not _named_by(_settled(source), where_it_is(fd)[0]):
            raise Refused("a link others than root could have made leads to it")

    return judge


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
        if info.st_uid != 0 or info.st_nlink != 1 or where_it_is(fd)[1][-1].st_uid != reader:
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
        if info.st_uid != reader or where_it_is(fd)[1][-1].st_uid != reader:
            put_by_root(fd)

    return judge


def read_in_place(source: str | Path) -> bytes | None:
    """
    Read an environment file for Noust itself, judging where the file it opened is.

    The process that asks has threads (the console), so it does not fork to read as the owner:
    root opens the file and reads it only when the kernel says it is in a directory of the one
    account :func:`readers_of` names, and is that account's or put there by root. A link to another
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
    if (own := _in_its_place(source)) is not None:
        return own
    try:
        judges = [_in_its_directory(uid) for uid in readers_of(source)]
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(exc.strerror or str(exc)) from exc

    def placed(fd: int) -> None:
        for judge in judges or [_linked_by_root(source)]:
            judge(fd)

    return _as_root(source, placed)


def read_as_owner(source: str | Path) -> bytes | None:
    """
    Read an environment file with the rights of the accounts :func:`readers_of` names.

    Args:
        source: The file, an absolute path.

    Returns:
        What it holds, or None when it is not there.

    Raises:
        Refused: It is there and one of them cannot read it, or it is not a plain file.
    """
    source = os.path.normpath(str(source))
    if os.geteuid() != 0:
        return _as_root(source, None)
    if (own := _in_its_place(source)) is not None:
        return own
    try:
        uids = readers_of(source)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise Refused(exc.strerror or str(exc)) from exc
    if not uids:
        return _as_root(source, _linked_by_root(source))
    first, *others = [_as_account(source, uid) for uid in uids]
    if any(other != first for other in others):
        raise Refused("it changed while it was read")
    return first


def _as_account(source: str, uid: int) -> bytes | None:
    """
    Read a file in a process of its own that is only that account.

    Args:
        source: The file.
        uid: The account.

    Returns:
        What it holds, or None when it is not there.

    Raises:
        Refused: The account cannot read it, and root did not put it in the account's directory.
    """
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
