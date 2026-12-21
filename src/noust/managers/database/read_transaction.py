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

MySQL and MariaDB read the console's statement through the ``mysql`` client, which reads the text it
is given as a script: ``DELIMITER`` (one of the two client commands ``--binary-mode`` still obeys)
splits one statement into several, and a ``COMMIT`` among them would end the read-only transaction
before the next one ran. So the operator's statement never reaches the client as text: it travels
as a hexadecimal literal into a user variable, and the server prepares and executes it as one
statement (``PREPARE`` takes exactly one), inside a session and a transaction both read-only, which
is rolled back. What the server will not prepare (``SHOW WARNINGS`` on MySQL) is refused by the
server with its own message. What Noust itself builds for a read (the explorer's pages, whose values
are already hexadecimal literals) keeps its text inside the same frame.

``tests/test_database_read_transaction.py`` fails on another module that spells a read's transaction.
"""

from __future__ import annotations

import re

__all__ = [
    "MY_BEGIN",
    "MY_END",
    "PG_BEGIN",
    "PG_END",
    "my_echo",
    "my_frame",
    "my_statement",
    "pg_commands",
    "pg_script",
]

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


#: How a read of MySQL or MariaDB begins: the session and its transaction both read-only, so
#: neither a statement that ends the transaction nor one after it can write.
MY_BEGIN = "SET SESSION TRANSACTION READ ONLY;\nSTART TRANSACTION READ ONLY;\n"

#: How it ends.
MY_END = "ROLLBACK;\n"


def my_frame(sql: str, *, limit: str = "") -> str:
    """
    Wrap statements Noust built for a read of MySQL or MariaDB.

    Args:
        sql: One statement or more, whose values are literals Noust wrote.
        limit: What sets the statement timeout, run first.

    Returns:
        The script for the client's standard input. The terminator sits on its own line: a statement
        ending in a ``-- comment`` would otherwise swallow it.
    """
    return f"{limit}{MY_BEGIN}{sql.rstrip()}\n;\n{MY_END}"


def my_statement(statement: str, *, limit: str = "") -> str:
    """
    Wrap an operator's statement for a read of MySQL or MariaDB.

    Args:
        statement: One statement, as the operator wrote it.
        limit: What sets the statement timeout, run first.

    Returns:
        The script: the statement reaches the server as the bytes of a hexadecimal literal, and
        the client sees no text of it.
    """
    text = statement.encode("utf-8").hex()
    return my_frame(
        # A bare hexadecimal literal is the bytes the client would have sent, read in the
        # connection's character set as the statement's text always was; a utf8mb4 introducer
        # would be converted to that set, and a character it lacks would become '?'.
        f"SET @noust_read = X'{text}';\n"
        "PREPARE noust_read FROM @noust_read;\n"
        "EXECUTE noust_read;\n"
        "DEALLOCATE PREPARE noust_read;",
        limit=limit,
    )


#: The statements of the frame MariaDB's client repeats above an error, between dashed lines.
_MY_FRAME_ECHO = re.compile(r"(?m)^(?:PREPARE noust_read FROM @noust_read|EXECUTE noust_read)$")


def my_echo(output: str, statement: str) -> str:
    """
    Put the operator's statement back where MariaDB's client repeats the failing one.

    MariaDB's client prints the statement it was running above the server's error; with the
    statement prepared, that is the frame's ``PREPARE`` or ``EXECUTE``, which says nothing to whoever
    wrote the statement. The server's message is left as it came.

    Args:
        output: What the client printed.
        statement: The operator's statement.

    Returns:
        The output, the frame's line replaced by the statement.
    """
    return _MY_FRAME_ECHO.sub(lambda _: statement, output)
