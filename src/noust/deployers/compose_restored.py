# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The images of a Compose stack whose files a backup has just put back.

A rollback to a backup restores the files of an application, rebuilds what they build and restarts
it behind the health gate. A stack has no dependencies to install and nothing built in its tree:
what its files build is its images, and its unit's ``docker compose up`` recreates the containers
whose image or definition changed. So the rebuild of a stack is the build an update makes, over the
files that came back, after the same questions about what those files ask of the server.

A module of its own beside :mod:`noust.deployers.docker_compose`, which does not grow.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from noust.deployers.docker_compose import stack_deployer

if TYPE_CHECKING:
    from noust.core.store import App
    from noust.deployers.docker_compose import DockerComposeDeployer


class RestoredStack:
    """
    The rebuild a rollback asks for, of a stack whose files are already the restored ones.

    Attributes:
        deployer: What addresses the stack: the compose file its unit names, its project.
        logger: Where the build is reported: the deployer's own.
    """

    def __init__(self, app: App, *, verbose: bool = False) -> None:
        """
        Args:
            app: The application's row.
            verbose: Verbosity of the deployer.

        Raises:
            ServiceError: The unit exists and is not Noust's.
            ValidationError: The compose file the unit names is not a path inside the application.
        """
        self.deployer: DockerComposeDeployer = stack_deployer(app, verbose=verbose)
        self.logger = self.deployer.logger

    def install_dependencies(self) -> bool:
        """
        Judge the restored files as an update judges the ones it fetched.

        Returns:
            True: a stack installs nothing on the server.

        Raises:
            DeploymentError: There is no compose file, or it needs a variable nobody set.
            ValidationError: It asks for something of the server nobody accepted.
        """
        deployer = self.deployer
        deployer._acceptance_source = "update"
        if deployer.compose_path is None:
            deployer._discover_compose_file()
        document = deployer._load_compose_document()
        deployer._check_update_privileges(document)
        deployer._require_variables(document)
        deployer._check_final_privileges()
        return True

    def build(self) -> bool:
        """
        Build the stack's images from the restored files, and download the ones they name.

        Returns:
            True when the images are there.

        Raises:
            DockerError: The build failed, with its own output.
        """
        with self.deployer._registry_session():
            self.deployer._build_images()
        return True
