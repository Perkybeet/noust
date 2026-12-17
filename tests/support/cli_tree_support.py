# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The one way the tests that judge the whole command tree walk it.

Walking with ``list_commands`` and ``get_command`` misses what the root dispatches by itself: the
verbs of ``noust deploy``. :func:`noust.cli.app.documented_commands` is the reader that knows
them, so every guard that visits "every command" goes through here and none keeps a walker of its
own.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import click

from noust.cli.app import documented_commands


def walk(
    command: click.Command,
    path: tuple[str, ...] = (),
    parent: click.Context | None = None,
) -> Iterator[tuple[tuple[str, ...], click.Command]]:
    """
    Visit a command and everything under it, hidden commands included.

    Args:
        command: Where to start, normally the root.
        path: Names leading to it.
        parent: The context of the group above, so a group that reads its parent sees it.

    Yields:
        ``(path, command)`` for the command and then each descendant, by name.
    """
    yield path, command
    if isinstance(command, click.Group):
        ctx = click.Context(command, parent=parent, info_name=command.name or "cli")
        for name, child in documented_commands(command, ctx):
            yield from walk(child, (*path, name), ctx)


def commands_named(text: str) -> list[str]:
    """
    Find the commands a sentence tells the operator to run.

    Args:
        text: A refusal, a hint or a help text.

    Returns:
        Each ``noust`` and the words after it that could be a command's path.
    """
    return [match.group(0) for match in re.finditer(r"noust(?: [a-z][a-z-]*){1,4}", text)]


def names_a_command(named: str) -> bool:
    """
    Args:
        named: One entry of :func:`commands_named`.

    Returns:
        Whether it begins with a command of the tree, the rest being its arguments, so a sentence
        that sends the operator to a command that was renamed fails here and not in their terminal.
    """
    words = tuple(named.split()[1:])
    paths = dict(walk(cli_root()))
    return any(
        words[:size] in paths and not isinstance(paths[words[:size]], click.Group)
        for size in range(1, len(words) + 1)
    )


def cli_root() -> click.Command:
    """Returns: The root command, imported when asked (the module is a heavy import)."""
    from noust.cli.app import cli

    return cli
