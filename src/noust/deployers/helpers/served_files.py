# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the web server answers with for an application, kept to the application's own files.

nginx and Apache follow the links of the directory they serve, with the rights of their own account,
which reads more than one application's files. A repository and its build choose the links of that
directory, so each is followed here as the web server would before the directory is served.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from noust.core.appdir.releases import SHARED_DIR

#: Followed links before a path is taken for a loop, the kernel's own number.
_MAX_LINKS = 40

#: What the packages of the system install, readable by everyone: a virtual environment's ``python``.
_SYSTEM = Path("/usr")

#: The one name with a dot in front that the sites answer for; the rest they refuse.
_WELL_KNOWN = ".well-known"


def leads_out(path: Path, application: Path) -> bool:
    """
    Say whether a directory a site is given is somewhere other than its application.

    Args:
        path: The directory, as it goes in the site; it may not be there yet.
        application: The application's directory.

    Returns:
        True when the web server would go out of the application, or round a loop, to reach it.
    """
    root = application.resolve()
    place = _destination(path, root / SHARED_DIR)
    return place is None or not _is_own(place, root)


def links_leading_out(served: Path, application: Path) -> Iterator[tuple[Path, Path]]:
    """
    Find what a served directory would answer with that is not the application's.

    Args:
        served: The directory the web server is given.
        application: The application's directory, its releases and ``shared/`` inside.

    Yields:
        Each link and where it leads; the directory itself when it is not in the application. A
        link into ``shared/`` is followed no further: what is put there is the operator's. A
        link to an environment file is never the site's.
    """
    root = application.resolve()
    shared = root / SHARED_DIR
    place = _destination(served, shared)
    if place is None or not _is_own(place, root):
        yield served, place or served
        return
    # A link to another directory of the application puts that one in the site too, so it is
    # looked at like the first, once.
    pending, seen = [place], {place}
    while pending:
        for entry in _entries(pending.pop()):
            if not entry.is_symlink():
                if entry.is_dir() and entry not in seen:
                    seen.add(entry)
                    pending.append(entry)
                continue
            place = _destination(entry, shared)
            if place is None or not (_is_own(place, root) or place.is_relative_to(_SYSTEM)):
                yield entry, place or entry
            elif (
                place not in seen
                and place.is_relative_to(root)
                and not place.is_relative_to(shared)
                and place.is_dir()
            ):
                seen.add(place)
                pending.append(place)


def _entries(directory: Path) -> Iterator[Path]:
    """
    List what the sites answer for in a directory.

    Args:
        directory: The directory.

    Yields:
        Its entries, but for the names with a dot in front every site refuses (``.venv``).
    """
    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.startswith(".") or entry.name == _WELL_KNOWN:
                yield directory / entry.name


def _is_own(place: Path, root: Path) -> bool:
    """
    Say whether a path is an application's to serve.

    Args:
        place: The path, with no link left in it.
        root: The application's directory.

    Returns:
        True inside it, for anything but an environment file.
    """
    return place.is_relative_to(root) and not place.name.startswith(".env")


def _destination(path: Path, stop: Path) -> Path | None:
    """
    Follow a path to where it ends, or to the directory whose content is not judged.

    Args:
        path: The path.
        stop: That directory.

    Returns:
        Where it leads, whether or not it is there; None for a loop.
    """
    pending = list(reversed(path.absolute().parts[1:]))
    current = Path("/")
    followed = 0
    while pending:
        part = pending.pop()
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            if current.is_relative_to(stop) and ".." not in pending:
                return current
            followed += 1
            if followed > _MAX_LINKS:
                return None
            target = PurePosixPath(os.readlink(current))
            current = Path("/") if target.is_absolute() else current.parent
            pending.extend(reversed([name for name in target.parts if name != "/"]))
    return current
