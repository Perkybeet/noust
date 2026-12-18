# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Find the psql meta-commands in a plain-format dump before psql runs it.

psql reads a file given with ``-f`` as a script: a backslash outside a string,
a quoted identifier or a comment starts a meta-command wherever it appears, and
``\\!`` is a shell, ``\\o`` writes a file, ``\\set ON_ERROR_STOP 0`` makes the rest
of the restore ignore its errors. psql has no switch that turns them off in
``-f`` mode, so the dump is read here first, the way psql's own lexer
(``psqlscan.l``) reads it, and refused if psql would find a meta-command in it.

A real pg_dump plain dump has three kinds of backslash, and each is handled on
purpose:

- COPY data. ``COPY ... FROM stdin;`` is followed by rows in which backslashes
  are escapes (``\\N``, ``\\\\``, ``\\t``), up to a line that is exactly ``\\.``.
  psql sends those lines to the server without lexing them, and so does this.
- ``\\restrict <key>`` and ``\\unrestrict <key>``, which pg_dump writes around
  the dump since PostgreSQL 17.6, 16.10, 15.14, 14.19 and 13.22. They are the
  one meta-command pair accepted, alone on their line: they only restrict psql
  further.
- ``\\connect``, which pg_dump writes with ``--create``. It is refused: it would
  restore into another database than the one the operator chose, and a
  ``--create`` dump cannot be restored into an existing database anyway.

