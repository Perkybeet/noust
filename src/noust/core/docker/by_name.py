# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Stopping a Compose stack by the name of its project, reading none of its files.

Stopping needs nothing a file says. Compose wrote on every container which project it is of and what it
depends on, and Docker keeps the signal and the wait each was made with, so Compose given the project's
name alone stops the same containers in the same order. Given the files it also does what they say **now**
(a hook before a stop, a provider of a service), and those are in a directory the stack's own containers
can have mounted: nobody has judged them since the stack started. A stop is never held back either, so
there is no gate to judge them at. It is given nothing to read.

That takes three things, and each is needed: no ``-f``; no ``COMPOSE_FILE`` in the environment
(:mod:`noust.core.command_environment` drops it, and the unit's line unsets it); and an empty file in the
place of the ``.env`` Compose looks for in the directory it runs from, which can name a Compose file too.
A stack whose directory is unreadable, or gone, stops the same.

It is also the one place that knows :data:`VERBS`, the subcommands that stop:
:meth:`~noust.deployers.docker_compose.DockerComposeDeployer._compose` hands them here, so a caller cannot
write one that reads the files.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from noust.core.runner import CommandResult, CommandRunner

__all__ = ["VERBS", "argv", "run", "stops", "unit_line"]

#: The subcommands that stop a stack or part of it.
VERBS = frozenset({"down", "stop", "kill", "rm"})

#: Compose reads this in the place of the ``.env`` of the directory it runs from.
_NO_ENV = ("--env-file", "/dev/null")

#: Somewhere that is always there, unlike the stack's own directory.
_ANYWHERE = Path("/")

_LIST_TIMEOUT = 30


def stops(args: Sequence[str]) -> bool:
    """
    Say whether a Compose subcommand stops something.

    Args:
        args: The subcommand and its arguments.

    Returns:
        True for one of :data:`VERBS`.
    """
    return bool(args) and args[0] in VERBS


def argv(project: str, *args: str) -> list[str]:
    """
    Build the command that stops a stack, or part of it, by its project's name.

    Args:
        project: The Compose project.
        *args: The subcommand and its arguments (``down --remove-orphans``, ``stop db``).

    Returns:
        The argument list.
    """
    return ["docker", "compose", "-p", project, *_NO_ENV, *args]


def unit_line(project: str) -> str:
    """
    Write what the unit of a stack stops it with.

    The unit's environment names the stack's Compose file, for the commands that start it, so it is taken
    out for this one. Nothing of Noust is in the line: a stack stops after Noust is removed.

    Args:
        project: The Compose project.

    Returns:
        The command, without its directive.
    """
    return "/usr/bin/env -u COMPOSE_FILE /usr/bin/" + " ".join(argv(project, "down"))


def run(
    runner: CommandRunner,
    project: str,
    *args: str,
    timeout: int,
) -> CommandResult:
    """
    Stop a stack, or some services of it, whatever state its directory is in.

    A Compose that cannot do it from a name alone (``stop`` in the first releases of 2.x asks for a file)
    has its containers stopped through Docker, found by the label Compose wrote on them. They keep the
    signal and the wait they were made with; what is lost is the order between them.

    Args:
        runner: Runs Docker.
        project: The Compose project.
        *args: ``down`` or ``stop`` with its arguments; for ``stop``, the services (all when none).
        timeout: Deadline in seconds of each command.

    Returns:
        Compose's outcome, or Docker's when Compose could not and Docker did.
    """
    result = runner.run(argv(project, *args), cwd=_ANYWHERE, timeout=timeout)
    if result.success or not args or args[0] not in ("down", "stop"):
        return result
    services = [word for word in args[1:] if not word.startswith("-")]
    ids = _containers(runner, project, services)
    if not ids:
        return result
    stopped = runner.run(["docker", "stop", *ids], cwd=_ANYWHERE, timeout=timeout)
    if not stopped.success or args[0] == "stop":
        return stopped if stopped.success else result
    removed = runner.run(["docker", "rm", "--force", *ids], cwd=_ANYWHERE, timeout=timeout)
    return removed if removed.success else result


def _containers(runner: CommandRunner, project: str, services: Sequence[str]) -> list[str]:
    """
    Find the containers of a project that Compose left.

    Args:
        runner: Runs Docker.
        project: The Compose project.
        services: Only these services'; every one when empty.

    Returns:
        Their ids; none when Docker does not say.
    """
    found: list[str] = []
    for service in services or [""]:
        labels = ["--filter", f"label=com.docker.compose.project={project}"]
        if service:
            labels += ["--filter", f"label=com.docker.compose.service={service}"]
        listed = runner.run(
            ["docker", "ps", "--all", "--quiet", "--no-trunc", *labels], timeout=_LIST_TIMEOUT
        )
        if listed.success:
            found += [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    return found
