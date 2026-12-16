# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A connection that cannot be set up is closed, and does not stay open on the database file.

``noust-monitor`` runs with ``ProtectHome=read-only``. A store in the user location
(``~/.local/share/noust``) that no other process holds open is readable there and cannot be
written: SQLite opens the file, and the first statement that needs a journal
(``PRAGMA journal_mode=WAL``) fails with "unable to open database file". The connection had been
opened and nobody closed it, so every access to the store left one descriptor on ``noust.db``
until a full collection found it. Measured over a real read-only bind mount with the collector
off: 280 failed accesses left 280 descriptors. (A store that another process holds open, with its
``-wal`` and ``-shm`` beside it, opens fine under the same mount and leaks nothing: that is the
state of a server whose console is running, so this is not shown to be what one server's
586 descriptors were.) The three stores that keep one connection per thread
(:class:`~noust.core.store.NoustStore`, :class:`~noust.monitor.timeseries.MetricsStore` and
:class:`~noust.monitor.observation_store.ObservationStore`) set a connection up the same way, so
they are held to the same thing here.

A file that is not a database is how the failure is made: it is a real SQLite error on the very
statement that failed there, and needs no read-only mount. The collector is switched off, so what
is counted is what the code closed and not what a collection happened to find.
"""

from __future__ import annotations

import gc
import os
import sqlite3
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from noust.core.store import NoustStore
from noust.monitor.observation_store import ObservationStore
from noust.monitor.timeseries import MetricsStore

ATTEMPTS = 40


def descriptors_on(path: Path) -> int:
    """Count the descriptors this process holds open on a file."""
    held = 0
    for entry in os.listdir("/proc/self/fd"):
        try:
            if os.readlink(f"/proc/self/fd/{entry}") == str(path):
                held += 1
        except OSError:
            continue
    return held


@pytest.fixture
def no_collector() -> Iterator[None]:
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


def _noust(tmp_path: Path) -> tuple[Path, Callable[[], sqlite3.Connection]]:
    path = tmp_path / "noust.db"
    store = NoustStore(db_path=path)
    store._connections.close()
    return path, store._get_connection


def _metrics(tmp_path: Path) -> tuple[Path, Callable[[], sqlite3.Connection]]:
    path = tmp_path / "metrics.db"
    store = MetricsStore(db_path=path)
    store._connections.close()
    return path, store._get_connection


def _observations(tmp_path: Path) -> tuple[Path, Callable[[], sqlite3.Connection]]:
    path = tmp_path / "observations.db"
    store = ObservationStore(db_path=path)
    store._connections.close()
    return path, store._get_connection


STORES = {"noust": _noust, "metrics": _metrics, "observations": _observations}


def _fail_in_a_new_thread(connect: Callable[[], sqlite3.Connection]) -> bool:
    """Ask for this thread's connection from a thread that has none; say whether it failed."""
    failed: list[bool] = []

    def attempt() -> None:
        try:
            connect()
        except (sqlite3.Error, OSError):
            failed.append(True)
        else:
            failed.append(False)

    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join()
    return failed == [True]


@pytest.mark.parametrize("which", sorted(STORES))
def test_a_connection_that_cannot_be_set_up_is_not_left_open(
    tmp_path: Path, no_collector: None, which: str
) -> None:
    path, connect = STORES[which](tmp_path)
    # The store is in use, then its file turns into something SQLite cannot work with: the
    # connection of a thread that comes later opens it and fails on the journal.
    for companion in (path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        companion.unlink(missing_ok=True)
    path.write_bytes(b"not a database" * 400)
    before = descriptors_on(path)

    failures = sum(_fail_in_a_new_thread(connect) for _ in range(ATTEMPTS))

    assert failures == ATTEMPTS, "the file should have made every attempt fail"
    assert descriptors_on(path) - before == 0, (
        f"{descriptors_on(path) - before} descriptors left open on the database after "
        f"{ATTEMPTS} failed attempts"
    )
