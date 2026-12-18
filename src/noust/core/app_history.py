# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whose a row of history is, once the name it was written under has had another application.

Deployments and jobs outlive the application they were of: they have no foreign key to ``apps``
on purpose (``store.DEPLOYMENTS_SCHEMA_SQL``), so that the history of a broken application is still
there to read after it is deleted. They name it by its domain, and a domain is not an application:
once one is deleted the name is free, and the next application made on it, by any team, would read
the history of the one before as its own.

So the moment a name loses its application (``NoustStore.delete_app``, which every deletion and
every undo of a first deployment goes through) the rows written under it are marked
(``retired_history``) with the application that went, and the history of an application is the
rows of its names that carry no mark: what was written while it held them, and what its first
deployment wrote before it had a row of its own. A marked row is read only by a principal that sees
the whole server (:class:`~noust.core.teams.scoped.ScopedStore`), and by the team of the project a
first deployment was queued for (``first_deploys``), whose failed attempt it is.

A store from before the marks gets them once, when the table is made (:func:`settle`), from the
only thing that tells two holders of a name apart there: a row that ended before what holds its
name now was made is of an earlier one.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime

__all__ = ["EARLIER", "TABLE", "TABLES", "moment", "retire", "settle", "unmarked", "with_marks"]

#: The table of marks.
TABLE = "retired_history"

#: The tables of history that outlive an application, with the column that ends a row and the
#: one that starts it.
TABLES = {"deployments": ("finished_at", "started_at"), "jobs": ("finished_at", "created_at")}

#: The mark of a row of an earlier application nobody recorded (a store from before the marks, or
#: a first deployment undone before its application had a row).
EARLIER = 0

#: What a finished row says in each table: a running one is still being written by its job.
_FINISHED = {
    "deployments": "status != 'running'",
    "jobs": "status IN ('completed', 'failed', 'cancelled')",
}


def unmarked(table: str, column: str = "id") -> str:
    """
    Args:
        table: ``deployments`` or ``jobs``.
        column: The column of that table that holds the row's id, as the query names it.

    Returns:
        A condition, fixed text, true for a row no earlier application left.

    Raises:
        ValueError: ``table`` is not a table of history.
    """
    if table not in TABLES:
        raise ValueError(f"{table!r} is not a table of history")  # a typo in the caller
    # The table is one of TABLES, checked above; the column is code.
    return f"CAST({column} AS TEXT) NOT IN (SELECT row_id FROM {TABLE} WHERE row_table = '{table}')"  # noqa: S608


def _mark(cursor: sqlite3.Cursor, table: str, ids: list[object], app_id: int) -> None:
    """
    Args:
        cursor: A cursor inside the caller's transaction.
        table: ``deployments`` or ``jobs``.
        ids: The rows.
        app_id: The application they were of.
    """
    cursor.executemany(
        f"INSERT OR IGNORE INTO {TABLE} (row_table, row_id, app_id) VALUES (?, ?, ?)",  # noqa: S608
        [(table, str(row_id), app_id) for row_id in ids],
    )


def retire(cursor: sqlite3.Cursor, domain: str) -> None:
    """
    Mark the history written under a name as the application's that is leaving it.

    Called before the application's row is deleted, so its aliases are still there to be named.
    The marks of rows the history no longer keeps go at the same time.

    Args:
        cursor: A cursor inside the deletion's transaction.
        domain: The application's domain. When it has no row (a first deployment undone before
            it registered one), what was written under the name is marked :data:`EARLIER`.
    """
    # The row the deletion removes, found as the deletion finds it.
    cursor.execute("SELECT id FROM apps WHERE domain = ?", (domain,))
    row = cursor.fetchone()
    if row is None:
        cursor.execute("SELECT 1 FROM apps WHERE lower(domain) = ?", (domain.lower(),))
        if cursor.fetchone() is not None:
            return  # an application still holds the name: nothing leaves it
    app_id = int(row[0]) if row is not None else EARLIER
    names = {domain.lower()}
    if row is not None:
        cursor.execute("SELECT domain FROM domains WHERE app_id = ?", (app_id,))
        names |= {str(alias[0]).lower() for alias in cursor.fetchall()}
    marks = ", ".join("?" * len(names))
    for table in TABLES:
        # The tables and the conditions are code, and the names are bound.
        cursor.execute(
            f"SELECT id FROM {table} WHERE lower(domain) IN ({marks}) "  # noqa: S608
            f"AND {unmarked(table)}",
            sorted(names),
        )
        _mark(cursor, table, [found[0] for found in cursor.fetchall()], app_id)
        cursor.execute(
            f"DELETE FROM {TABLE} WHERE row_table = ? AND row_id NOT IN "  # noqa: S608
            f"(SELECT CAST(id AS TEXT) FROM {table})",
            (table,),
        )


def moment(text: object) -> datetime | None:
    """
    Args:
        text: A time as a row keeps it: ISO 8601, with an offset or in the server's local time.

    Returns:
        The moment, comparable with any other; None when there is none or it cannot be read.
    """
    if not isinstance(text, str) or not text:
        return None
    try:
        read = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return read.astimezone()


def _holders(cursor: sqlite3.Cursor) -> dict[str, datetime | None]:
    """
    Args:
        cursor: A cursor on the store.

    Returns:
        Each name something holds now (an application, an alias, a site), with when that was
        made: the application's creation for its domain, else the alias's, else the site's.
    """
    held: dict[str, datetime | None] = {}
    for sql in (
        "SELECT domain, created_at FROM sites",
        "SELECT domain, created_at FROM domains",
        "SELECT domain, created_at FROM apps",
    ):
        cursor.execute(sql)
        for domain, created in cursor.fetchall():
            held[str(domain).lower()] = moment(created)
    return held


def settle(cursor: sqlite3.Cursor) -> int:
    """
    Mark the history of a store from before the marks that is of an earlier application.

    A finished row is of an earlier application when nothing holds its name now, or when it
    ended before what holds the name now was made: a deployment of today's application ends
    after the application is registered, even the first, which starts before. A row whose times
    cannot be read is left to the name, as it was read before. A row still running is its job's.

    Args:
        cursor: A cursor inside the transaction that made the table.

    Returns:
        How many rows were marked.
    """
    held = _holders(cursor)
    marked = 0
    for table, (end, start) in TABLES.items():
        cursor.execute(
            f"SELECT id, domain, {end}, {start} FROM {table} "  # noqa: S608 - code
            f"WHERE domain IS NOT NULL AND {_FINISHED[table]}"
        )
        earlier = []
        for row_id, domain, ended, started in cursor.fetchall():
            name = str(domain).lower()
            since, until = held.get(name), moment(ended) or moment(started)
            if name not in held or (since is not None and until is not None and until < since):
                earlier.append(row_id)
        _mark(cursor, table, earlier, EARLIER)
        marked += len(earlier)
    return marked


def with_marks(cursor: sqlite3.Cursor, add_schema: Callable[[], None]) -> None:
    """
    Add the schema that holds the marks and, the one time it is made, settle the history.

    Args:
        cursor: A cursor inside the schema change's transaction.
        add_schema: Applies the schema version that makes the table.
    """

    def made() -> bool:
        cursor.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,))
        return cursor.fetchone() is not None

    first = not made()
    add_schema()
    if first and made():
        settle(cursor)
