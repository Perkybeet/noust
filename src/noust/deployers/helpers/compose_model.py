# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A Compose stack starts from the model that was judged, never from the files of its tree.

The guard judges what ``docker compose config`` resolves a stack to (its includes, extends, variables and
profiles). Compose reads the tree again when it starts the stack, and a container of the stack can write
that tree: between the judgement and the start, it can put back what the judgement refused. So what
judges a stack keeps the model it judged (:func:`keep`), and every way of starting it (the unit's
``ExecStart`` and ``ExecReload``, an update, a relay, the supervisor of a machine without systemd, a
restore that starts a database's service) gives Compose that model as its only file (:func:`argv`,
:func:`unit_command`): the includes are already folded into it, the variables already interpolated (a
literal ``$`` stays escaped), and its ``.env`` is one Noust writes with the profiles and nothing else.

The model holds the stack's resolved variables, its secrets among them. It is written for root alone,
``0600`` in a ``0700`` directory outside the tree and outside the state directory
(:func:`noust.core.paths.compose_models_dir`), through the filesystem seam, and removed with the
application (:func:`forget`). It is never logged.

A judgement that refuses leaves no model: the one of before is removed, and nothing starts from it.

A stack is stopped from the same model, so the hooks it declares before a stop run, and then by the name
of its project whatever that left (:mod:`noust.core.docker.by_name`). Only a model that runs nothing of
the tree when it is taken down gets the copy it is stopped from (:func:`stop_path`): Compose runs a
service's ``provider`` on ``down``, and a provider names a program that a relative path finds in the tree.
Such a stack is stopped by its name alone.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from noust.core import paths
from noust.core.docker import reading
from noust.core.docker.errors import DockerUnavailableError
from noust.core.exceptions import StartHeldBackError
from noust.core.fs import FileSystem, get_fs
from noust.core.server_text import say

if TYPE_CHECKING:
    from noust.deployers.docker_compose import DockerComposeDeployer

__all__ = [
    "ENV_SUFFIX",
    "MODEL_SUFFIX",
    "active_profiles",
    "argv",
    "clear",
    "env_path",
    "forecast_path",
    "forget",
    "keep",
    "model_path",
    "note_recreated",
    "prepare",
    "problem_of",
    "recreated_by_the_model",
    "recreations",
    "stop_argv",
    "stop_path",
    "stop_unit_command",
    "stops_without_the_tree",
    "unit_command",
    "unit_commands",
    "write",
]

MODEL_SUFFIX = ".json"
ENV_SUFFIX = ".env"
RECREATE_SUFFIX = ".recreate"
#: The copy of the model a stack is stopped from.
STOP_SUFFIX = ".stop.json"

#: A Compose project's name, as Compose itself accepts it: the name of a file of the directory.
_PROJECT = re.compile(r"[a-z0-9][a-z0-9_-]*")

#: What may be written into the line of a unit: no quote, space, ``%`` or ``$``.
_UNIT_SAFE = re.compile(r"[A-Za-z0-9_./+:@,=-]+")

#: The attribute of a deployer that holds the model its process judged, and why there is none.
_JUDGED = "_judged_model"
_UNRESOLVED = "_model_problem"


def _project(project: str) -> str:
    """
    Raises:
        ValueError: The name is not one Compose accepts, so it cannot name a file of the directory.
    """
    if _PROJECT.fullmatch(project) is None:
        raise ValueError(f"{project!r} is not a Compose project's name")
    return project


def model_path(project: str) -> Path:
    """
    Name the file a stack's judged model is kept in.

    Args:
        project: The stack's Compose project.

    Returns:
        ``<models directory>/<project>.json``.

    Raises:
        ValueError: The name is not one Compose accepts.
    """
    return paths.compose_models_dir() / f"{_project(project)}{MODEL_SUFFIX}"


def stop_path(project: str) -> Path:
    """
    Name the copy of the model a stack is stopped from, which only a stack it is safe for has.

    Args:
        project: The stack's Compose project.

    Returns:
        ``<models directory>/<project>.stop.json``.

    Raises:
        ValueError: The name is not one Compose accepts.
    """
    return paths.compose_models_dir() / f"{_project(project)}{STOP_SUFFIX}"


