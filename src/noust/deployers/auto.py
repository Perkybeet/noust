# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
``--type auto``, which used to be the default and never detected anything.

The parser defaults ``--type`` to ``auto``; the CLI then replaced ``auto`` with
``"nodejs"`` and deployed. Every Next.js, Vite, Django and static repository
deployed without an explicit ``-t`` therefore ran through the generic Node
deployer, and the whole registry plus every ``detect()`` implementation was dead
code on the default path.

Detection needs the source, and the source arrives over the network, so this
deployer fetches first and decides second, then hands the work to the real
deployer without re-cloning.

**How it runs.** Detection proposes what Noust has always deployed, and a Dockerfile in a Node.js,
Python or Next.js repository never made it a container. ``run_as`` (``noust create --run-as``) takes
the other way when the source can run in it (:mod:`noust.deployers.how_it_runs`), and without it the
alternative is said once, because nobody could tell it existed.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from noust.central import require_server_role
from noust.core import cancellation
from noust.core.appdir.layout import INPLACE, RELEASES, choose_layout
from noust.core.appdir.releases import ReleaseManager
from noust.core.applock import app_lock
from noust.core.config import Config
from noust.core.exceptions import DeploymentError, ValidationError
from noust.core.fs import FileSystem
from noust.core.logger import Logger
from noust.core.runner import get_runner
from noust.core.store import App, get_store
from noust.core.utils import domain_to_app_name
from noust.deployers.helpers.build_config import project_dir, resolve_build
from noust.deployers.helpers.project_file import parse_build_document
from noust.deployers.helpers.release_build import discard_release, stage_release
from noust.deployers.helpers.target import (
    DeployTarget,
    claim_deploy_target,
    claim_name,
    fetch_into_target,
)
from noust.deployers.how_it_runs import (
    FORM_SERVER,
    STATUS_YES,
    HowItRuns,
    decide,
    machine_here,
    read_tree,
)
from noust.deployers.interface import AppDeployer
from noust.deployers.registry import DeployerRegistry
from noust.managers import railpack
from noust.managers.source_manager import SourceManager


