# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The transaction a read runs in: the one place that writes how a read begins and how it ends.

A read is held by the database server, not by a list of words (rule 4): the console's read mode,
the explorer's reads and the metrics run as an account that may only read, inside a transaction the
server keeps read-only. How that transaction ends matters as much as how it begins.

PostgreSQL ends it with ``ROLLBACK``. A read has nothing to keep, and what PostgreSQL delivers only
when a transaction commits is never delivered by one rolled back: a ``NOTIFY`` (``pg_notify``),
which a read-only transaction accepts and which reaches every session that ``LISTEN`` s on its
channel, an application's queue among them. Sequences are outside transactions, and the read-only
account cannot advance one anyway (``nextval`` needs ``USAGE`` or ``UPDATE`` on it, and a read-only
transaction refuses it).

``tests/test_database_read_transaction.py`` fails on another module that spells a read's transaction.
"""

from __future__ import annotations

__all__ = ["PG_BEGIN", "PG_END", "pg_commands", "pg_script"]

#: How a read of PostgreSQL begins.
PG_BEGIN = "BEGIN READ ONLY"

#: How it ends: never with a commit.
PG_END = "ROLLBACK"


def pg_commands(*statements: str) -> list[str]:
    """
    Wrap statements for psql's ``-c``, one each.

    Args:
        *statements: What to run, each one statement.

    Returns:
        psql's arguments: ``-c`` and a command, the transaction first and its end last.
    """
    return [arg for command in (PG_BEGIN, *statements, PG_END) for arg in ("-c", command)]


def pg_script(sql: str) -> str:
    """
    Wrap a script for psql's ``-f -``.

    Args:
        sql: One statement or more, built by Noust; a trailing ``;`` is dropped.

    Returns:
        The script: the transaction, the statements and its end.
    """
    return f"{PG_BEGIN};\n{sql.rstrip().rstrip(';')};\n{PG_END};\n"