def stops_without_the_tree(model: Mapping[str, Any]) -> bool:
    """
    Say whether taking a stack down from its model runs nothing of its tree.

    Args:
        model: The model, as judged.

    Returns:
        False when a service has a ``provider``, which Compose runs on ``down``.
    """
    services = model.get("services")
    if not isinstance(services, Mapping):
        return True
    return not any(isinstance(data, Mapping) and "provider" in data for data in services.values())


def env_path(project: str) -> Path:
    """
    Name the ``.env`` a stack starts with: its profiles, and nothing of its tree.

    Args:
        project: The stack's Compose project.

    Returns:
        ``<models directory>/<project>.env``.

    Raises:
        ValueError: The name is not one Compose accepts.
    """
    return paths.compose_models_dir() / f"{_project(project)}{ENV_SUFFIX}"


def keep(
    deployer: DockerComposeDeployer, model: Mapping[str, Any] | None, problem: str = ""
) -> None:
    """
    Keep on a deployer the model its process judged, for what starts the stack next.

    Args:
        deployer: The deployer of the stack.
        model: What Compose resolved and the guard let through; None when the judgement refused it or
            there was no model to judge.
        problem: Why Compose gave no model, when it gave none.
    """
    setattr(deployer, _JUDGED, dict(model) if model is not None else None)
    setattr(deployer, _UNRESOLVED, problem)


def clear(deployer: DockerComposeDeployer) -> None:
    """
    Forget the model a deployer's process judged, so that the next start judges the tree as it is now.

    What puts the files of before back (the way back of a failed update) clears it: the model of the
    update is not the stack of before.

    Args:
        deployer: The deployer of the stack.
    """
    keep(deployer, None)


def active_profiles(deployer: DockerComposeDeployer) -> list[str]:
    """
    Say which profiles a stack starts with.

    The ones the store records for it (the unit's ``COMPOSE_PROFILES``); else the ones its ``.env``
    names, which Compose reads from there when nothing else names them.

    Args:
        deployer: The deployer of the stack.

    Returns:
        The profiles, in order; empty for none.
    """
    if deployer.compose_profiles:
        return [name for name in deployer.compose_profiles if name]
    if not deployer.compose_path:
        return []
    from noust.deployers.helpers import compose_variables

    values, _used = compose_variables.read_values(deployer.compose_path, deployer.app_path)
    return [name.strip() for name in values.get("COMPOSE_PROFILES", "").split(",") if name.strip()]


def _stack_project(deployer: DockerComposeDeployer, project: str | None) -> str:
    """
    Raises:
        StartHeldBackError: The stack has no project to name its model after.
    """
    from noust.deployers.helpers import compose_privileges

    named = project or compose_privileges.stack_project(
        deployer._pinned_project(), deployer.app_path, deployer.compose_path
    )
    if not named:
        raise StartHeldBackError.from_text(
            say(
                "compose_gate.cannot_tell",
                domain=deployer.domain,
                problem="the stack has no Compose project to keep its model under",
                update_command=f"noust update {deployer.domain}",
            )
        )
    return named


def write(
    deployer: DockerComposeDeployer,
    model: Mapping[str, Any],
    *,
    project: str | None = None,
    fs: FileSystem | None = None,
) -> Path:
    """
    Write the model a stack starts from, and the ``.env`` with its profiles.

    Args:
        deployer: The deployer of the stack.
        model: The model, as judged.
        project: The project to keep it under; the stack's own by default.
        fs: The filesystem seam; the process-wide one by default.

    Returns:
        The model's file.

    Raises:
        StartHeldBackError: The stack has no project.
    """
    fs = fs or get_fs()
    named = _stack_project(deployer, project)
    fs.make_dir(paths.compose_models_dir(), mode=0o700, parents=True)
    fs.chmod(paths.compose_models_dir(), 0o700)
    target = model_path(named)
    text = json.dumps(model, indent=1, sort_keys=True) + "\n"
    fs.write_text(target, text, mode=0o600)
    if stops_without_the_tree(model):
        fs.write_text(stop_path(named), text, mode=0o600)
    else:
        fs.remove(stop_path(named), missing_ok=True)
    profiles = ",".join(active_profiles(deployer))
    fs.write_text(env_path(named), f"COMPOSE_PROFILES={profiles}\n", mode=0o600)
    # What is about to start is what the forecast announced.
    fs.remove(forecast_path(named), missing_ok=True)
    return target