The scanner errs towards refusing. Where psql's reading depends on something
the file does not settle - ``standard_conforming_strings`` before the dump sets
it (``\\'`` ends a plain string when it is on, not when it is off), or the psql
version, which decides whether a ``;`` inside ``CREATE FUNCTION ... BEGIN
ATOMIC`` ends a statement - a construct whose meaning would differ is refused
instead of guessed. pg_dump sets ``standard_conforming_strings = on`` in its
header, before any string that could be ambiguous.

This is not a sandbox for the SQL itself: that is the login's job. A dump from
outside is loaded by a role that is not a superuser
(:mod:`noust.managers.database.pg_loader`), so ``COPY ... FROM PROGRAM`` is
refused by the server; only a restore the operator asked to run
``--as-superuser`` trusts the dump's statements, which can then run programs as
the ``postgres`` account - the same account psql runs as. In both, the scanner
follows the settings the dump states; SQL that changes psql's reading behind
its back (dynamic SQL flipping a setting) gains nothing the SQL did not
already have. See
:meth:`noust.managers.database.postgres.PostgresManager.restore`.
"""

from __future__ import annotations

import gzip
import os
import re
from collections import Counter
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import BinaryIO

from noust.core.exceptions import DatabaseBackupError
from noust.core.server_text import say

#: The meta-commands pg_dump itself writes that are accepted, alone on a line.
_ALLOWED_META = re.compile(r"\\(?:restrict|unrestrict)[ \t]+[A-Za-z0-9]+[ \t]*\r?\n?")

#: The line that ends COPY data, exactly as psql's handleCopyIn compares it.
_COPY_END = ("\\.\n", "\\.\r\n")

#: Encodings psql lexes byte-wise differently: their second byte can be ``\``.
#: A dump that switches psql to one could hide a quote from this scanner.
_UNSAFE_ENCODING = re.compile(
    r"\b(?:client_encoding|names)\b.*\b(?:sjis|shift_?jis|mskanji|win932|windows932|"
    r"big5|win950|windows950|gbk|win936|windows936|cp936|uhc|win949|windows949|"
    r"gb18030|johab)\b",
    re.IGNORECASE,
)

#: One token in psql's INITIAL state. Order matters where regexes overlap:
#: ``E'`` before an identifier, a comment before an operator character.
_TOKEN = re.compile(
    r"""
      (?P<ws>[ \t\n\r\f\v]+)
    | (?P<line_comment>--)
    | (?P<block_comment>/\*)
    | (?P<estring>[eE]')
    | (?P<ident>[A-Za-z_\x80-\xff][A-Za-z0-9_$\x80-\xff]*)
    | (?P<dollar>\$(?:[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$)
    | (?P<squote>')
    | (?P<dquote>")
    | (?P<backslash>\\)
    | (?P<lparen>\()
    | (?P<rparen>\))
    | (?P<semicolon>;)
    | (?P<other>[0-9.,:=<>+*|&!@#%^~?\[\]{}]+|.)
    """,
    re.VERBOSE,
)

#: What ends a stretch of string content: a quote, or a run of backslashes.
_STRING_STOP = re.compile(r"'|\\+")

#: What ends a stretch of E'...' content: a quote, or a backslash escape.
_ESCAPE_STOP = re.compile(r"[\\']")

#: What changes a block comment's nesting.
_COMMENT_STOP = re.compile(r"/\*|\*/")

#: Values ``SET standard_conforming_strings`` accepts for "on".
_ON_VALUES = frozenset({"on", "true", "yes", "1"})

#: Words that make psql 14+ start counting BEGIN/END to find a statement's
#: end (CREATE [OR REPLACE] FUNCTION|PROCEDURE ... BEGIN ATOMIC ... END).
_ROUTINE_WORDS = frozenset({"create", "function", "procedure", "or", "replace"})

_NORMAL, _PLAIN, _ESCAPE, _IDENT, _DOLLAR, _COMMENT, _COPY = range(7)


def _refuse(line: int, what: str, details: str) -> DatabaseBackupError:
    """
    Build the error for a dump that will not be handed to psql.

    Args:
        line: 1-based line number in the dump.
        what: What was found.
        details: How to fix it.

    Returns:
        The error, ready to raise.
    """
    return DatabaseBackupError(
        f"The dump was not restored: line {line} {what}",
        details=details,
    )


class _Scanner:
    """psql's lexer, reduced to what decides where a meta-command can start."""

    def __init__(self) -> None:
        """Start before the first line, in psql's INITIAL state."""
        self.state = _NORMAL
        self.comment_depth = 0
        self.dollar_tag = ""
        self.paren_depth = 0
        # psql 14+'s BEGIN ATOMIC heuristic, as psqlscan.l keeps it.
        self.routine_words: list[str] = []
        self.identifier_count = 0
        self.begin_depth = 0
        # Words at parenthesis depth 0 since the last ';' at depth 0, which is
        # where psql before 14 ends a statement, and whether that is also where
        # psql 14+ ended it.
        self.segment: list[str] = []
        self.segment_is_statement = True
        self.statement_empty = True
        self.pending_copy = False
        # standard_conforming_strings as the dump has set it: True for on,
        # None until a plain SET says so or after anything else touches it.
        self.standard_strings: bool | None = None
        self.mentions_standard_strings = False
        self.line = 0

    def feed(self, text: str) -> None:
        """
        Read one line of the dump, newline included.

        Args:
            text: The line, decoded byte for byte (latin-1).

        Raises:
            DatabaseBackupError: When psql would find a meta-command in it, or
                read it in a way this scanner cannot be sure of.
        """
        self.line += 1
        if "\x00" in text:
            raise _refuse(
                self.line,
                "contains a NUL byte",
                "psql stops reading a line at a NUL byte, so the rest of it would not be "
                "what it appears to be. pg_dump never writes one; re-take the dump.",
            )
        if self.state == _COPY:
            if text in _COPY_END:
                self.state = _NORMAL
            return
        if self.state == _NORMAL and _UNSAFE_ENCODING.search(text):
            raise _refuse(
                self.line,
                "switches psql to a client encoding whose characters can contain a backslash",
                "Re-take the dump with the database's own encoding, or with "
                "pg_dump --encoding=UTF8.",
            )

        if "standard_conforming_strings" in text.lower():
            self.mentions_standard_strings = True

        position = 0
        while position < len(text):
            position = self._step(text, position)

        if self.pending_copy:
            self.pending_copy = False
            self.state = _COPY

    def _step(self, text: str, position: int) -> int:
        """
        Consume what starts at ``position`` in the current state.

        Args:
            text: The current line.
            position: Where to continue.

        Returns:
            The position after what was consumed.
        """
        if self.state == _PLAIN:
            return self._plain_string(text, position)
        if self.state == _ESCAPE:
            return self._escape_string(text, position)
        if self.state == _IDENT:
            end = text.find('"', position)
            if end == -1:
                return len(text)
            if text.startswith('""', end):
                return end + 2
            self.state = _NORMAL
            return end + 1
        if self.state == _DOLLAR:
            end = text.find(self.dollar_tag, position)
            if end == -1:
                return len(text)
            self.state = _NORMAL
            return end + len(self.dollar_tag)
        if self.state == _COMMENT:
            return self._block_comment(text, position)
        return self._normal(text, position)

    def _plain_string(self, text: str, position: int) -> int:
        """
        Consume inside a ``'...'`` string.

        Whether a backslash escapes the next character depends on
        ``standard_conforming_strings``, which psql reads from the server after
        every statement. Once the dump has set it on, a backslash is an
        ordinary character. Until then the two readings only disagree about a
        quote that follows an odd run of backslashes (``\\'`` ends the string
        in one and not in the other), so that is refused and everything else
        is read the same either way.

        Args:
            text: The current line.
            position: Where to continue.

        Returns:
            The position after what was consumed.

        Raises:
            DatabaseBackupError: At a quote after an odd run of backslashes.
        """
        if self.standard_strings:
            end = text.find("'", position)
            if end == -1:
                return len(text)
            if text.startswith("''", end):
                return end + 2
            self.state = _NORMAL
            return end + 1
        match = _STRING_STOP.search(text, position)
        if match is None:
            return len(text)
        if match.group() != "'":
            if len(match.group()) % 2 and text.startswith("'", match.end()):
                raise _refuse(
                    self.line,
                    "has a backslash before a quote in a string literal",
                    "Whether that quote ends the string depends on the server's "
                    "standard_conforming_strings, so psql could read the rest of the line "
                    "as commands. Take the dump in pg_dump's custom format (--format custom), "
                    "which psql does not read, or write the value as E'...'.",
                )
            return match.end()
        at = match.start()
        if text.startswith("''", at):
            return at + 2
        self.state = _NORMAL
        return at + 1

    def _escape_string(self, text: str, position: int) -> int:
        """
        Consume inside an ``E'...'`` string, where a backslash escapes anything.

        Args:
            text: The current line.
            position: Where to continue.

        Returns:
            The position after what was consumed.
        """
        match = _ESCAPE_STOP.search(text, position)
        if match is None:
            return len(text)
        at = match.start()
        if text[at] == "\\":
            return at + 2
        if text.startswith("''", at):
            return at + 2
        self.state = _NORMAL
        return at + 1

    def _block_comment(self, text: str, position: int) -> int:
        """
        Consume inside a ``/* ... */`` comment, which nests.

        Args:
            text: The current line.
            position: Where to continue.

        Returns:
            The position after what was consumed.
        """
        match = _COMMENT_STOP.search(text, position)
        if match is None:
            return len(text)
        if match.group() == "/*":
            self.comment_depth += 1
        else:
            self.comment_depth -= 1
            if self.comment_depth == 0:
                self.state = _NORMAL
        return match.end()

    def _normal(self, text: str, position: int) -> int:
        """
        Consume one token outside any literal or comment.

        Args:
            text: The current line.
            position: Where to continue.

        Returns:
            The position after the token.

        Raises:
            DatabaseBackupError: At a meta-command, or at a statement psql
                versions would split differently.
        """
        match = _TOKEN.match(text, position)
        if match is None:  # pragma: no cover - the last alternative matches anything
            return len(text)
        kind, token = match.lastgroup, match.group()
        if self.pending_copy and kind not in ("ws", "line_comment"):
            raise _refuse(
                self.line,
                "continues after a COPY ... FROM stdin statement",
                "psql reads the COPY data from the next line and the rest of this one "
                "afterwards. Put the COPY statement on a line of its own.",
            )
        if kind == "ws":
            return match.end()
        if kind == "line_comment":
            return len(text)
        if kind == "backslash":
            return self._meta_command(text, position)
        if kind == "block_comment":
            self.state, self.comment_depth = _COMMENT, 1
            return match.end()

        self.statement_empty = False
        if kind == "semicolon":
            self._semicolon()
        elif kind == "lparen":
            self.paren_depth += 1
        elif kind == "rparen":
            self.paren_depth = max(0, self.paren_depth - 1)
        elif kind == "ident":
            self._identifier(token.lower())
        elif kind in ("squote", "estring", "dquote", "dollar"):
            if self.paren_depth == 0:
                self.segment.append("?")
            if kind == "squote":
                self.state = _PLAIN
            elif kind == "estring":
                self.state = _ESCAPE
            elif kind == "dquote":
                self.state = _IDENT
            else:
                self.state, self.dollar_tag = _DOLLAR, token
        elif self.paren_depth == 0:
            self.segment.append(token)
        return match.end()

    def _identifier(self, word: str) -> None:
        """
        Track a word the way psqlscan.l's ``{identifier}`` rule does.

        Args:
            word: The word, lower-cased.
        """
        if self.paren_depth == 0:
            self.segment.append(word)
        if self.identifier_count == 0:
            self.routine_words = []
        if word in _ROUTINE_WORDS and self.identifier_count < 4:
            self.routine_words.append(word[0])
        elif self.identifier_count < 4:
            self.routine_words.append("")
        self.identifier_count += 1

        head = [*self.routine_words, "", "", "", ""][:4]
        in_routine = head[0] == "c" and (
            head[1] in ("f", "p") or (head[1] == "o" and head[2] == "r" and head[3] in ("f", "p"))
        )
        if not in_routine or self.paren_depth != 0:
            return
        if word == "begin":
            self.begin_depth += 1
        elif word == "case" and self.begin_depth >= 1:
            self.begin_depth += 1
        elif word == "end" and self.begin_depth > 0:
            self.begin_depth -= 1

    def _semicolon(self) -> None:
        """
        Handle a ``;``, which may end a statement and start COPY data.

        Raises:
            DatabaseBackupError: At a COPY ... FROM stdin that one psql
                version would run and another would not.
        """
        if self.paren_depth != 0:
            return
        is_copy = _is_copy_from_stdin(self.segment)
        ends_statement = self.begin_depth == 0
        if is_copy and not (ends_statement and self.segment_is_statement):
            raise _refuse(
                self.line,
                "has a COPY ... FROM stdin inside a routine body",
                "psql 14 and later read BEGIN ATOMIC bodies as one statement and older "
                "psql does not, so whether the lines after it are data or commands "
                "depends on the client. Move the COPY out of the routine.",
            )
        if ends_statement:
            self._track_standard_strings()
        self.segment = []
        if ends_statement:
            self.pending_copy = is_copy
            self.segment_is_statement = True
            self.statement_empty = True
            self.routine_words = []
            self.identifier_count = 0
        else:
            self.segment_is_statement = False

    def _track_standard_strings(self) -> None:
        """
        Follow ``standard_conforming_strings`` through the statement just ended.

        Only a plain ``SET [SESSION] standard_conforming_strings = on`` makes
        it known. Anything else that names it - ``off``, ``SET LOCAL``,
        ``RESET``, ``set_config(...)`` - makes it unknown again, which only
        costs refusing the one ambiguous sequence.
        """
        words = [word for word in self.segment if word != "session"]
        if (
            len(words) == 4
            and words[:2] == ["set", "standard_conforming_strings"]
            and words[2] in ("=", "to")
            and words[3] in _ON_VALUES
        ):
            self.standard_strings = True
        elif self.mentions_standard_strings:
            self.standard_strings = None
        self.mentions_standard_strings = False

    def _meta_command(self, text: str, position: int) -> int:
        """
        Handle a backslash psql would take for a meta-command.

        Args:
            text: The current line.
            position: Where the backslash is.

        Returns:
            The end of the line, for the one pair that is accepted.

        Raises:
            DatabaseBackupError: For every other meta-command.
        """
        if (
            self.statement_empty
            and not text[:position].strip()
            and _ALLOWED_META.fullmatch(text, position)
        ):
            return len(text)
        command = text[position:].split(None, 1)[0] if text[position:].strip() else "\\"
        if command in ("\\c", "\\connect"):
            raise _refuse(
                self.line,
                f"switches to another database ({command})",
                "The dump was taken with pg_dump --create, which connects to the database "
                "it creates. Noust restores into the database you chose: take the dump "
                "without --create (Noust's own backups are), or remove its CREATE DATABASE "
                "and \\connect lines.",
            )
        raise _refuse(
            self.line,
            f"holds the psql meta-command {command[:40]}",
            "psql would run it on this server, not send it to the database: \\! runs a "
            "shell, \\o writes a file. A dump written by pg_dump has none outside COPY "
            "data; restore only dumps pg_dump produced.",
        )


def _is_copy_from_stdin(words: list[str]) -> bool:
    """
    Report whether a statement makes the server read COPY data from psql.

    Args:
        words: The statement's words at parenthesis depth 0, lower-cased,
            with every literal and quoted identifier as ``?``.

    Returns:
        True for ``COPY ... FROM STDIN``. A subquery's ``FROM stdin`` is inside
        parentheses and is not among the words.
    """
    if not words or words[0] != "copy":
        return False
    return any(pair == ("from", "stdin") for pair in pairwise(words))


#: A statement pg_dump writes to say who owns an object or who may use it, all
#: on one line: ``ALTER TABLE t OWNER TO app;``, ``GRANT ...;``, ``REVOKE ...;``,
#: ``ALTER DEFAULT PRIVILEGES ...;``. Matched only at the start of a statement.
_OWNERSHIP_STATEMENT = re.compile(
    r"\s*(?:"
    r"ALTER\s+DEFAULT\s+PRIVILEGES\b.*;"
    r"|ALTER\s+(?!DEFAULT\b)[A-Z ]+?\s.*\bOWNER\s+TO\s+[^;]+;"
    r"|GRANT\s.*;"
    r"|REVOKE\s.*;"
    r")\s*\r?\n?",
    re.IGNORECASE,
)


#: A role name Noust writes into ``SET ROLE``: plain, so nothing in it can end
#: the identifier or the line.
_PLAIN_ROLE = re.compile(r"[A-Za-z0-9_$@.-]{1,63}")


@dataclass(frozen=True)
class RoleFilter:
    """
    The roles a dump's ownership statements may name when the accounts it came with exist.

    Attributes:
        owners: Roles an object may be handed to: the ones whoever loads the dump can become.
        grantees: Roles that exist, which a privilege may be granted to or taken from.
    """

    owners: frozenset[str] = frozenset()
    grantees: frozenset[str] = frozenset()


#: A role name in a statement: a word, or a quoted name with doubled quotes.
_ROLE_TOKEN = re.compile(r'"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*')

#: The pieces of a GRANT or REVOKE that matter to find its roles: quoted names, words, commas.
_WORDS = re.compile(r"\"(?:[^\"]|\"\")*\"|'(?:[^']|'')*'|[^\s,;\"']+|[,;]")

#: Role names that stand for no particular account.
_ANYONE = frozenset({"public"})


def _role_name(token: str) -> str | None:
    """
    Args:
        token: A word of a statement.

    Returns:
        The role it names as the server reads it, or None when it is not a plain role name.
    """
    if _ROLE_TOKEN.fullmatch(token) is None:
        return None
    return token[1:-1].replace('""', '"') if token.startswith('"') else token.lower()


def _roles_after(words: list[str], keyword: str, stop: frozenset[str]) -> list[str] | None:
    """
    Read the list of roles that follows the last ``keyword`` of a statement.

    Args:
        words: The statement's words (:data:`_WORDS`), semicolon last.
        keyword: ``TO`` or ``FROM``.
        stop: Words that end the list (``WITH``, ``GRANTED``, ``CASCADE``).

    Returns:
        The roles, or None when the statement is not shaped like one Noust can judge.
    """
    at = max((i for i, word in enumerate(words) if word.upper() == keyword), default=-1)
    if at < 0:
        return None
    roles: list[str] = []
    expecting = True
    for word in words[at + 1 :]:
        if word == ";" or word.upper() in stop:
            break
        if word == ",":
            if expecting:
                return None
            expecting = True
            continue
        if word.upper() == "GROUP" and expecting:
            # A role written GROUP name: the keyword is not a name, the next word is.
            return None
        name = _role_name(word)
        if name is None or not expecting:
            return None
        roles.append(name)
        expecting = False
    return None if expecting or not roles else roles


def _keeps(statement: str, keep: RoleFilter) -> bool:
    """
    Decide whether an ownership statement names only roles that are there.

    Args:
        statement: One statement as pg_dump writes it, on one line.
        keep: The roles that exist.

    Returns:
        True for ``ALTER ... OWNER TO`` of a role the loader can become, and for ``GRANT`` and
        ``REVOKE`` of roles that exist; False for everything else, including a statement this
        cannot read.
    """
    words = _WORDS.findall(statement)
    if not words:
        return False
    first = words[0].upper()
    if first == "ALTER" and len(words) > 3 and words[1].upper() != "DEFAULT":
        roles = _roles_after(words, "TO", frozenset())
        if roles is None or len(roles) != 1 or "OWNER" not in (w.upper() for w in words):
            return False
        return roles[0] in keep.owners
    if first == "GRANT":
        roles = _roles_after(words, "TO", frozenset({"WITH", "GRANTED"}))
    elif first == "REVOKE":
        roles = _roles_after(words, "FROM", frozenset({"GRANTED", "CASCADE", "RESTRICT"}))
    else:
        return False
    return roles is not None and all(r in _ANYONE or r in keep.grantees for r in roles)


def strip_owners(
    source: Path, destination: Path, *, role: str | None = None, keep: RoleFilter | None = None
) -> int:
    """
    Copy a plain dump without the statements that name owners and privileges.

    What a dump from another server or provider says about who owns what is
    about that server's roles: loaded here, ``ALTER ... OWNER TO`` fails for a
    role that does not exist, and the restore with it. Leaving the statements
    out gives every object to the account loading the dump, which Noust hands
    back to the database's owner afterwards.

    A statement is only taken out where it begins at the head of a statement,
    outside every string, quoted name, comment, dollar-quoted body and COPY
    data, as the scanner that checks the dump for meta-commands reads it
    (:class:`_Scanner`): a function whose body happens to contain a line that
    looks like a ``GRANT`` is not touched.

    Args:
        source: The plain dump, or gzipped plain text. It has passed
            :func:`check_plain_dump`.
        destination: Where the filtered, uncompressed dump goes, 0600.
        role: The role every object is created as (``SET ROLE``), so the
            database's own owner ends up owning what the dump creates. Without
            it they belong to whoever loads the dump.
        keep: Leave out only the statements that name a role outside this
            filter, instead of all of them: what an import that restored the
            dump's accounts needs, where most of the roles exist and a few
            (the source's superuser) do not.

    Returns:
        How many statements were left out.

    Raises:
        DatabaseBackupError: When the dump cannot be read or written, or the
            role's name is not a plain one.
    """
    if role is not None and not _PLAIN_ROLE.fullmatch(role):
        raise DatabaseBackupError(
            f"The owner {role!r} has a name Noust will not write into a script",
            details="Import the dump with --keep-owners, or rename the role.",
        )
    left_out = 0
    try:
        with _open_dump(source) as reader, open(destination, "wb") as writer:
            os.chmod(destination, 0o600)
            if role is not None:
                writer.write(f'SET ROLE "{role}";\n'.encode())
            for raw, _starts, whole in statement_lines(reader):
                text = raw.decode("latin-1")
                if (
                    whole
                    and _OWNERSHIP_STATEMENT.fullmatch(text)
                    and (keep is None or not _keeps(text, keep))
                ):
                    left_out += 1
                    continue
                writer.write(raw)
    except (OSError, EOFError) as exc:
        raise DatabaseBackupError(
            f"Could not prepare the dump {source.name} without its owners",
            details=f"{exc}. Check the space and the permissions of {destination.parent}.",
        ) from exc
    return left_out


def check_plain_dump(path: Path) -> None:
    """
    Refuse a plain-format dump in which psql would find a meta-command.

    The file is read line by line, as bytes split on newlines the way psql's
    ``fgets`` splits them, so a dump of any size costs one line of memory. A
    ``.gz`` file is decompressed on the way, as the restore's staging does.

    Args:
        path: The dump, plain text or gzipped plain text.

    Raises:
        DatabaseBackupError: When the dump is in pg_dump's custom format,
            holds a meta-command outside COPY data, or cannot be read.
    """
    scanner = _Scanner()
    try:
        with gzip.open(path, "rb") if path.suffix == ".gz" else open(path, "rb") as handle:
            if handle.read(5) == b"PGDMP":
                raise DatabaseBackupError(
                    "The dump is in pg_dump's custom format, not plain SQL",
                    details="Restore it with the custom format (--format custom).",
                )
            handle.seek(0)
            for raw in handle:
                scanner.feed(raw.decode("latin-1"))
    except (OSError, EOFError) as exc:
        raise DatabaseBackupError(
            f"Could not read the dump {path}",
            details=f"{exc}. Check that the file is a complete plain or gzipped dump.",
        ) from exc


class StatementTracker:
    """
    Where a script is, line by line, as psql's lexer reads it.

    The scanner that refuses meta-commands also knows when a line starts a
    statement and when it is inside a string, a comment, a dollar-quoted body or
    COPY data. A reader that has to cut a script at the right places (a
    ``pg_dumpall`` file into its databases) asks it, so that a line which only
    looks like a boundary inside a literal is not one.
    """

    def __init__(self) -> None:
        """Start before the first line."""
        self._scanner = _Scanner()

    @property
    def at_statement_head(self) -> bool:
        """Whether the next line would begin a statement, outside every literal and routine."""
        scanner = self._scanner
        return (
            scanner.state == _NORMAL
            and scanner.paren_depth == 0
            and scanner.statement_empty
            and scanner.begin_depth == 0
        )

    def feed(self, text: str) -> None:
        """
        Read one line of the script, newline included.

        Args:
            text: The line, decoded byte for byte (latin-1).

        Raises:
            DatabaseBackupError: When psql would find a meta-command in it, or
                read it in a way the scanner cannot be sure of.
        """
        self._scanner.feed(text)


def _open_dump(path: Path) -> BinaryIO:
    """
    Args:
        path: A plain dump, or gzipped plain text.

    Returns:
        The dump, opened for reading in binary and decompressed on the way.
    """
    return gzip.open(path, "rb") if path.suffix == ".gz" else open(path, "rb")  # type: ignore[return-value]


def statement_lines(reader: BinaryIO) -> Iterator[tuple[bytes, bool, bool]]:
    """
    Read a plain dump line by line as psql's lexer does.

    Args:
        reader: The dump, opened in binary.

    Yields:
        Each line as read; whether it begins at the head of a statement, outside every string,
        quoted name, comment, routine body and COPY data; and whether it also ends there, so that
        it holds whole statements and nothing else (``ALTER TABLE t OWNER TO app;`` does, a line
        of a function's body that looks like it does not).

    Raises:
        DatabaseBackupError: Where psql would find a meta-command (:func:`check_plain_dump`).
    """
    tracker = StatementTracker()
    for raw in reader:
        starts = tracker.at_statement_head
        tracker.feed(raw.decode("latin-1"))
        yield raw, starts, starts and tracker.at_statement_head


#: How pg_dump creates an extension, the one shape of it a copy of Noust's may hold.
_NAME = r'[a-z_][a-z0-9_$]*|"(?:[^"]|"")+"'
_CREATE_EXTENSION = re.compile(
    rf"CREATE EXTENSION IF NOT EXISTS (?P<name>{_NAME}) WITH SCHEMA (?P<schema>{_NAME});\r?\n?"
)

#: The settings at the head of a dump that every part of it is loaded with (the client encoding
#: above all), and the only ones Noust repeats in the part it runs itself.
_PREAMBLE = re.compile(
    r"(?:SET (?:statement_timeout|lock_timeout|idle_in_transaction_session_timeout|"
    r"transaction_timeout|client_encoding|standard_conforming_strings|check_function_bodies|"
    r"xmloption|client_min_messages|row_security) = '?[A-Za-z0-9_-]*'?;"
    r"|SELECT pg_catalog\.set_config\('search_path', '', false\);)\r?\n?"
)

#: What pg_dump writes before the extensions: their schemas and collations, nothing an
#: extension's script could pick up in place of its own objects.
_BEFORE_EXTENSIONS = re.compile(r"(?:CREATE|ALTER|COMMENT ON) (?:SCHEMA|COLLATION) .*", re.DOTALL)

#: Who may use what: run by Noust as the superuser after the load, once read (:func:`_privilege`).
_PRIVILEGE = re.compile(r"(?:GRANT|REVOKE|ALTER DEFAULT PRIVILEGES) .*", re.DOTALL)
_SESSION_AUTHORIZATION = re.compile(
    rf"(?:SET SESSION AUTHORIZATION (?:{_NAME})|RESET SESSION AUTHORIZATION);\r?\n?"
)

#: The comment pg_restore writes above each entry.
_ENTRY = re.compile(r"-- Name: (?P<name>.*); Type: (?P<type>.*); Schema: .*; Owner: .*\r?\n?")

#: Entries only a superuser can create: a copy holding one is not loaded by the database's owner.
SUPERUSER_ONLY_ENTRIES = frozenset(
    {
        "EVENT TRIGGER",
        "FOREIGN DATA WRAPPER",
        "OPERATOR CLASS",
        "OPERATOR FAMILY",
        "PROCEDURAL LANGUAGE",
        "SUBSCRIPTION",
        "TEXT SEARCH PARSER",
        "TEXT SEARCH TEMPLATE",
    }
)


@dataclass(frozen=True)
class OwnCopyText:
    """
    A copy Noust took, in the parts it is loaded in (see :mod:`~.pg_own_copy`).

    Attributes:
        head: The settings and what goes before the extensions (their schemas), for the loader.
        rest: The settings and everything else, for the loader; None when there are no extensions.
        privileges: Who may use what, which Noust runs as the superuser once the rest is loaded.
        extensions: Each extension and the schema it goes in, in the copy's order.
        lost_owners: The owners other than the database's own, whose objects the owner gets.
        superuser_only: The entries only a superuser can create, as ``TYPE name``.
        left_out: The privileges on what is not the database's own, which are not put back.
    """

    head: Path
    rest: Path | None
    privileges: Path
    extensions: tuple[tuple[str, str], ...]
    lost_owners: tuple[str, ...]
    superuser_only: tuple[str, ...]
    left_out: tuple[str, ...] = ()


def _unquote(name: str) -> str:
    return name[1:-1].replace('""', '"') if name.startswith('"') else name


#: The kinds of object pg_dump names with their schema in a privilege.
_QUALIFIED_KINDS = frozenset(
    {"TABLE", "SEQUENCE", "FUNCTION", "PROCEDURE", "ROUTINE", "TYPE", "DOMAIN"}
)

#: A name that starts with its schema's.
_QUALIFIED = re.compile(r'(?:"(?:[^"]|"")*"|[^."(\s,]+)\.')

#: The first name of a qualified one, quoted or not.
_FIRST_NAME = re.compile(r'"(?:[^"]|"")*"|[^."(]+')

#: What a database's own objects are, after the ``ON`` of a privilege pg_dump writes for them;
#: a database, a tablespace, a parameter, a language or a foreign data wrapper or server is not.
_OWN_KINDS = frozenset(
    {"TABLE", "SEQUENCE", "FUNCTION", "PROCEDURE", "ROUTINE", "SCHEMA", "TYPE", "DOMAIN", "LARGE"}
    | {"TABLES", "SEQUENCES", "FUNCTIONS", "ROUTINES", "TYPES", "SCHEMAS"}
)


def _system_schema(name: str) -> bool:
    """
    Args:
        name: A schema's name as the statement writes it, or a qualified object's.

    Returns:
        True for the server's own schemas, whose objects no copy of a database gives rights on.
    """
    first = _FIRST_NAME.match(name)
    schema = "" if first is None else _unquote(first[0])
    if first is not None and not first[0].startswith('"'):
        schema = schema.lower()
    return schema.startswith("pg_") or schema == "information_schema"


def _privilege(text: str, line: int) -> bool:
    """
    Accept a statement of who may use what for the superuser to run, or refuse the copy.

    It is one statement and grants or takes privileges on an object, never a role: a GRANT with no
    ``ON`` makes one role a member of another.

    Args:
        text: The line, a whole statement by itself.
        line: Its number in the copy.

    Returns:
        Whether it is about the database's own objects; one about the server's (a database, a
        parameter, a language, the system catalogs) is not run for a copy.

    Raises:
        DatabaseBackupError: When the statement is not one Noust can read as that.
    """
    tokens = _WORDS.findall(text)
    words = [word.upper() for word in tokens]
    unread = DatabaseBackupError.from_text(
        say("backups.copy_privilege_unread", line=line), output=text.strip()[:400]
    )
    if not (words.count(";") == 1 and words[-1] == ";" and "ON" in words):
        raise unread
    at = words.index("ON")
    kind = words[at + 1] if at + 2 < len(words) else ""
    # Default privileges name their schema after IN SCHEMA, or none: every schema of the database.
    scope = words.index("IN") if "IN" in words[:at] else -1
    named = tokens[scope + 2] if 0 <= scope and words[scope + 1] == "SCHEMA" else tokens[at + 2]
    if 0 <= scope and words[scope + 3 : scope + 4] not in (["GRANT"], ["REVOKE"]):
        raise unread
    if kind == "LARGE" or (scope < 0 and words[0] == "ALTER"):
        named = "public"
    end = next((i for i in range(at + 2, len(words)) if words[i] in ("TO", "FROM")), len(words))
    # pg_dump names one object, schema-qualified: with none, a name is looked up in pg_catalog.
    target = "".join(tokens[at + 2 : end])
    if not _one_object(tokens[at + 2 : end]) or (
        kind in _QUALIFIED_KINDS and not _QUALIFIED.match(target)
    ):
        raise unread
    return kind in _OWN_KINDS and not _system_schema(named)


def _one_object(tokens: list[str]) -> bool:
    """
    Args:
        tokens: The words between a privilege's object kind and its roles.

    Returns:
        Whether they name one object: no comma outside an argument list.
    """
    depth = 0
    for word in tokens:
        if word == "," and depth == 0:
            return False
        if not word.startswith('"'):
            depth += word.count("(") - word.count(")")
    return True


def _goes_elsewhere(
    text: str,
    statement: str,
    line: int,
    owner: str | None,
    lost: tuple[set[str], list[str]],
    grants: BinaryIO,
) -> bool:
    """
    Take out of the owner's part a statement that is not the owner's to run.

    Args:
        text: The line, a whole statement by itself.
        statement: The line without its surrounding blanks.
        line: Its number in the copy.
        owner: The role the owner's part is loaded as, or None (see :func:`split_own_copy`).
        lost: Where an owner left out is noted, and a privilege left out.
        grants: The part of the privileges, where one goes.

    Returns:
        True when the statement was taken out (left out, or put among the privileges).

    Raises:
        DatabaseBackupError: When a privilege is not one Noust can read.
    """
    if statement.upper().startswith("COMMENT ON EXTENSION "):
        return True
    if _SESSION_AUTHORIZATION.fullmatch(text) or _PRIVILEGE.fullmatch(text):
        if _SESSION_AUTHORIZATION.fullmatch(text) or _privilege(text, line):
            grants.write(text.encode("latin-1"))
        else:
            lost[1].append(statement[:200])
        return True
    if _OWNERSHIP_STATEMENT.fullmatch(text):
        named = _roles_after(_WORDS.findall(text), "TO", frozenset())
        role = named[0] if named is not None and len(named) == 1 else None
        if owner is None or role not in (owner, "pg_database_owner"):
            lost[0].add(role or statement[:80])
            return True
    return False


def copy_owners(source: Path) -> Counter[str]:
    """
    Count whom a copy gives its objects to, reading it the way psql does.

    Args:
        source: The copy, plain or gzipped.

    Returns:
        Each role an ``ALTER ... OWNER TO`` names, with how many objects it is given.

    Raises:
        DatabaseBackupError: When the copy cannot be read.
    """
    owners: Counter[str] = Counter()
    try:
        with _open_dump(source) as reader:
            for raw, _starts, whole in statement_lines(reader):
                text = raw.decode("latin-1")
                if (
                    whole
                    and not _PRIVILEGE.fullmatch(text)
                    and _OWNERSHIP_STATEMENT.fullmatch(text)
                ):
                    named = _roles_after(_WORDS.findall(text), "TO", frozenset())
                    if named is not None and len(named) == 1:
                        owners[named[0]] += 1
    except OSError as exc:
        raise DatabaseBackupError.from_text(
            say("backups.copy_prepare_failed", name=source.name, place=str(source.parent)),
            output=str(exc),
        ) from exc
    return owners


def split_own_copy(source: Path, directory: Path, *, owner: str | None) -> OwnCopyText:
    """
    Cut a copy Noust took into what its database's owner loads and what Noust runs for it.

    The copy is plain text (pg_dump's own, or pg_restore's rendering of an archive) and is read
    the way psql reads it, so a line inside a string or a function's body is never taken for a
    statement. Out of the owner's part go: the extensions, which Noust creates itself from the
    server's own files, and their comments; ``ALTER ... OWNER TO`` naming anybody but ``owner``,
    whose objects the owner keeps; and the privileges, which name objects the owner may not own
    (the ``public`` schema before PostgreSQL 15, an extension's tables).

    Args:
        source: The copy, plain or gzipped.
        directory: A private directory the parts are written into, 0600.
        owner: The role the owner's part is loaded as; None when that role is a superuser and
            a login of its own loads the copy instead, which every object is given to.

    Returns:
        The parts.

    Raises:
        DatabaseBackupError: When psql would find a meta-command in the copy, an extension or a
            privilege is not written as pg_dump writes it, or something but schemas comes before
            the extensions; or the copy cannot be read or written.
    """
    extensions: dict[str, str] = {}
    lost: tuple[set[str], list[str]] = (set(), [])
    superuser_only: list[str] = []
    preamble: list[bytes] = []
    reading_preamble = True
    in_head = True
    # The first statement before the extensions that is not a schema's: it may not stay there.
    misplaced: str | None = None
    head, rest, privileges = (directory / name for name in ("head.sql", "rest.sql", "grants.sql"))
    try:
        with ExitStack() as files:
            reader = files.enter_context(_open_dump(source))
            out = files.enter_context(open(head, "wb"))
            grants = files.enter_context(open(privileges, "wb"))
            for path in (head, privileges):
                os.chmod(path, 0o600)
            for line, (raw, starts, whole) in enumerate(statement_lines(reader), start=1):
                text = raw.decode("latin-1")
                statement = text.strip()
                if whole and _ALLOWED_META.fullmatch(text):
                    # A part is a script of its own: the key pg_dump restricts psql with at the
                    # head is lifted only at the end of the copy, in another part.
                    continue
                if not statement or statement.startswith("--"):
                    entry = _ENTRY.fullmatch(text) if whole else None
                    if entry is not None and entry["type"] in SUPERUSER_ONLY_ENTRIES:
                        superuser_only.append(f"{entry['type']} {entry['name']}")
                    out.write(raw)
                    continue
                if whole and reading_preamble and _PREAMBLE.fullmatch(text):
                    preamble.append(raw)
                    grants.write(raw)
                    out.write(raw)
                    continue
                reading_preamble = False
                if whole and _goes_elsewhere(text, statement, line, owner, lost, grants):
                    continue
                if whole and statement.upper().startswith("CREATE EXTENSION"):
                    found = _CREATE_EXTENSION.fullmatch(text)
                    if found is None or misplaced is not None:
                        raise DatabaseBackupError.from_text(
                            say("backups.copy_extension_order", line=line),
                            output=(misplaced or statement)[:400],
                        )
                    extensions.setdefault(_unquote(found["name"]), _unquote(found["schema"]))
                    if in_head:
                        in_head = False
                        out = files.enter_context(open(rest, "wb"))
                        os.chmod(rest, 0o600)
                        out.writelines(preamble)
                    continue
                if starts and in_head and misplaced is None:
                    if not _BEFORE_EXTENSIONS.fullmatch(statement):
                        misplaced = statement
                out.write(raw)
    except OSError as exc:
        raise DatabaseBackupError.from_text(
            say("backups.copy_prepare_failed", name=source.name, place=str(directory)),
            output=str(exc),
        ) from exc
    return OwnCopyText(
        head=head,
        rest=None if in_head else rest,
        privileges=privileges,
        extensions=tuple(extensions.items()),
        lost_owners=tuple(sorted(lost[0])),
        superuser_only=tuple(superuser_only),
        left_out=tuple(lost[1]),
    )
