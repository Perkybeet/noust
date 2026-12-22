# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The connections a SQLite store keeps, one per thread, closed once that thread has ended.

The store, the metrics and the process observations each keep a connection per
thread, because a ``sqlite3.Connection`` is not meant to be shared by threads
that write at once. They used to keep it in a ``threading.local``, trusting that
the connection is closed when its thread ends and the local is dropped. It is
not: a connection holds its own statement cache and the cache holds the
connection, so only the cyclic garbage collector frees one, and on a console
with a large heap a full collection is rare. The console runs its handlers on
worker threads that end after ten idle seconds and are replaced by new ones, so
every quiet moment left an open file behind per database. A central reached its
limit of 1024 open files in under three days and then answered every request,
the console's own pages included, with "Too many open files".

:class:`ThreadConnections` records which thread each connection belongs to and,
before it opens a new one, closes those whose thread is gone, so a store holds
at most one connection per thread alive. A store that is dropped closes its
connections at once, except one that another thread may be reading with: the
console creates an :class:`ObservationStore` per request, and each one used to
leave its connection to the collector too.

A connection that fails while it is being set up is no different: it was opened, it is in the same
cycle, and nobody else has it to close. :func:`configure` is where a store sets one up, and closes it
when a statement fails. Without it, a store whose first statement cannot run (a ``PRAGMA
journal_mode=WAL`` on a database a read-only mount does not let it write, which is how
``noust-monitor``'s ``ProtectHome=read-only`` treats a store in the user location) left one
descriptor on the database file at every access, measured over a real read-only mount.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import weakref
from collections import deque
from collections.abc import Callable

logger = logging.getLogger(__name__)

__all__ = ["ThreadConnections", "configure"]

#: What the stores that were dropped had open for other threads, until the next connection is opened
#: and somebody can ask whether those threads have ended. A deque needs no lock to be added to.
_dropped: deque[tuple[threading.Thread, sqlite3.Connection]] = deque()


def configure(connection: sqlite3.Connection, *statements: str) -> sqlite3.Connection:
    """
    Set a new connection up, and close it when that fails.

    Args:
        connection: A connection that was just opened and is not shared yet.
        *statements: What to run on it, in order (``PRAGMA`` lines).

    Returns:
        The same connection, set up.

    Raises:
        sqlite3.Error: A statement failed; the connection is closed first, so a store that cannot
            be set up leaves no descriptor behind however many times it is asked.
    """
    try:
        for statement in statements:
            connection.execute(statement)
    except sqlite3.Error:
        _close(connection)
        raise
    return connection


class ThreadConnections:
    """
    One SQLite connection per thread for one store.

    A connection is used only by the thread that opened it, but it may be
    closed by another one once that thread has ended or the store is dropped,
    so the opener given to :meth:`get` must open it with
    ``check_same_thread=False``.
    """

    def __init__(self) -> None:
        """Start with no connection; each thread opens its own on first use."""
        self._lock = threading.Lock()
        self._by_thread: dict[threading.Thread, sqlite3.Connection] = {}
        # The finalizer holds the dictionary, never the store: holding the store
        # would keep it alive and the finalizer would never run.
        weakref.finalize(self, _let_go, self._by_thread)

    def get(self, opener: Callable[[], sqlite3.Connection]) -> sqlite3.Connection:
        """
        Return the calling thread's connection, opening it on first use.

        Args:
            opener: Opens and configures a new connection. It is passed on each
                call, rather than kept, so that this object never refers back to
                the store that owns it.

        Returns:
            The open connection belonging to the calling thread.
        """
        thread = threading.current_thread()
        connection = self._by_thread.get(thread)
        if connection is not None:
            return connection
        # Opened outside the lock: opening can wait on a busy database, and
        # the other threads already have theirs.
        connection = opener()
        with self._lock:
            ended = [other for other in self._by_thread if not other.is_alive()]
            stale = [self._by_thread.pop(other) for other in ended]
            self._by_thread[thread] = connection
        for old in [*stale, *_dropped_by_ended_threads()]:
            _close(old)
        return connection

    def close(self) -> None:
        """Close the calling thread's connection; its next :meth:`get` opens a new one."""
        with self._lock:
            connection = self._by_thread.pop(threading.current_thread(), None)
        if connection is not None:
            _close(connection)

    def open_count(self) -> int:
        """
        Count the connections this store holds.

        Returns:
            How many threads have a connection open.
        """
        with self._lock:
            return len(self._by_thread)


def _let_go(by_thread: dict[threading.Thread, sqlite3.Connection]) -> None:
    """
    Close the calling thread's connection of a store that was dropped, and leave the others for later.

    A read asks the store for its connection and then runs its statement on it, and between the two
    nothing holds the store. A store dropped right then (the console putting a server's data back) would
    close the connection under the statement, which SQLite answers by ending the whole process. So only
    the connection of a thread that has ended may be closed, and that is not asked here: the collector
    runs this wherever the thread is, which can be inside ``Thread.start()`` with the locks of the
    ``threading`` module held. ``is_alive()`` and ``current_thread()`` take those locks up to Python
    3.12, and a process that waits for itself there never starts a thread again. Nothing here takes a
    lock: nobody else has the dictionary of a store that is gone.

    Args:
        by_thread: The store's connections, by thread.
    """
    here = threading.get_ident()
    for thread, connection in by_thread.items():
        if thread.ident == here:
            _close(connection)
        else:
            _dropped.append((thread, connection))
    by_thread.clear()


def _dropped_by_ended_threads() -> list[sqlite3.Connection]:
    """
    Take what the stores that were dropped left, for whoever has just opened a connection to close.

    Returns:
        The connections whose thread has ended. One whose thread is alive is let go: that thread
        finishes with it, and it closes when it is collected.
    """
    closable = []
    while _dropped:
        try:
            thread, connection = _dropped.popleft()
        except IndexError:
            # Another thread took the last one.
            break
        if not thread.is_alive():
            closable.append(connection)
    return closable


def _close(connection: sqlite3.Connection) -> None:
    """
    Close a connection that nothing will use again.

    Args:
        connection: The connection to close.
    """
    try:
        connection.close()
    except sqlite3.Error as exc:
        # This is cleanup after a thread or a store that is gone. Nothing waits
        # on it, and a close that fails must not fail the request that happened
        # to trigger it.
        logger.warning("Could not close a SQLite connection nobody uses any more: %s", exc)
