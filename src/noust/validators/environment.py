# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Validation of values that end up inside a systemd unit file.

A systemd unit is a line-oriented INI file: a newline ends a directive and the
next line starts a new one. Everything Noust interpolates into a unit
(environment variables, the description, the command, the working directory)
arrives from user input, in the worst case straight from ``POST /api/apps``.
Before this module, a single ``\\n`` in an environment value appended arbitrary
directives to the unit, and because systemd keeps the *last* assignment of a
directive, a payload such as::

    x"\\nUser=root\\nExecStartPre=/bin/sh -c "id > /tmp/pwned"\\nEnvironment="Y=y

turned a ``www-data`` service into a root service running attacker shell on
every start.

Design decision
---------------
Two defences, both applied, because each covers what the other cannot:

1. **Reject at the boundary** (this module). Variable names must be POSIX
   environment identifiers (``[A-Za-z_][A-Za-z0-9_]*``); anything else is not
   an environment variable at all, it is a way to smuggle ``=`` or a newline
   into the directive. Values must contain no C0 control character and no
   ``DEL``. Rejecting newlines is the non-negotiable part; tab and the rest of
   the C0 range go with them because a unit file cannot represent them
   faithfully without C-escaping and no legitimate deployment needs them.
   Non-ASCII text is allowed: unit files are UTF-8 and ``café`` is a
   perfectly good value.

2. **Escape at render time** (:func:`escape_systemd_value`, applied by the
   Jinja macros in ``templates/systemd/_escape.j2``). Values are rendered
   inside double quotes, so ``"`` and ``\\`` are escaped, and ``%`` is doubled
   because systemd expands ``%`` specifiers in directive values before parsing
   them. Escaping is what keeps a caller that bypasses this module, or a future
   template, from reopening the hole.

The same rules for ``EnvironmentFile=``
--------------------------------------
An application's secrets are no longer written into its unit: the unit is
0644 and ``systemctl show`` prints ``Environment=`` to any local user, so they
live in the application's 0600 env file, which the unit loads with
``EnvironmentFile=`` (see :mod:`noust.managers.service_manager`). systemd reads
that file line by line, so a newline in a value injects there as surely as in
the unit: the deployers validate every variable with this module before they
write it to the file.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from noust.core.exceptions import ValidationError
from noust.core.server_text import say

#: POSIX environment variable name: a C identifier.
#: ``\A``/``\Z`` rather than ``^``/``$``: ``$`` also matches before a trailing
#: newline, which is exactly the character that must never get through.
ENV_NAME_PATTERN = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*\Z")

#: C0 control characters, DEL, the C1 controls and the Unicode line and paragraph
#: separators. Any of these ends or corrupts a directive in some parser: systemd
#: ends a line at a line feed, but Python's ``str.splitlines`` (which reads a
#: ``.env`` back) also ends one at U+0085, U+2028 and U+2029, and a value that is
#: one line to the unit must be one line to everything that reads the file.
_FORBIDDEN_VALUE_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")

#: What a value of several lines may not hold: the same, except the line feed that separates them.
_FORBIDDEN_MULTILINE_CHARS = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028\u2029]")

#: The longest comment kept above a variable in a ``.env``, and how many lines it may have.
MAX_COMMENT_CHARS = 500
MAX_COMMENT_LINES = 8

#: What systemd reads in front of the program of a command as an instruction to itself: to run it
#: without the unit's account (``+``, ``!``), to ignore how it ended (``-``), to name it otherwise
#: (``@``), to expand no variable (``:``), to hand it to the account's shell (``|``). It reads them
#: after taking the quotes and the escapes away, so a backslash there can stand for any of them.
UNIT_COMMAND_PREFIXES = frozenset("+!-@:|\\")

#: Runs a program found when it starts: by its name on the unit's ``PATH``, or by its path from the
#: unit's ``WorkingDirectory``.
_ENV_PROGRAM = "/usr/bin/env"

#: Scalars the HTTP layer may hand over as JSON values and that map cleanly to
#: an environment variable.
_COERCIBLE_TYPES = (str, int, float, bool)

_CONTROL_CHAR_NAMES = {
    "\n": "newline",
    "\r": "carriage return",
    "\t": "tab",
    "\x00": "NUL",
}


class EnvironmentValidationError(ValidationError):
    """Raised when a value cannot be safely written into a systemd unit."""