def forecast_path(project: str) -> Path:
    """
    Name the file that says which services the first start of a stack from its model recreates.

    Args:
        project: The stack's Compose project.

    Returns:
        ``<models directory>/<project>.recreate``.

    Raises:
        ValueError: The name is not one Compose accepts.
    """
    return paths.compose_models_dir() / f"{_project(project)}{RECREATE_SUFFIX}"


def note_recreated(
    deployer: DockerComposeDeployer,
    project: str,
    services: list[str],
    *,
    fs: FileSystem | None = None,
) -> None:
    """
    Write down which services the next start of a stack recreates, until that start writes its model.

    Args:
        deployer: The deployer of the stack.
        project: The stack's Compose project.
        services: What :func:`recreated_by_the_model` named; nothing is written for none.
        fs: The filesystem seam; the process-wide one by default.
    """
    if not services:
        return
    fs = fs or get_fs()
    fs.make_dir(paths.compose_models_dir(), mode=0o700, parents=True)
    said = json.dumps({"domain": deployer.domain, "services": services})
    fs.write_text(forecast_path(project), said + "\n", mode=0o600)


def recreations() -> dict[str, list[str]]:
    """
    Say which stacks recreate services at their next start, and which.

    Returns:
        The services, by the application's domain; empty when none was written down.
    """
    found: dict[str, list[str]] = {}
    directory = paths.compose_models_dir()
    if not directory.is_dir():
        return found
    for path in sorted(directory.glob(f"*{RECREATE_SUFFIX}")):
        try:
            said = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        services = said.get("services") if isinstance(said, dict) else None
        if isinstance(said, dict) and isinstance(said.get("domain"), str) and services:
            found[said["domain"]] = [str(name) for name in services]
    return found


def forget(project: str | None, *, fs: FileSystem | None = None) -> None:
    """
    Remove a stack's model, the copy it is stopped from and its ``.env``: the application is gone, or its
    judgement refused (it is then stopped by its name alone).

    Args:
        project: The stack's Compose project; nothing is done for None.
        fs: The filesystem seam; the process-wide one by default.
    """
    if not project or _PROJECT.fullmatch(project) is None:
        return
    fs = fs or get_fs()
    fs.remove(model_path(project), missing_ok=True)
    fs.remove(stop_path(project), missing_ok=True)
    fs.remove(env_path(project), missing_ok=True)
    fs.remove(forecast_path(project), missing_ok=True)


def _judged(deployer: DockerComposeDeployer) -> dict[str, Any]:
    """
    Return the model this process judged for a stack, judging it now when nothing did.

    A stack that has no record (nothing ever judged it, and it starts as it always did) starts from what
    Compose resolves now, without a judgement, as its unit does.

    Raises:
        StartHeldBackError: The judgement refused the stack, or Compose could not resolve it: nothing
            starts, and never from a model of before.
    """
    model = getattr(deployer, _JUDGED, None)
    if model is not None:
        return dict(model)
    from noust.deployers import compose_gate

    outcome = compose_gate.judge(deployer, note=True)
    if not outcome.allowed:
        raise outcome.error(StartHeldBackError)
    if outcome.unrecorded:
        compose_gate.resolve_unjudged(deployer)
    model = getattr(deployer, _JUDGED, None)
    if model is None:
        raise StartHeldBackError.from_text(
            say(
                "compose_gate.cannot_tell",
                domain=deployer.domain,
                problem=problem_of(deployer),
                update_command=f"noust update {deployer.domain}",
            )
        )
    return dict(model)


