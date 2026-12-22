# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What Docker already has under the names of a stack, and whether it is the stack's to use.

Compose makes a volume that is not there and uses the one that is, with what it holds, whoever made it.
Two names lead to one that is already there. The project's own (``<project>_data``), when an earlier
application of the same domain was deleted and its volumes were kept: they are the next one's when it is
of the same team, and nobody else's. And a fixed one (``name:``), which any file can spell.

Docker does not know about teams and the application's row is gone, so the team is written down beside the
models of the stacks, as root's: before a new stack starts, and again when it is deleted.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from noust.core import paths
from noust.core.docker import reading
from noust.core.exceptions import DeploymentError
from noust.core.server_text import say
from noust.core.store import App
from noust.core.teams.leftovers import may_have, team_of_app
from noust.deployers.helpers import compose_model

if TYPE_CHECKING:
    from noust.deployers.docker_compose import DockerComposeDeployer

__all__ = ["already_there", "remember_team", "require_own_volumes"]

#: The file that says which team a project's volumes are of.
TEAM_SUFFIX = ".team"


def team_path(project: str) -> Path:
    """
    Args:
        project: A Compose project.

    Returns:
        ``<models directory>/<project>.team``.

    Raises:
        ValueError: The name is not one Compose accepts.
    """
    return compose_model.model_path(project).with_suffix(TEAM_SUFFIX)


def _team_that_left(project: str) -> int | None:
    """
    Args:
        project: A Compose project.

    Returns:
        The team written down for it, or None when nothing says.
    """
    try:
        text = team_path(project).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return int(text) if text.isdecimal() else None


def remember_team(deployer: DockerComposeDeployer, project: str, app: App | None) -> None:
    """
    Write down which team a project's volumes are of.

    Args:
        deployer: The deployer of the stack.
        project: Its Compose project.
        app: Its row, or None while it has none.
    """
    team = team_of_app(deployer.store, app)
    if team is None:
        return
    deployer.fs.make_dir(paths.compose_models_dir(), mode=0o700, parents=True)
    deployer.fs.write_text(team_path(project), f"{team}\n", mode=0o600)


def require_own_volumes(deployer: DockerComposeDeployer, project: str, app: App | None) -> None:
    """
    Refuse to start a new stack over the volumes an application of another team left.

    Args:
        deployer: The deployer of the stack.
        project: The Compose project it is about to run as.
        app: The application's row, when it was not a stack until now; None for a new one.

    Raises:
        DeploymentError: The project has volumes, and they are another team's or nobody can say whose.
            Nothing was fetched or made.
        DockerUnavailableError: Docker could not be asked.
    """
    left = any(
        volume.project == project or volume.name.startswith(f"{project}_")
        for volume in reading.list_volumes(deployer.runner)
    )
    if left and not may_have(deployer.store, app, _team_that_left(project)):
        label = f"{reading.COMPOSE_PROJECT}={project}"
        raise DeploymentError.from_text(
            say(
                "compose_guard.volumes_left",
                domain=deployer.domain,
                command=f"docker volume ls --filter label={label}",
            )
        )


def _names_of_the_last_start(project: str, section: str) -> set[str]:
    """
    Args:
        project: A Compose project.
        section: ``volumes`` or ``networks``.

    Returns:
        The names in Docker the stack last started with, from the model kept for root alone.
    """
    try:
        model = json.loads(compose_model.model_path(project).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    entries = model.get(section) if isinstance(model, dict) else None
    if not isinstance(entries, dict):
        return set()
    return {str(e["name"]) for e in entries.values() if isinstance(e, dict) and e.get("name")}


def already_there(deployer: DockerComposeDeployer, project: str, kind: str) -> frozenset[str]:
    """
    Name the volumes or the networks this server has that a stack neither made nor runs with.

    Args:
        deployer: The deployer of the stack.
        project: Its Compose project.
        kind: ``volume`` or ``network``.

    Returns:
        Their names in Docker. One the stack started with the last time, or one of its containers has,
        is left out: it is what the stack already had.

    Raises:
        DockerUnavailableError: Docker could not be asked.
    """
    runner = deployer.runner
    listed: list[Any] = (
        [*reading.list_volumes(runner)] if kind == "volume" else [*reading.list_networks(runner)]
    )
    others = {thing.name for thing in listed if thing.project != project}
    if not others:
        return frozenset()
    others -= _names_of_the_last_start(project, f"{kind}s")
    for container in reading.list_containers(runner) if others else ():
        if container.project == project:
            others -= set(container.mounts if kind == "volume" else container.networks)
    return frozenset(others)