def _describe(char: str) -> str:
    """
    Render a control character in a form a user can act on.

    Args:
        char: The offending character.

    Returns:
        A human readable name, falling back to the code point.
    """
    return _CONTROL_CHAR_NAMES.get(char, f"control character U+{ord(char):04X}")


def is_valid_env_name(name: str) -> bool:
    """
    Report whether a string is a usable environment variable name.

    Args:
        name: Candidate variable name.

    Returns:
        True when the name is a POSIX environment identifier.
    """
    return bool(ENV_NAME_PATTERN.fullmatch(name))


def validate_env_name(name: str) -> str:
    """
    Validate an environment variable name.

    Args:
        name: Candidate variable name.

    Returns:
        The name unchanged.

    Raises:
        EnvironmentValidationError: When the name is not a POSIX environment
            identifier.
    """
    if not isinstance(name, str) or not is_valid_env_name(name):
        raise EnvironmentValidationError(
            f"Invalid environment variable name: {name!r}",
            details=(
                "Names must start with a letter or underscore and contain only "
                "letters, digits and underscores (for example API_URL or _CACHE). "
                "Rename the variable and deploy again."
            ),
        )
    return name


def validate_env_value(value: object, *, name: str = "", multiline: bool = False) -> str:
    """
    Validate a single environment variable value.

    Args:
        value: Candidate value. Strings, numbers and booleans are accepted;
            anything else has no unambiguous environment representation.
        name: Variable name, used only to make the error message actionable.
        multiline: Accept a value of several lines (a private key, a certificate, a JSON
            document). Only for a value that goes into a ``.env``, where it is written between
            single quotes so that systemd, Compose and dotenv read it the same; never for what a
            unit sets inline. It may not hold a single quote, which no quoting could carry
            through all of them, nor any other control character.

    Returns:
        The value as a string, unescaped.

    Raises:
        EnvironmentValidationError: When the value is not a scalar or contains a
            control character (a line feed is one unless ``multiline``).
    """
    label = f"'{name}'" if name else "value"

    if not isinstance(value, _COERCIBLE_TYPES):
        raise EnvironmentValidationError(
            f"Environment variable {label} must be a string, number or boolean, "
            f"got {type(value).__name__}",
            details="Serialise structured values yourself, for example as JSON.",
        )

    text = str(value)
    forbidden = _FORBIDDEN_MULTILINE_CHARS if multiline else _FORBIDDEN_VALUE_CHARS
    match = forbidden.search(text)
    if match:
        raise EnvironmentValidationError(
            f"Environment variable {label} contains a {_describe(match.group())}",
            details=(
                "A systemd unit is line oriented, so control characters would end the "
                "directive and let the rest of the value inject new ones. Remove them, "
                "or store multi-line data in a file and pass its path instead."
                if not multiline
                else "Only a line feed may separate the lines of a value. Remove the "
                "carriage returns (a file with Windows line endings has them), or keep the "
                "data in a file and pass its path."
            ),
        )
    if multiline and "\n" in text and "'" in text:
        raise EnvironmentValidationError(
            f"Environment variable {label} has several lines and a single quote",
            details=(
                "A value of several lines is written between single quotes, which cannot "
                "hold one. Take the quote out, or keep the data in a file and pass its path."
            ),
        )
    return text


def validate_env_comment(comment: object, *, name: str = "") -> str:
    """
    Validate the comment kept above a variable in a ``.env``.

    Args:
        comment: The text. Lines are separated by a line feed.
        name: The variable, to make the message actionable.

    Returns:
        The comment, each line trimmed and the whole stripped; empty for none.

    Raises:
        EnvironmentValidationError: Not text, a control character other than the line feed, more
            than :data:`MAX_COMMENT_LINES` lines or :data:`MAX_COMMENT_CHARS` characters.
    """
    label = f"'{name}'" if name else "comment"
    if not isinstance(comment, str):
        raise EnvironmentValidationError(
            f"The comment of {label} must be text", details="Send it as a string."
        )
    lines = [line.strip() for line in comment.strip().split("\n")]
    text = "\n".join(lines).strip()
    match = _FORBIDDEN_MULTILINE_CHARS.search(text)
    if match:
        raise EnvironmentValidationError(
            f"The comment of {label} contains a {_describe(match.group())}",
            details="A comment is plain text; only a line feed may separate its lines.",
        )
    if len(text) > MAX_COMMENT_CHARS or len(lines) > MAX_COMMENT_LINES:
        raise EnvironmentValidationError(
            f"The comment of {label} is longer than {MAX_COMMENT_CHARS} characters "
            f"or {MAX_COMMENT_LINES} lines",
            details="A comment says what the variable is for; keep the rest in the repository.",
        )
    return text