def problem_of(deployer: DockerComposeDeployer) -> str:
    """
    Say why a deployer has no model: what Compose answered when it was asked for one.

    Args:
        deployer: The deployer of the stack.

    Returns:
        Compose's words, or a sentence of Noust's when nothing was said.
    """
    return getattr(deployer, _UNRESOLVED, "") or "docker compose config did not resolve the stack"


def prepare(deployer: DockerComposeDeployer, *, project: str | None = None) -> tuple[str, Path]:
    """
    Write the model this process judged for a stack where its start reads it.

    Args:
        deployer: The deployer of the stack.
        project: The project to keep it under; the stack's own by default.

    Returns:
        The project and the model's file.

    Raises:
        StartHeldBackError: The stack may not start (see :func:`_judged`).
    """
    model = _judged(deployer)
    named = _stack_project(deployer, project)
    return named, write(deployer, model, project=named, fs=deployer.fs)


def argv(deployer: DockerComposeDeployer, *args: str, project: str | None = None) -> list[str]:
    """
    Build the ``docker compose`` command that starts (or recreates, or runs) a stack from its judged model.

    The model is the one this process judged; a process that judged nothing judges the stack first
    (:mod:`noust.deployers.compose_gate`), and one whose judgement refuses starts nothing. Compose is
    given the model as its only file, the application directory as the project directory (the labels
    say where the stack lives, as before), Noust's own ``.env`` and the stack's profiles: nothing of the
    tree is read but what a build or a bind mount names.

    Args:
        deployer: The deployer of the stack.
        args: The subcommand and its arguments (``up -d ...``, ``run ...``).
        project: The project to address; the stack's own by default.

    Returns:
        The argument vector; for a container application, the one of its own compose file.

    Raises:
        StartHeldBackError: The stack may not start (see :func:`_judged`).
    """
    if deployer.APP_TYPE != "docker-compose":
        # A container application's compose file is Noust's, rendered from its own settings: no
        # repository writes it and no gate judges it (compose_privileges.gate_command).
        return deployer._compose(*args, project=project)
    named, target = prepare(deployer, project=project)
    command = [
        "docker",
        "compose",
        "-p",
        named,
        "-f",
        str(target),
        "--project-directory",
        str(deployer.app_path),
        "--env-file",
        str(env_path(named)),
    ]
    for profile in active_profiles(deployer):
        command.extend(["--profile", profile])
    command.extend(args)
    return command


def unit_command(project: str, *args: str) -> str:
    """
    Write the line of a stack's unit that starts it from its judged model.

    The gate in front of it (``ExecStartPre=``, and first in ``ExecReload=``) judges the stack and writes
    the model; the project directory is the unit's working directory, and the profiles come from the
    unit's ``COMPOSE_PROFILES`` or, without it, from the ``.env`` the gate writes.

    Args:
        project: The stack's Compose project.
        args: The subcommand and its arguments.

    Returns:
        What follows ``ExecStart=`` or ``ExecReload=``.

    Raises:
        ValueError: The project or the directory of the models cannot be written into the line of a
            unit.
    """
    return _unit_line(project, model_path(project), *args)


def _unit_line(project: str, model: Path, *args: str) -> str:
    """
    Write a line of a stack's unit that gives Compose a model as its only file.

    Args:
        project: The stack's Compose project.
        model: The model's file.
        args: The subcommand and its arguments.

    Returns:
        The command, without its directive.

    Raises:
        ValueError: A path cannot be written into the line of a unit.
    """
    env = env_path(project)
    for value in (str(model), str(env)):
        if _UNIT_SAFE.fullmatch(value) is None:
            raise ValueError(f"{value!r} cannot be written into the line of a unit")
    return " ".join(
        [
            "/usr/bin/docker compose -p",
            project,
            "-f",
            str(model),
            "--project-directory . --env-file",
            str(env),
            *args,
        ]
    )


def unit_commands(project: str | None) -> dict[str, str]:
    """
    Write what the unit of a stack with the gate starts it and stops it with, for its template.

    Args:
        project: The stack's Compose project; None for a stack without the gate, or without a project
            the store records, which starts from its files as it always did.

    Returns:
        ``start_command`` and ``stop_first`` for the template; nothing for None.

    Raises:
        ValueError: The project or the directory of the models cannot be written into the line of a
            unit.
    """
    if project is None:
        return {}
    return {
        "start_command": unit_command(project, "up", "-d"),
        "stop_first": stop_unit_command(project),
    }


