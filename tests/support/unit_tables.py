# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The tables that say which units the applications have, for a store kept in memory.

``ServiceManager`` asks the store whose a unit is before it writes or removes it
(:func:`noust.managers.app_names.units_on_server`): the applications and the services a fake store
has in its lists, and the processes and the adopted units, which are read from the database.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager


class UnitTables:
    """Empty tables of processes and of adopted applications for a fake store."""

    _units_connection: sqlite3.Connection | None = None

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Cursor]:
        """
        Yields:
            A cursor on an in-memory database that holds them.
        """
        if self._units_connection is None:
            self._units_connection = sqlite3.connect(":memory:")
            self._units_connection.executescript(
                "CREATE TABLE apps (id INTEGER PRIMARY KEY, domain TEXT);"
                "CREATE TABLE app_processes (app_id INTEGER, name TEXT);"
                "CREATE TABLE app_adoption (app_id INTEGER, unit TEXT);"
            )
        yield self._units_connection.cursor()
