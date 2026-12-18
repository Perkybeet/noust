# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Where the mysql client and the server would read a dump's statement differently.

mysqldump writes each routine, trigger and event with the ``sql_mode`` it was created under, and
its body as it was written. The client cuts the dump into statements with a lexer of its own and
sends them one by one. That lexer learns ``NO_BACKSLASH_ESCAPES`` from the server after every
statement, but a MySQL server never tells it ``ANSI_QUOTES``: to the client a double quote always
opens a string, in which a backslash escapes the next character, and to the server under
``ANSI_QUOTES`` it opens a name, in which a backslash is a character. A name that ends in a
backslash therefore ends one quote earlier for the server, and what the client then sends as
statements of their own was text the application wrote inside its object: a ``GRANT`` among them
runs with the account that loads the dump.

A dump is read here the way the client reads it before anything is dropped, and the first line
where that happens is named. Nothing else of the dump is judged. MariaDB's client learns
``ANSI_QUOTES`` from a MariaDB server and cuts the dump as the server does, so a load into MariaDB
is not read here (measured on 10.6, 10.11, 11.4 and 11.8).
"""

from __future__ import annotations

import gzip
import re
from collections.abc import Iterator
from pathlib import Path

__all__ = ["quotes_read_differently"]

#: A line that sets a mode which makes a double quote open a name (the combinations include it).
_QUOTING_MODE = re.compile(
    rb"sql_mode.*\b(?:ANSI|ANSI_QUOTES|DB2|MAXDB|MSSQL|ORACLE|POSTGRESQL)\b", re.IGNORECASE
)

_ANSI_WORDS = frozenset({"ANSI", "ANSI_QUOTES", "DB2", "MAXDB", "MSSQL", "ORACLE", "POSTGRESQL"})

#: ``target = value`` in a ``SET`` mysqldump writes: the mode, or a variable it is kept in.
_ASSIGNMENT = re.compile(
    r"(@@(?:session\.)?sql_mode|@[\w$.]+|\bsql_mode)\s*:?=\s*"
    r"('(?:[^'\\]|\\.)*'|@@(?:session\.)?sql_mode|@[\w$.]+)",
    re.IGNORECASE,
)

#: A statement that sets something: mysqldump's, bare or in a ``/*!NNNNN ... */`` comment.
_SET = re.compile(r"\s*(?:/\*!\d*\s*)?SET\b", re.IGNORECASE)

#: How much of a statement is kept to read it as a ``SET``.
_HEAD = 1024

_NORMAL, _COMMENT = "", "/*"


def _lines(dump: Path) -> Iterator[bytes]:
    """
    Args:
        dump: A plain or gzipped dump.

    Yields:
        Its lines.
    """
    with open(dump, "rb") as probe:
        gzipped = probe.read(2) == b"\x1f\x8b"
    opener = gzip.open if gzipped else open
    with opener(dump, "rb") as handle:
        yield from handle


class _Modes:
    """The ``sql_mode`` the statements of a dump run under, as its ``SET`` statements change it."""

    def __init__(self) -> None:
        self.mode = ""
        self.kept: dict[str, str] = {}

    def apply(self, statement: str) -> None:
        """
        Follow a statement that may set the mode or keep it in a variable.

        Args:
            statement: The start of a statement, as the client sends it.
        """
        if not _SET.match(statement):
            return
        for target, value in _ASSIGNMENT.findall(statement):
            if value.startswith("'"):
                found = value[1:-1]
            elif value.lower().startswith("@@"):
                found = self.mode
            else:
                found = self.kept.get(value.lower(), "")
            if target.lower().lstrip("@").removeprefix("session.") == "sql_mode":
                self.mode = found
            else:
                self.kept[target.lower()] = found

    @property
    def escapes_off(self) -> bool:
        """Whether a backslash in a string is a character, which the client learns from the server."""
        return "NO_BACKSLASH_ESCAPES" in {word.strip().upper() for word in self.mode.split(",")}

    @property
    def quotes_names(self) -> bool:
        """Whether a double quote opens a name for the server, and a backslash is no escape."""
        words = {word.strip().upper() for word in self.mode.split(",")}
        return bool(words & _ANSI_WORDS) and "NO_BACKSLASH_ESCAPES" not in words


def quotes_read_differently(dump: Path) -> int | None:
    """
    Find the first line where the client would end a double-quoted name later than the server.

    Args:
        dump: A plain or gzipped dump.

    Returns:
        The 1-based line, or None when the client and the server cut the dump alike.

    Raises:
        OSError: When the dump cannot be read.
        EOFError: When a gzipped dump is cut short.
    """
    if not any(_QUOTING_MODE.search(line) for line in _lines(dump)):
        return None
    modes = _Modes()
    delimiter = ";"
    state = _NORMAL
    head = ""
    for number, raw in enumerate(_lines(dump), start=1):
        line = raw.decode("latin-1")
        if state == _NORMAL and not head.strip():
            command = line.split()
            if len(command) >= 2 and command[0].upper() == "DELIMITER":
                delimiter, head = command[1], ""
                continue
        index = 0
        while index < len(line):
            found = _next(state, delimiter).search(line, index)
            if found is None:
                head += line[index:][: max(0, _HEAD - len(head))]
                break
            head += line[index : found.end()][: max(0, _HEAD - len(head))]
            mark, index = found.group(), found.end()
            if state == _NORMAL:
                if mark == delimiter:
                    modes.apply(head[: -len(mark)] if head.endswith(mark) else head)
                    head = ""
                elif mark in ("#", "--"):
                    break
                else:
                    state = _COMMENT if mark == "/*" else mark
            elif state == _COMMENT or mark == state:
                state = _NORMAL
            elif not modes.escapes_off:
                # A backslash in a string: the client takes the next character with it.
                if state == '"' and modes.quotes_names and line[index : index + 1] == '"':
                    return number
                head += line[index : index + 1][: max(0, _HEAD - len(head))]
                index += 1
    return None


def _next(state: str, delimiter: str) -> re.Pattern[str]:
    """
    Args:
        state: Where the client is: in a statement, a comment, or a quote of this character.
        delimiter: The client's delimiter.

    Returns:
        What can change that, first found.
    """
    if state == _NORMAL:
        return _pattern(r"['\"`#]|/\*(?![!+])|--(?=[ \t\r\n]|$)|" + re.escape(delimiter))
    if state == _COMMENT:
        return _pattern(r"\*/")
    if state == "`":
        return _pattern("`")
    return _pattern(re.escape(state) + r"|\\")


_PATTERNS: dict[str, re.Pattern[str]] = {}


def _pattern(text: str) -> re.Pattern[str]:
    """
    Args:
        text: A pattern.

    Returns:
        It compiled, once.
    """
    if text not in _PATTERNS:
        _PATTERNS[text] = re.compile(text)
    return _PATTERNS[text]
