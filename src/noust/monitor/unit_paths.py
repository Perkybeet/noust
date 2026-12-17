# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where the monitor's unit lets it write, said once for what writes the unit and what reads it (item 229).

The unit runs with ``ProtectSystem=strict``: everything is read-only but what it names, and
``StateDirectory=`` names ``/var/lib/noust``. The store is there on a server that keeps it there, and
in ``~/.local/share/noust`` on one whose inventory never moved (:mod:`noust.core.store` keeps using
it, because it is where the inventory is): the unit then has to open that directory, the directory
and not only the file, since SQLite's write-ahead log is made beside it. The unit's writer asks
:func:`store_directory` and :func:`read_write_line`; ``noust setup doctor`` asks :func:`lets_write`
of a unit written before.
"""

from __future__ import annotations

import re
from pathlib import Path

__all__ = ["lets_write", "opened_paths", "read_write_line", "store_directory"]

#: A path a unit line can carry as it is: systemd splits on spaces and reads ``%`` as a specifier.
_PLAIN_PATH = re.compile(r"/[A-Za-z0-9_./@+:-]*")

#: What systemd allows before a path of ``ReadWritePaths=``: ``-`` (may be missing), ``+``, ``!``.
_PREFIXES = "-+!"


def store_directory(store: Path, state: Path) -> Path | None:
    """
    Say which directory the unit must open for the store.

    Args:
        store: The store's file (:class:`~noust.core.store.NoustStore` decides it).
        state: The state directory, which ``StateDirectory=`` already opens.

    Returns:
        The store's directory, or None when it is the state directory.
    """
    directory = store.parent
    return None if directory.resolve() == state.resolve() else directory


def read_write_line(directory: Path) -> str | None:
    """
    Write the line of a unit that opens a directory.

    Args:
        directory: The directory.

    Returns:
        ``ReadWritePaths=-<directory>`` (the ``-`` so that a directory that is not there does not
        stop the unit), or None for a path a unit line cannot carry as it is: a name with a space
        or a ``%`` would open something else, so none is better.
    """
    text = str(directory)
    if not _PLAIN_PATH.fullmatch(text):
        return None
    return f"ReadWritePaths=-{text}"


def _values(unit_text: str, key: str) -> list[str]:
    """
    Read every value of a directive of a unit.

    Args:
        unit_text: The unit file.
        key: The directive's name.

    Returns:
        The text after ``key=`` of each line that sets it, in order.
    """
    prefix = f"{key}="
    return [
        line[len(prefix) :].strip() for line in unit_text.splitlines() if line.startswith(prefix)
    ]


def opened_paths(unit_text: str) -> list[Path]:
    """
    Read the paths a unit opens with ``ReadWritePaths=``.

    Args:
        unit_text: The unit file.

    Returns:
        Each path, without the prefixes systemd allows before it.
    """
    found: list[Path] = []
    for value in _values(unit_text, "ReadWritePaths"):
        found.extend(Path(word.lstrip(_PREFIXES)) for word in value.split())
    return found


def lets_write(unit_text: str, directory: Path, *, state: Path) -> bool:
    """
    Say whether a unit lets its process write in a directory.

    Args:
        unit_text: The unit file.
        directory: Where it would write.
        state: What ``StateDirectory=`` opens.

    Returns:
        True when the unit closes nothing (it has no ``ProtectSystem=strict``: an operator's own
        unit, or a very old one), when ``StateDirectory=`` covers the directory, or when a path it
        opens is the directory or above it.
    """
    if "strict" not in _values(unit_text, "ProtectSystem"):
        return True
    if _values(unit_text, "StateDirectory") and (directory == state or state in directory.parents):
        return True
    return any(
        opened == directory or opened in directory.parents for opened in opened_paths(unit_text)
    )
