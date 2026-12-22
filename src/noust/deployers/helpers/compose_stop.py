# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Stopping an application's Compose stack, which reads nothing of its tree: from the model it started from,
then by its project's name (:mod:`noust.core.docker.by_name`).

What is left to decide is the name of the project, and that is not read from the tree either when anything
else says it: the store records it for every stack that is under the gate, and the label of its containers
says it for one that is not yet.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from noust.core.docker import by_name, grants, names
from noust.core.docker.errors import DockerUnavailableError
from noust.core.runner import CommandResult
from noust.deployers.helpers import compose_left, compose_model, compose_privileges

if TYPE_CHECKING:
    from noust.deployers.docker_compose import DockerComposeDeployer

__all__ = ["project_of", "run", "take_down"]

#: What taking a stack down is given: every service waits its own grace period, one after another.
STOP_TIMEOUT = 300


def project_of(deployer: DockerComposeDeployer) -> str:
    """
    Say which project a stack is stopped by.

    The project every command of this stack is addressed by (:func:`compose_privileges.stack_project`):
    the one the store records, else the one its directory gives it. Only a stack that names its own
    project with variables, so no file Noust reads says it, is looked for on the labels of the containers
    made from its tree; a new application gets the project of its own name.

    Args:
        deployer: The deployer of the stack.

    Returns:
        The project.
    """
    named = compose_privileges.stack_project(
        deployer._pinned_project(), deployer.app_path, deployer.compose_path
    )
    if named is not None:
        return named
    try:
        labelled = grants.read_tree_projects(deployer.runner, deployer.app_path)
    except DockerUnavailableError:
        labelled = ()
    return labelled[0] if len(labelled) == 1 else names.project_of_directory(deployer.app_name)


def run(deployer: DockerComposeDeployer, *args: str, timeout: int = STOP_TIMEOUT) -> CommandResult:
    """
    Stop a stack, or some services of it: from the model it started from when it has the copy to stop
    from (:func:`compose_model.stop_argv`), and always by its project's name after that.

    Args:
        deployer: The deployer of the stack.
        *args: ``down`` or ``stop`` and its arguments.
        timeout: Deadline in seconds.

    Returns:
        The outcome.
    """
    project = project_of(deployer)
    first = compose_model.stop_argv(deployer, project, *args)
    if first is not None:
        # The hooks the stack declares before a stop run from the model it started from. What that
        # leaves, or a model that cannot do it, is stopped by the name, as a stack with no model is.
        tried = deployer.runner.run(first, cwd=Path("/"), timeout=timeout)
        if not tried.success:
            deployer.logger.warning(
                "Compose could not stop the stack from its model; stopping it by its project's name"
            )
    return by_name.run(deployer.runner, project, *args, timeout=timeout)


def take_down(
    deployer: DockerComposeDeployer, *args: str, timeout: int = STOP_TIMEOUT
) -> CommandResult:
    """
    Take a stack down for good: the application is being deleted.

    The model it started from goes with it (:func:`compose_model.forget`): it holds the stack's resolved
    variables, and nothing may outlive the application. Whose the volumes it keeps are is written down
    while its row still says it (:mod:`noust.deployers.helpers.compose_left`).

    Args:
        deployer: The deployer of the stack.
        *args: ``down`` and its arguments.
        timeout: Deadline in seconds.

    Returns:
        The outcome of the stop.
    """
    result = run(deployer, *args, timeout=timeout)
    project = project_of(deployer)
    app = deployer.store.get_app(deployer.domain)
    if app is not None:
        try:
            compose_left.remember_team(deployer, project, app)
        except (OSError, ValueError) as exc:
            # The application is deleted all the same: its volumes are then for who runs the server
            # to give, as those of one deleted before this was written down.
            deployer.logger.warning(f"Whose the volumes of {project} are was not written: {exc}")
    compose_model.forget(project, fs=deployer.fs)
    return result