def stop_unit_command(project: str) -> str:
    """
    Write the line of a stack's unit that takes it down from its model, before the stop by its name.

    The unit runs it with its failure ignored: a stack with no copy to stop from (its model has a
    provider, or its judgement refused) is stopped by its name alone, by the line after it.

    Args:
        project: The stack's Compose project.

    Returns:
        What follows ``ExecStop=-``.

    Raises:
        ValueError: The project or the directory of the models cannot be written into the line of a
            unit.
    """
    return _unit_line(project, stop_path(project), "down")


def stop_argv(deployer: DockerComposeDeployer, project: str, *args: str) -> list[str] | None:
    """
    Build the command that stops a stack from its model, when it has the copy to stop from.

    Args:
        deployer: The deployer of the stack.
        project: The stack's Compose project.
        *args: ``down`` or ``stop`` and its arguments.

    Returns:
        The argument vector; None for a stack that is stopped by its name alone.
    """
    try:
        target = stop_path(project)
    except ValueError:
        return None
    if not target.is_file():
        return None
    return [
        "docker",
        "compose",
        "-p",
        project,
        "-f",
        str(target),
        "--project-directory",
        str(deployer.app_path),
        "--env-file",
        str(env_path(project)),
        *args,
    ]


def _hashes(output: str) -> dict[str, str]:
    """Read ``service hash`` lines, as ``docker compose config --hash`` and the label reader print them."""
    found: dict[str, str] = {}
    for line in output.splitlines():
        service, _, value = line.strip().partition(" ")
        if service and value.strip():
            found[service] = value.strip()
    return found


def recreated_by_the_model(deployer: DockerComposeDeployer, project: str) -> list[str]:
    """
    Name the services of a running stack that its first start from the model recreates, though they
    did not change.

    Compose recreates a container whose configuration hash differs from the one it was created with, and
    an older Compose hashes a service read from the model otherwise than read from its file: 2.0.1 every
    service, 2.17.3 those with an ``env_file``; 2.40.3 and 5.8.1 none. What is compared is the hash this
    machine's Compose gives the model, never a version number. Nothing is started, and the model asked for
    here is kept in a private file only while Compose reads it.

    Args:
        deployer: The deployer of the stack, as its unit runs it.
        project: The stack's Compose project.

    Returns:
        The services, in order; empty when none, or when Compose or Docker did not answer.
    """
    from noust.deployers.helpers import compose_privileges
    from noust.deployers.helpers.compose_guard import RESOLVE_TIMEOUT, resolve_model

    if not deployer.compose_path:
        return []
    model, _problem = resolve_model(
        deployer.runner, compose_privileges.resolve_commands(deployer), deployer.app_path
    )
    if model is None:
        return []
    fs = deployer.fs
    fs.make_dir(paths.compose_models_dir(), mode=0o700, parents=True)
    probe = paths.compose_models_dir() / f"{_project(project)}.forecast{MODEL_SUFFIX}"
    try:
        fs.write_text(probe, json.dumps(model), mode=0o600)
        command = ["docker", "compose", "-p", project, "-f", str(probe)]
        command += ["--project-directory", str(deployer.app_path), "--env-file", "/dev/null"]
        for profile in active_profiles(deployer):
            command.extend(["--profile", profile])
        asked = deployer.runner.run(
            [*command, "config", "--hash", "*"], cwd=deployer.app_path, timeout=RESOLVE_TIMEOUT
        )
    finally:
        fs.remove(probe, missing_ok=True)
    if not asked.success:
        return []
    try:
        running = reading.config_hashes(deployer.runner, project, timeout=RESOLVE_TIMEOUT)
    except DockerUnavailableError:
        return []
    from_model = _hashes(asked.stdout)
    return sorted(
        service
        for service, value in running.items()
        if service in from_model and from_model[service] != value
    )