class AutoDeployer(AppDeployer):
    """
    Fetches the source, identifies what it is, and delegates.

    Attributes:
        resolved_type: The application type detection settled on, available
            after :meth:`deploy` for callers that want to report it.
        delegate: The deployer that actually performed the deployment.
    """

    APP_TYPE = "auto"
    DISPLAY_NAME = "Auto-detect"
    DEFAULT_PORT = 3000

    #: Never wins detection; it is the thing that runs detection.
    DETECTION_PRIORITY = -1

    #: Chosen when a directory holds nothing any deployer recognises. A repo
    #: with a package.json but no framework is a Node app; a repo with nothing
    #: at all is a mistake worth reporting, so this is only the fallback for
    #: trees that at least look like source.
    FALLBACK_TYPE = "nodejs"

    def __init__(self, verbose: bool = False, fs: FileSystem | None = None):
        """
        Args:
            verbose: Enable verbose logging.
            fs: Filesystem every change goes through. Passed on to the source
                manager and to the deployer this one delegates to, so a
                rehearsal stays a rehearsal across the hand-off.
        """
        self.verbose = verbose
        self._fs = fs
        self.logger = Logger(verbose=verbose)
        self.config = Config()
        self._source_manager: SourceManager | None = None

        self.domain: str = ""
        self.source: str = ""
        self.app_path: Path = Path()
        self.app_name: str = ""
        self.branch: str | None = None
        self._options: dict[str, Any] = {}

        self.resolved_type: str | None = None
        self.delegate: AppDeployer | None = None
        self._run_as: str | None = None

    @property
    def source_manager(self) -> SourceManager:
        """The manager that fetches source code, built on first use."""
        if self._source_manager is None:
            self._source_manager = SourceManager(
                verbose=self.verbose, fs=self._fs, domain=self.domain or None
            )
        return self._source_manager

    @source_manager.setter
    def source_manager(self, manager: SourceManager) -> None:
        """
        Replace the source manager.

        Args:
            manager: The manager to use instead of the default.
        """
        self._source_manager = manager

    def detect(self, path: Path) -> bool:
        """
        Never claims a directory: this deployer asks the others.

        Args:
            path: Directory containing the fetched source code.

        Returns:
            Always False.
        """
        return False

    def configure(
        self,
        domain: str,
        source: str,
        *,
        port: int | None = None,
        webserver: str = "nginx",
        ssl: bool = True,
        branch: str | None = None,
        env_vars: dict[str, str] | None = None,
        app_path: Path | None = None,
        package_manager: str = "auto",
        include_www: bool = False,
        **options: Any,
    ) -> None:
        """
        Record the settings, to be replayed on the deployer that is chosen.

        Args:
            domain: Target domain.
            source: Git URL or local path.
            port: Application port.
            webserver: ``nginx`` or ``apache``.
            ssl: Request a certificate.
            branch: Git branch.
            env_vars: Environment variables for the application.
            app_path: Override the directory the application lives in.
            package_manager: Node package manager, or ``auto``.
            include_www: Also serve and certify the ``www.`` subdomain.
            **options: Passed through to the chosen deployer, except ``run_as`` (``server`` or
                ``container``): which way it runs, which this deployer resolves itself.
        """
        self._run_as = options.pop("run_as", None)
        self.domain = domain
        self.source = source
        self.branch = branch
        self.app_name = domain_to_app_name(domain)
        self.app_path = app_path or (self.config.apps_directory / self.app_name)
        self._options = {
            "port": port,
            "webserver": webserver,
            "ssl": ssl,
            "branch": branch,
            "env_vars": env_vars,
            "app_path": self.app_path,
            "package_manager": package_manager,
            "include_www": include_www,
            **options,
        }

    def resolve(self) -> AppDeployer:
        """
        Fetch the source and build the deployer that matches it.

        Returns:
            A configured deployer, with fetching already done.

        Raises:
            DeploymentError: If the source cannot be fetched, or if the tree
                matches nothing and does not even look like source code.
        """
        if not self.domain:
            raise DeploymentError(
                "Deployer was not configured",
                details="Call configure(domain=..., source=...) before deploy().",
            )

        self.logger.substep(f"Source: {self.source}")
        existing = get_store().get_app(self.domain)
        # Whether *some* deployer could build releases here; the detected one
        # is asked again below, once it is known.
        layout = choose_layout(
            existing,
            self._options.get("layout"),
            app_type=self.APP_TYPE,
            supports_releases=True,
        )
        # Claimed here, not by the deployer chosen below: detection fetches,
        # and an in-place fetch empties a directory that holds an application.
        target = claim_deploy_target(
            self.app_path,
            domain=self.domain,
            existing=existing,
            replace=bool(self._options.get("replace_existing", False)),
        )
        if layout == RELEASES:
            return self._resolve_into_release(existing, target)

        self._fetch_in_place(target)
        try:
            deployer_class = self._detect(self._project_in(self.app_path, existing))
        except (DeploymentError, ValidationError):
            target.undo_fetch(self.fs, self.logger)
            raise

        delegate = deployer_class(verbose=self.verbose, fs=self._fs)
        delegate.configure(self.domain, self.source, **self._options)
        # The code is already on disk; re-fetching would clean the directory and
        # clone it a second time.
        delegate.source_already_fetched = True
        delegate.deploy_target = target
        self.delegate = delegate
        return delegate

    def _fetch_in_place(self, target: DeployTarget) -> None:
        """
        Fetch the source into the application directory, to detect it there.

        Detection runs before the deployer is chosen, so this is the fetch of
        every in-place deploy without ``-t``: it goes through the one that
        never empties a directory holding files (see
        :func:`~noust.deployers.helpers.target.fetch_into_target`).

        Args:
            target: How the application directory was found.

        Raises:
            DeploymentError: The directory holds files and is not a git checkout.
        """
        fetch_into_target(
            target,
            self.source_manager,
            self.source,
            branch=self.branch,
            domain=self.domain,
            logger=self.logger,
        )

    def _resolve_into_release(self, existing: App | None, target: DeployTarget) -> AppDeployer:
        """
        Fetch the source into a new release, detect it there, and hand it over.

        A type that cannot build releases yet (monorepo, docker-compose) makes
        a new application fall back to the in-place layout, the same way the
        server default does for it when the type is given explicitly; an
        explicit request for releases, or an application already on them,
        is an error instead.

        Args:
            existing: The application's store row, when it is already deployed.
            target: How the application directory was found.

        Returns:
            A configured deployer that builds the staged release.

        Raises:
            DeploymentError: If the source cannot be fetched, matches nothing,
                or its type cannot use the layout required of it.
        """
        releases = ReleaseManager(self.app_path, fs=self._fs, logger=self.logger)
        with cancellation.interruptible("fetching the source"):
            staged = stage_release(
                self.source,
                self.branch,
                releases=releases,
                source_manager=self.source_manager,
                logger=self.logger,
            )
        try:
            deployer_class = self._detect(self._project_in(staged.path, existing))
        except (DeploymentError, ValidationError):
            # Nothing was deployed: a new application leaves no directory
            # behind, anything else loses only the release just staged.
            if existing is None and not target.had_files:
                target.undo_fetch(self.fs, self.logger)
            else:
                discard_release(staged.path, releases=releases, logger=self.logger)
            raise

        if not getattr(deployer_class, "SUPPORTS_RELEASES", False):
            # Asked again with the real type: raises for an explicit request
            # or an existing release app, answers "inplace" otherwise.
            choose_layout(
                existing,
                self._options.get("layout"),
                app_type=deployer_class.APP_TYPE,
                supports_releases=False,
            )
            # A new application: what was staged is all this deploy created,
            # and the in-place fetch starts from a clean directory anyway.
            self.logger.substep(f"{deployer_class.APP_TYPE} applications deploy in place")
            if target.had_files:
                # Deployed over with --force: the in-place fetch below
                # updates a checkout there, and refuses anything else; the
                # release goes first.
                discard_release(staged.path, releases=releases, logger=self.logger)
            else:
                target.undo_fetch(self.fs, self.logger)
            self._options["layout"] = INPLACE
            self._fetch_in_place(target)
            delegate = deployer_class(verbose=self.verbose, fs=self._fs)
            delegate.configure(self.domain, self.source, **self._options)
            delegate.source_already_fetched = True
            delegate.deploy_target = target
            self.delegate = delegate
            return delegate

        delegate = deployer_class(verbose=self.verbose, fs=self._fs)
        delegate.configure(self.domain, self.source, **{**self._options, "layout": RELEASES})
        adopt = getattr(delegate, "adopt_release", None)
        if adopt is None:  # pragma: no cover - SUPPORTS_RELEASES implies BaseDeployer
            raise DeploymentError(f"{deployer_class.APP_TYPE} cannot build a staged release")
        adopt(staged)
        delegate.deploy_target = target
        self.delegate = delegate
        return delegate

    def _project_in(self, tree: Path, existing: App | None) -> Path:
        """
        Find the directory the project lives in.

        A repository (or its operator) may say the project is in a
        subdirectory (``build.base_directory``): that is what has to be
        recognised, not the root of a workspace.

        Args:
            tree: The fetched source: a release, or the application directory.
            existing: The application's store row, when it is deployed already.

        Returns:
            ``tree``, or the base directory inside it.

        Raises:
            ValidationError: The build block is not valid, or its base
                directory is a link or missing.
        """
        given = self._options.get("build_document")
        block = (
            parse_build_document(str(given), source="operator")
            if given
            else resolve_build(existing, tree, get_store())
        )
        return project_dir(tree, block.base_directory)

    def _detect(self, tree: Path) -> type[AppDeployer]:
        """
        Identify the fetched source and return the deployer class for it.

        Args:
            tree: Directory holding the fetched source.

        Returns:
            The deployer class.

        Raises:
            DeploymentError: If the tree is empty or names an unknown type.
        """
        app_type = DeployerRegistry.detect(tree, verbose=self.verbose)
        if app_type is None:
            from noust.deployers.container import ContainerDeployer

            # Nothing Noust deploys itself, but Railpack is installed and builds it.
            if ContainerDeployer.builds_with_railpack(tree):
                app_type = ContainerDeployer.APP_TYPE
        if app_type is None and self._run_as is not None:
            # The fallback below would guess a Node.js service; a way that was asked for is not guessed.
            app_type = self._way_asked_for(tree, "")
        if app_type is None:
            if not tree.is_dir() or not any(tree.iterdir()):
                raise DeploymentError(
                    f"Nothing to deploy at {self.source}",
                    details="The fetched source directory is empty.",
                )
            app_type = self.FALLBACK_TYPE
            self.logger.warning(
                f"Could not identify the project; falling back to {app_type}. "
                "Pass --type explicitly to choose."
            )
        else:
            self.logger.substep(f"Detected application type: {app_type}")
            app_type = self._way_asked_for(tree, app_type)

        self.resolved_type = app_type
        deployer_class = DeployerRegistry.get(app_type)
        if deployer_class is None:  # pragma: no cover - registry is populated above
            raise DeploymentError(f"Detected unknown application type: {app_type}")
        if self._options.get("build_document") and not hasattr(deployer_class, "BUILD_KEYS"):
            # Read by a deployer that has no use for it, it would be silently ignored.
            raise DeploymentError(
                f"A {app_type} application is not built by a build block",
                details="It is built where its own configuration says. Leave out --build-file, "
                "or deploy the project as the type that runs it.",
            )
        return deployer_class

    def _way_asked_for(self, tree: Path, detected: str) -> str:
        """
        Apply the way a person asked this to run, or say the other way when they did not.

        Args:
            tree: Directory holding the fetched source.
            detected: The type detection settled on; empty when nothing recognised the source.

        Returns:
            ``detected``, or the type of the way that was asked for.

        Raises:
            DeploymentError: The way asked for cannot be here: it says why and what would make it
                possible, in the words the wizard uses.
        """
        reading = read_tree(tree)
        if not reading.detected and detected:
            # Railpack builds what no deployer of Noust's knows: that is a container, not nothing.
            reading = replace(reading, detected=(detected,))
        if (
            self._run_as is None
            and not reading.dockerfile
            and not get_runner().exists(railpack.BINARY_NAME)
        ):
            # Nothing a container could be built from, so there is nothing to say of one: and a create that
            # has no reason to ask Docker for anything does not start asking it.
            return detected
        decision = decide(reading, machine_here())
        if self._run_as is None:
            self._say_the_other_way(decision)
            return detected
        way = decision.way(self._run_as)
        if way.status != STATUS_YES or way.app_type is None:
            reason = way.reason
            raise DeploymentError(
                reason.text if reason is not None else f"It cannot run as {self._run_as} here",
                details=(reason.hint if reason is not None else None) or "",
                coded=reason,
            )
        return way.app_type

    def _say_the_other_way(self, decision: HowItRuns) -> None:
        """
        Say that the source could run the other way too, and how to choose it.

        Args:
            decision: How the source can run here.
        """
        if not decision.choice:
            return
        if decision.proposed == FORM_SERVER:
            self.logger.substep(
                "It runs directly on the server; --run-as container runs it in a container instead"
            )
        else:
            self.logger.substep(
                "It runs in a container; --run-as server runs it directly on the server instead"
            )

    def deploy(self) -> bool:
        """
        Detect the application type, then run its deployment.

        Returns:
            True if the application ended up deployed.

        Raises:
            NoustError: Whatever the chosen deployer raised.
            AppBusyError: Another operation is running on the application.
        """
        require_server_role("applications")
        if not self.domain:
            raise DeploymentError(
                "Deployer was not configured",
                details="Call configure(domain=..., source=...) before deploy().",
            )
        # Taken before detection fetches anything; the deployer chosen takes
        # it again, which within this thread is the same lock.
        with (
            app_lock(self.domain, "deploy"),
            cancellation.operation_window(self.domain, "deploy"),
            claim_name(self.domain, store=get_store()),
        ):
            # Whatever it chose is a new application, or one that was deployed before
            # and keeps the layout it has: a build that nothing serves yet can be stopped, and
            # an existing one is judged by its row when the window opened.
            chosen = self.resolve()
            return chosen.deploy()


DeployerRegistry.register(AutoDeployer)