def validate_environment(env: Mapping[str, object], *, multiline: bool = False) -> dict[str, str]:
    """
    Validate a whole environment mapping destined for a systemd unit.

    Args:
        env: Variable names mapped to values.
        multiline: Accept values of several lines (see :func:`validate_env_value`).

    Returns:
        A new mapping with validated names and stringified values. Values are
        returned unescaped, so they can be persisted and displayed as the user
        typed them; escaping happens when the unit is rendered.

    Raises:
        EnvironmentValidationError: When any name or value is unsafe.
    """
    return {
        validate_env_name(key): validate_env_value(value, name=str(key), multiline=multiline)
        for key, value in env.items()
    }


def validate_unit_value(value: str, *, field: str) -> str:
    """
    Validate a scalar directive value such as Description or ExecStart.

    Args:
        value: Candidate directive value.
        field: Directive name, used in the error message.

    Returns:
        The value unchanged.

    Raises:
        EnvironmentValidationError: When the value contains a control character, or ends in the
            backslash that makes systemd read the next line of the unit as part of this one. A
            command may hold one, as the last word of it or of an argument: :func:`unit_command`
            judges the whole line.
    """
    text = str(value)
    if text.endswith("\\") and not field.startswith("Exec"):
        raise EnvironmentValidationError.from_text(
            say("unit_command.unfinished", directive=field, command=text)
        )
    match = _FORBIDDEN_VALUE_CHARS.search(text)
    if match:
        raise EnvironmentValidationError(
            f"Value for systemd directive {field}= contains a {_describe(match.group())}",
            details=(
                "Directives occupy a single line; a control character here would append "
                "arbitrary directives to the unit. Check the domain, path or command "
                f"used for {field}."
            ),
        )
    return text


def unit_command(value: str, *, field: str = "ExecStart") -> str:
    """
    Make a command line the value of an ``Exec*=`` directive: one command, its program absolute.

    The last thing every command goes through on its way into a unit (the ``exec`` macro of the
    templates, and whoever writes the directive itself), whoever wrote the command. What a program
    runs as is the unit's own ``User=`` and sandbox, so nothing in the command may tell systemd
    otherwise: the text is read the way systemd reads it and its program has to be a path. One named
    otherwise (``node server.js``, ``./bin/server``, a program installed later) is started through
    ``env``, which finds it when the unit starts, by the unit's ``PATH`` or from its directory.
    Variables and specifiers stay: ``${PORT}`` is how an application is told its port, and ``%i``
    is the instance of a template.

    Args:
        value: The command line, quoted as systemd reads it. Empty for a unit that has none.
        field: The directive, for the message.

    Returns:
        The value to write.

    Raises:
        EnvironmentValidationError: A control character, something other than a program at the
            front, a second command, or a quote or a backslash left open (systemd would go on
            reading the next line of the unit as the same one).
    """
    command = validate_unit_value(value, field=field).strip(" ")
    if not command:
        return command
    quote = ""
    escaped = False
    starts_word = True
    for position, char in enumerate(command):
        if escaped:
            escaped = starts_word = False
        elif char == "\\":
            escaped = True
        elif quote:
            quote = "" if char == quote else quote
        elif char in "\"'":
            quote, starts_word = char, False
        elif char == ";" and starts_word and command[position + 1 : position + 2] in ("", " "):
            raise EnvironmentValidationError.from_text(
                say("unit_command.several", directive=field, command=command)
            )
        else:
            starts_word = char == " "
    if quote or escaped:
        raise EnvironmentValidationError.from_text(
            say("unit_command.unfinished", directive=field, command=command)
        )
    program = command.lstrip("\"'")
    if not program or program[0] in UNIT_COMMAND_PREFIXES:
        raise EnvironmentValidationError.from_text(
            say("unit_command.program", directive=field, command=command)
        )
    return command if program.startswith("/") else f"{_ENV_PROGRAM} {command}"


def escape_systemd_value(value: str) -> str:
    """
    Escape a value for interpolation inside a double-quoted directive value.

    Args:
        value: Validated, unescaped value.

    Returns:
        The value with backslashes and double quotes C-escaped and ``%``
        doubled so systemd does not expand it as a specifier.
    """
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")
