# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The units Noust wrote whose command tells systemd to run it as root.

systemd reads ``+``, ``!`` and ``|`` in front of the program of an ``Exec*=`` line as an instruction
to leave the unit's ``User=`` and sandbox aside. Noust writes no command with one
(:func:`noust.validators.environment.unit_command`), so a unit of its own that has one was not
written from a command this version accepts. It is named until it is written again or removed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from noust.core.config import SYSTEMD_DIR
from noust.core.paths import carries_unit_marker

#: The directive and its value.
_EXEC = re.compile(r"(Exec[A-Za-z]+)\s*=\s*(.*)")

#: One word as systemd splits a value, its quotes and escapes still on. A word that is only a
#: semicolon ends one command and starts another.
_WORD = re.compile(r"""(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\\.|[^\s"'\\])+""")

#: The characters systemd takes off the front, and the ones that leave ``User=`` aside.
_PREFIXES = re.compile(r"(?:[-@:+!|]|\\x2b|\\x21|\\x7c|\\053|\\041|\\174)+", re.IGNORECASE)
_HARMLESS = frozenset("-@:")

#: The one line Noust writes with it: the note a cron unit leaves when it ends, its own command.
_OWN = re.compile(r"ExecStopPost=-\+/\S*/noust cron settle \S+")


@dataclass(frozen=True)
class RootCommand:
    """
    One line of a unit that systemd runs as root whatever account the unit names.

    Attributes:
        unit: The unit's file name.
        directive: ``ExecStart``, ``ExecStartPre``...
        command: The command, as written.
    """

    unit: str
    directive: str
    command: str


def root_commands(directory: Path | None = None) -> list[RootCommand]:
    """
    Find them in the units of this server.

    Args:
        directory: Where the units are; the system's by default.

    Returns:
        One per line, by unit. A unit that cannot be read is not judged, nor is one without
        Noust's marker: it is the operator's.
    """
    found: list[RootCommand] = []
    for path in sorted((directory or SYSTEMD_DIR).glob("*.service")):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if not carries_unit_marker(text):
            continue
        for raw in text.splitlines():
            line = raw.strip()
            match = _EXEC.fullmatch(line)
            if match is None or _OWN.fullmatch(line):
                continue
            if any(_leaves_the_account(program) for program in _programs(match.group(2))):
                found.append(RootCommand(path.name, match.group(1), match.group(2)))
    return found


def _programs(value: str) -> list[str]:
    """
    Name the first word of each command of a directive's value.

    Args:
        value: The value, as written.

    Returns:
        The words, with their quotes and escapes.
    """
    words = _WORD.findall(value)
    return [
        word
        for before, word in zip([";", *words], words, strict=False)
        if before == ";" and word != ";"
    ]


def _leaves_the_account(program: str) -> bool:
    """
    Tell whether systemd runs a program as root because of what is in front of it.

    Args:
        program: The word, with the quote systemd removes before it looks.

    Returns:
        True when it does.
    """
    prefix = _PREFIXES.match(program.lstrip("\"'"))
    return prefix is not None and bool(set(prefix.group()) - _HARMLESS)


__all__ = ["RootCommand", "root_commands"]
