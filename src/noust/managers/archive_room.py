# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The room an archive may unpack into: the free space of the filesystem it is extracted on, less a margin.

An archive's size limit (a backup's 256 GiB, a volume's 1 TiB) says what Noust is willing to unpack, not
what the disk can hold: a 200 KB archive of zeros declares 200 MB, and one of 200 MB declares 200 GB. So
every extraction (:func:`noust.managers.source_manager.extract_archive`, which a restore, a volume's
restore, Noust's own restore, a database dump and an uploaded tree all go through) is also held to the
room the destination has. Each member is counted by the size its header declares before a byte of it is
written, and again by what is really written, so the filesystem never fills past the margin, whatever
the archive claims: the applications' databases and logs on the same disk keep writing.

The whole archive is not summed before the first member: for a ``.tar.gz`` that means decompressing it
twice, and counting each member before it is written gives the same guarantee.
"""

from __future__ import annotations

import shutil
import tarfile
from pathlib import Path

from noust.core.exceptions import NoustError, SourceError
from noust.core.server_text import say

__all__ = ["MARGIN_CEILING", "MARGIN_SHARE", "margin", "refuse_past", "require_room_for", "room"]

#: The share of a filesystem an extraction leaves free (one twentieth).
MARGIN_SHARE = 20

#: The most the margin keeps free: what a database or a log needs for a while.
MARGIN_CEILING = 1024**3


def margin(total: int) -> int:
    """
    Args:
        total: A filesystem's size in bytes.

    Returns:
        What an extraction leaves free of it: a twentieth, at most :data:`MARGIN_CEILING`.
    """
    return min(total // MARGIN_SHARE, MARGIN_CEILING)


def room(destination: Path) -> int | None:
    """
    Measure what an extraction into a directory may write.

    Args:
        destination: The directory, which exists.

    Returns:
        Its filesystem's free bytes less the margin (never below zero); None when the filesystem cannot
        be measured, and then only the archive's own limit holds.
    """
    try:
        usage = shutil.disk_usage(destination)
    except OSError:
        return None
    return max(usage.free - margin(usage.total), 0)


def refuse_past(
    total: int, available: int | None, name: str, *, error: type[NoustError] = SourceError
) -> None:
    """
    Refuse an extraction whose running total no longer fits.

    Args:
        total: The bytes counted so far, declared or written.
        available: What :func:`room` measured; None when it could not.
        name: The member being counted.
        error: What to raise.

    Raises:
        NoustError: ``error``, when the total is past the room.
    """
    if available is not None and total > available:
        raise error.from_text(say("archive_room.does_not_fit", name=name, room=str(available)))


def require_room_for(
    archive: Path, destination: Path, *, error: type[NoustError] = SourceError
) -> None:
    """
    Refuse a tar archive that another program will extract, before it starts, when it does not fit.

    For what is extracted by a program and not by the extractor (a PostgreSQL base backup, unpacked
    by ``tar`` as the engine's account). A tar member's header says exactly how much follows it, so
    the sum is what will be written; the reading stops at the member that does not fit.

    Args:
        archive: The archive, compressed or not.
        destination: The directory it will be extracted into, which exists.
        error: What to raise.

    Raises:
        NoustError: ``error``, when it does not fit. An archive that cannot be read is left to the
            extraction, which says what is wrong with it.
    """
    available = room(destination)
    if available is None:
        return
    total = 0
    try:
        with tarfile.open(archive, "r:*") as handle:
            for member in handle:
                if member.isfile():
                    total += member.size
                    refuse_past(total, available, member.name, error=error)
    except (tarfile.TarError, OSError, EOFError):
        return
