# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Monorepo deployer for Noust.

Handles deployment of Turborepo/pnpm workspace monorepos with multiple
applications, shared databases, and unified build processes.

A monorepo cannot build releases, so an update rebuilds it in place and then
restarts every workspace's unit and probes each one on its own port. When one
does not answer, the tree goes back to the commit it was on before the update
and is rebuilt from it, and the units are restarted and probed again.

Why a checkout and a rebuild, and not the pre-update backup: a backup leaves
out ``node_modules``, ``.git`` and the build output (``dist``, ``build``,
``.next/cache``), so restoring one needs the same install and build anyway;
it replaces the whole tree, so whatever the application wrote into it since
the backup would be lost; and it may not exist, because an update goes on
without one when it cannot be taken. A checkout rewrites tracked files only,
keeps ``.git`` so the next update pulls normally, and leaves every untracked
file - ``.env`` files, uploads - where it is. A tree that is not a git
checkout has no commit to go back to; the update says so and names the
backup as the way back.

Installs and builds run where :mod:`noust.deployers.helpers.sandbox` says,
through the same policy as every other application type: a monorepo created
from 3.1 builds in the sandbox, as its units' account (a monorepo is always in
place, and its units run from the tree it builds); one from before builds as
root, with a clean environment and a warning, until it is tested and enabled.
Migrations run with the application's identity, never as a build.
"""

import contextlib
import json
import secrets
import shutil
import sqlite3
import string
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar

from noust.central import require_server_role
from noust.core import cancellation, paths
from noust.core.appdir.permissions import escapes, hand_over_tree
from noust.core.appdir.releases import REPO_CACHE_DIR, SHARED_DIR, ReleaseManager
from noust.core.applock import app_lock
from noust.core.compose_yaml import load_compose
from noust.core.config import Config
from noust.core.exceptions import (
    BuildError,
    DeploymentError,
    DomainConflictError,
    NoustError,
    OutOfMemoryError,
    RolledBackError,
    SecurityError,
    ServiceError,
    ValidationError,
)
from noust.core.fs import DryRunFileSystem, FileSystem
from noust.core.logger import Icons
from noust.core.runner import CommandResult, CommandRunner, SandboxSpec, get_runner
from noust.core.server_text import say
from noust.core.store import (
    App,
    AppStatus,
    DeploymentTrigger,
    MonorepoWorkspace,
    Service,
    Site,
    get_store,
)
from noust.core.utils import domain_to_app_name
from noust.core.variables.model import BUILD
from noust.core.variables.predefined import RELEASE_ENV_NAME, Deployment
from noust.deployers.helpers import (
    EnvManager,
    PackageManagerHelper,
    PathResolver,
    PrismaHelper,
    TurboHelper,
    WorkspaceHelper,
)
from noust.deployers.helpers import sandbox as build_sandbox
from noust.deployers.helpers.databases import provision_database
from noust.deployers.helpers.deployment_variables import DeploymentVariables, describe_deployment
from noust.deployers.helpers.env_variables import refuse_reserved
from noust.deployers.helpers.health import wait_until_healthy
from noust.deployers.helpers.health_gate import HealthCheck
from noust.deployers.helpers.hooks import (
    CommandHookExecutor,
    DeploymentHooks,
    HookSet,
    prisma_applied_any,
    prisma_applied_migrations,
)
from noust.deployers.helpers.package_manager import PNPM_INSTALL
from noust.deployers.helpers.preflight import repository_unreachable
from noust.deployers.helpers.registration import StoreRegistrar
from noust.deployers.helpers.release_build import StagedRelease
from noust.deployers.helpers.sandbox import BuildPhase, SandboxState
from noust.deployers.helpers.site import (
    WriteOutcome,
    load_app_site,
    refresh_app_site,
    remove_app_site,
    write_app_site,
    write_template_site,
)
from noust.deployers.helpers.site import has_certificate as certificate_on_disk
from noust.deployers.helpers.target import claim_deploy_target, claim_name, fetch_into_target
from noust.deployers.helpers.unit_launch import attach_release_env
from noust.deployers.helpers.workspace_gates import WorkspaceGates, WorkspaceRestart
from noust.deployers.interface import AppDeployer, StepReporter, UpdateResult
from noust.deployers.monorepo_releases import MonorepoReleases, require_not_released
from noust.deployers.recorder import (
    CapturingLogger,
    DeploymentRecorder,
    GitInfo,
    checkout_git_info,
    note_source,
    recorder_for,
    recording,
)
from noust.deployers.registry import DeployerRegistry
from noust.managers import app_identity, unit_hardening
from noust.managers.apache_manager import ApacheManager
from noust.managers.app_names import require_new_unit
from noust.managers.cert_manager import CertManager
from noust.managers.nginx_manager import NginxManager
from noust.managers.port_claims import claimed_ports
from noust.managers.service_manager import ResourceLimits, ServiceManager
from noust.managers.source_manager import SourceManager
from noust.managers.webserver import hsts_header
from noust.validators.environment import validate_environment
from noust.validators.port import find_available_port, is_port_available
from noust.validators.ssh import is_ssh_url

#: Installs and builds in a monorepo touch every workspace; they need minutes,
#: but they still need a deadline.
INSTALL_TIMEOUT = 1800

#: Everything else here is a quick local command.
COMMAND_TIMEOUT = 300

#: What a provisioned engine is handed to the workspaces as, for the warning
#: that says it was not.
_DATABASE_URL_VARIABLES = {"postgresql": "DATABASE_URL", "redis": "REDIS_URL"}


@dataclass
class DatabaseConfig:
    """Configuration for a database to provision."""

    engine: str
    name: str = ""
    user: str = ""
    password: str = ""
    host: str = "localhost"
    port: int = 0
    db_number: int = 0  # For Redis


class MonorepoDeployer(AppDeployer):
    """
    Deployer for Turborepo/pnpm workspace monorepos.

    Handles deployment of multi-app monorepos with:
    - Unified build via Turborepo
    - Multiple systemd services (one per workspace app)
    - Multiple nginx site configurations (subdomain-based routing)
    - Shared database provisioning (PostgreSQL, Redis)
    - Prisma migrations from shared packages
    - Atomic rollback on failure
    """

    APP_TYPE = "monorepo"
    DISPLAY_NAME = "Monorepo (Turborepo/pnpm)"

    #: Created in place, and moved onto releases by the explicit migration (B-16). Not
    #: SUPPORTS_RELEASES, which is the BaseDeployer pipeline: previews, promotion and release
    #: bundles stay out of reach of a type that builds its releases its own way.
    SUPPORTS_RELEASE_LAYOUT: ClassVar[bool] = True

    # Files used to detect this app type
    DETECTION_FILES: ClassVar[list[str]] = [
        "turbo.json",
        "pnpm-workspace.yaml",
    ]

    # A workspace with several deployable apps outranks every single-app signal
    # inside it. See DEFAULT_DETECTION_PRIORITY in interface.py.
    DETECTION_PRIORITY = 90

    # Default ports
    DEFAULT_BASE_PORT = 3000
    DEFAULT_PORT = 3000

    def __init__(
        self,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
    ):
        """
        Initialize the monorepo deployer.

        Args:
            verbose: Enable verbose logging.
            runner: Command runner used for installs and builds. Defaults to the
                process-wide runner, which is what enforces --dry-run.
            fs: Filesystem every change goes through. Defaults to the
                process-wide one, for the same reason.
        """
        self.verbose = verbose
        self._runner = runner
        self._fs = fs
        self.config = Config()
        # Capturable, so the deployment history holds the whole build log.
        self.logger = CapturingLogger(verbose=verbose)
        self.store = get_store()
        self.trigger: str = DeploymentTrigger.CLI.value

        # Managers are built on first use: detection instantiates every
        # registered deployer just to ask "is this yours?".
        self._source_manager: SourceManager | None = None
        self._service_manager: ServiceManager | None = None
        self._cert_manager: CertManager | None = None

        # Helpers
        self._pm_helper = PackageManagerHelper(logger=self.logger, runner=self.runner)
        self._path_resolver = PathResolver(logger=self.logger)
        self._workspace_helper = WorkspaceHelper(logger=self.logger)
        self._turbo_helper = TurboHelper(logger=self.logger)
        self._prisma_helper: PrismaHelper | None = None

        # Deployment configuration. Empty rather than None until configure()
        # runs: every value here is handed to a manager that requires one.
        self.domain: str = ""
        self.source: str = ""
        self.app_path: Path = Path()
        self.app_name: str = ""
        self.webserver: str = "nginx"
        self.ssl: bool = True
        self.branch: str | None = None
        self.env_vars: dict[str, str] = {}

        # Workspace configuration
        self.workspaces: list[MonorepoWorkspace] = []
        self.subdomain_overrides: dict[str, str] = {}
        self.workspace_filter: list[str] | None = None

        #: Which part of a deployment each variable given at creation is for (``build`` or
        #: ``runtime``; the rest are for both); see ``configure``.
        self._env_audience: dict[str, str] = {}
        #: The variables of this deployment (references, audiences, what the build is given),
        #: the one implementation every type of application shares; built on first use.
        self._deployment_variables: DeploymentVariables | None = None

        # Database configuration
        self.databases: dict[str, DatabaseConfig] = {}
        self.skip_database: bool = False
        self.replace_existing: bool = False

        # Package manager
        self.package_manager: str = "pnpm"

        # Rollback tracking
        self._created_services: list[str] = []
        self._created_sites: list[str] = []
        self._is_new_deployment: bool = True

        # Set by lifecycle.update_app: the commit the tree was on before the
        # pull, which only the caller that pulled can know. A failed update
        # checks it out and rebuilds it.
        self.previous_commit: str | None = None
        # The commit and branch of the attempt, kept when a failed update
        # puts the previous commit back, so its history row names what failed.
        self._attempted_git: tuple[str | None, str | None] | None = None

        # The build sandbox, decided on the first command of a deployment
        # (see _execution). False: not decided yet; None: builds as root.
        self._sandbox_forced = False
        self._sandbox_regime: SandboxState | bool | None = False
        self._sandbox_cache: Path | None = None
        # A trial build's scratch tree; the application directory otherwise.
        self._build_root: Path | None = None

        # Deploy hooks (3.2): what this deployment's hooks are and did.
        self.deploy_hooks = DeploymentHooks()

        # The release layout (B-16): where a build happens and how it is switched in when the
        # application was moved onto releases. Does nothing for one that is in place.
        self._release = MonorepoReleases(self)

    @property
    def runner(self) -> CommandRunner:
        """The command runner this deployer executes through."""
        return self._runner if self._runner is not None else get_runner()

    @property
    def build_path(self) -> Path:
        """The tree installs and builds run in: the application's, or a trial's scratch copy."""
        return self._build_root if self._build_root is not None else self.app_path

    @property
    def releases(self) -> ReleaseManager:
        """The application's releases, when it is on the release layout."""
        return self._release.manager

    def adopt_release(self, staged: StagedRelease) -> None:
        """
        Build this release instead of staging a new one: a deployment of one commit.

        Args:
            staged: The release, exported and not yet built.
        """
        self._release.adopt(staged)

    @property
    def source_manager(self) -> SourceManager:
        """The manager that fetches source code."""
        if self._source_manager is None:
            self._source_manager = SourceManager(
                verbose=self.verbose, runner=self._runner, fs=self._fs, domain=self.domain or None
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

    @property
    def service_manager(self) -> ServiceManager:
        """The manager that writes and drives systemd units."""
        if self._service_manager is None:
            self._service_manager = ServiceManager(verbose=self.verbose)
        return self._service_manager

    @service_manager.setter
    def service_manager(self, manager: ServiceManager) -> None:
        """
        Replace the service manager.

        Args:
            manager: The manager to use instead of the default.
        """
        self._service_manager = manager

    @property
    def cert_manager(self) -> CertManager:
        """The manager that obtains certificates."""
        if self._cert_manager is None:
            self._cert_manager = CertManager(verbose=self.verbose)
        return self._cert_manager

    @cert_manager.setter
    def cert_manager(self, manager: CertManager) -> None:
        """
        Replace the certificate manager.

        Args:
            manager: The manager to use instead of the default.
        """
        self._cert_manager = manager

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
        trigger: str = DeploymentTrigger.CLI.value,
        **options: Any,
    ) -> None:
        """
        Configure the deployer.

        Args:
            domain: Target domain (e.g., example.com).
            source: Source URL or path.
            port: Base port. Workspaces are assigned consecutive ports from it.
            webserver: Web server to use (nginx/apache).
            ssl: Enable SSL.
            branch: Git branch.
            env_vars: Global environment variables.
            app_path: Custom application path.
            package_manager: Ignored; a turbo/pnpm workspace uses pnpm.
            include_www: Ignored; workspaces are served on their own subdomains.
            trigger: What initiated this deployment, recorded in the history.
            **options: ``subdomain_overrides`` maps workspace names to
                subdomains, ``workspace_filter`` limits which workspaces deploy,
                ``skip_database`` disables provisioning, ``job_id`` is the
                background job driving this deployment, when there is one,
                ``env_audience`` says which variables only the build or only the
                workspaces are given, and ``replace_existing`` deploys into a
                directory that already holds files (``noust create --force``).

        Raises:
            DeploymentError: When ``webserver`` is ``apache``, which this
                deployer cannot configure yet.
        """
        if webserver == "apache":
            raise DeploymentError(
                "Monorepo applications cannot be served through Apache yet",
                details="Apache site configuration for a monorepo is not implemented: "
                "each workspace needs its own reverse-proxied subdomain, which only the "
                "nginx path builds today. Deploy with --webserver nginx (the default), "
                "or configure Apache by hand outside Noust.",
            )

        self.domain = domain
        if self._source_manager is not None:
            self._source_manager.domain = domain
        self.source = source
        self.trigger = trigger
        self.job_id = options.get("job_id")
        self.base_port = port or self.DEFAULT_BASE_PORT
        self.webserver = webserver
        self.ssl = ssl
        self.branch = branch
        self.env_vars = env_vars or {}
        self._env_audience = dict(options.get("env_audience") or {})
        # Built again for this application: the domain and the audience just changed.
        self._deployment_variables = None
        self.subdomain_overrides = options.get("subdomain_overrides") or {}
        self.workspace_filter = options.get("workspace_filter")
        self.skip_database = bool(options.get("skip_database", False))
        self.replace_existing = bool(options.get("replace_existing", False))
        self.deploy_target = None

        # Set app name and path
        self.app_name = domain_to_app_name(domain)
        self.app_path = app_path or (self.config.apps_directory / self.app_name)

    def detect(self, path: Path) -> bool:
        """
        Detect if path contains a Turborepo/pnpm monorepo.

        Requires turbo.json AND workspace configuration AND at least 2
        deployable applications in apps/ to distinguish from single apps
        that use Turborepo for build caching.

        Args:
            path: Path to check.

        Returns:
            True if this deployer can handle the project.
        """
        # Must have turbo.json (primary monorepo build tool)
        if not (path / "turbo.json").exists():
            return False

        # Must have workspace configuration
        has_workspace_config = (path / "pnpm-workspace.yaml").exists()
        if not has_workspace_config:
            package_json = path / "package.json"
            if package_json.exists():
                try:
                    with open(package_json) as f:
                        pkg = json.load(f)
                        has_workspace_config = "workspaces" in pkg
                except (json.JSONDecodeError, OSError):
                    pass

        if not has_workspace_config:
            return False

        # Must have multiple deployable apps in apps/ directory
        apps_dir = path / "apps"
        if not apps_dir.is_dir():
            return False

        app_count = sum(
            1 for d in apps_dir.iterdir() if d.is_dir() and (d / "package.json").exists()
        )

        return app_count >= 2

    def _run(
        self,
        command: Sequence[str],
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: int = COMMAND_TIMEOUT,
        *,
        stream: bool = False,
        phase: BuildPhase = BuildPhase.BUILD,
    ) -> CommandResult:
        """
        Execute a command inside the monorepo, where its phase says it runs.

        The monorepo's chokepoint for the code a deployment runs from the
        repository (rule 4), with BaseDeployer's policy: an install or a build
        of a monorepo in the sandbox runs in it; a migration runs as the
        application; anything else as this process, with its environment.

        Args:
            command: Program and arguments.
            cwd: Working directory. Defaults to the tree being built.
            env: Extra environment, merged over the configured env_vars.
            timeout: Deadline in seconds.
            stream: Report output line by line while it runs, for installs and
                builds that would otherwise look frozen for minutes.
            phase: What the command does: ``install``, ``build`` (the
                default) or ``release`` for a migration.

        Returns:
            The command outcome.

        Raises:
            BuildError: The monorepo builds in the sandbox and the sandbox does
                not hold on this server; it never falls back to root.
        """
        self.logger.substep(f"Running: {' '.join(command)}")

        # Beyond the variables of the deployment: what only the build is given and what Noust
        # says about the deployment, less what only the running workspaces are given.
        building = phase in (BuildPhase.INSTALL, BuildPhase.BUILD)
        built = self._variables.build_environment() if building and self.domain else None
        run_env = {**(dict(built.extra) if built else {}), **self.env_vars}
        for name in built.hidden if built else ():
            run_env.pop(name, None)
        if env:
            run_env.update(env)

        sandbox = self._execution(phase)
        if sandbox is not None and phase is BuildPhase.RELEASE and cwd is not None:
            # A deploy hook's workdir: the release spec names the tree's root,
            # and a spec's working directory wins over the call's.
            sandbox = replace(sandbox, working_dir=cwd)
        options: dict[str, Any] = {}
        if sandbox is not None:
            options["sandbox"] = sandbox
            if phase is not BuildPhase.RELEASE and isinstance(self._sandbox_regime, SandboxState):
                run_env = build_sandbox.command_environment(
                    self._sandbox_regime,
                    phase,
                    configured=run_env,
                    given=env,
                    cache=self._sandbox_cache or build_sandbox.cache_dir_for(self.app_name),
                )
            options["sandbox"] = build_sandbox.install_environment(sandbox, phase, run_env)
            if built is not None and built.hidden:
                # The .env the unit hands in also holds them; take them out of what the
                # command sees.
                options["sandbox"] = replace(
                    options["sandbox"],
                    unset_env=(*options["sandbox"].unset_env, *built.hidden),
                )
        # Outside the sandbox the command inherits this process's environment,
        # as before 3.1 (see BaseDeployer._run).

        # What a repository's code runs (install, build) is what an operator cancels a
        # deployment to stop; a migration is never killed halfway.
        interrupt: contextlib.AbstractContextManager[None] = (
            cancellation.interruptible(f"running the {phase.value}")
            if building
            else contextlib.nullcontext()
        )
        with interrupt:
            if stream:
                return self.runner.stream(
                    command,
                    on_line=self.logger.output,
                    cwd=cwd or self.build_path,
                    env=run_env or None,
                    timeout=timeout,
                    **options,
                )
            result = self.runner.run(
                command,
                cwd=cwd or self.build_path,
                env=run_env or None,
                timeout=timeout,
                **options,
            )
        # Printed only with --verbose, captured into the deployment log always.
        self.logger.command_output(result.stdout, result.stderr)
        return result

    def _execution(self, phase: BuildPhase) -> SandboxSpec | None:
        """
        Return the sandbox a command of this phase runs in.

        The first sandboxed command of a deployment creates the build account
        and proves the sandbox holds (failing closed when it does not), makes
        the application's cache, and hands the tree to the account that builds
        it: the units' own, since a monorepo builds in the tree they run from.

        Args:
            phase: The command's phase.

        Returns:
            The spec, or None to run as this process.

        Raises:
            BuildError: The sandbox does not hold here.
        """
        if phase is BuildPhase.PRIVILEGED:
            return None
        if self._sandbox_regime is False:
            self._sandbox_regime = build_sandbox.decide_regime(
                self.domain, store=self.store, logger=self.logger, forced=self._sandbox_forced
            )
        state = self._sandbox_regime
        if not isinstance(state, SandboxState):
            return None
        user, group = self._service_account()
        # On releases the new release is built by the build account, whose release the units do
        # not use yet; in place the units run from the tree being built, so their own account.
        released = self._release.enabled()
        builder, builder_group = (
            (build_sandbox.BUILD_USER, build_sandbox.BUILD_GROUP) if released else (user, group)
        )
        if self._sandbox_cache is None:
            build_sandbox.require_working_sandbox(self.runner, self.domain, self.fs, self.logger)
            self._sandbox_cache = build_sandbox.ensure_cache_dir(
                self.app_name, user=builder, group=builder_group, runner=self.runner, fs=self.fs
            )
            hand_over_tree(
                self.build_path,
                user=builder,
                group=builder_group,
                runner=self.runner,
                fs=self.fs,
                logger=self.logger,
                env_files=self._env_files(self.build_path),
            )
        root_env = self.app_path / SHARED_DIR / ".env" if released else self.app_path / ".env"
        # systemd reads EnvironmentFile= as root, outside the sandbox: a
        # committed link would feed it another application's secrets.
        env_file = root_env if root_env.is_file() and not root_env.is_symlink() else None
        if phase is BuildPhase.RELEASE:
            return build_sandbox.release_spec(
                app_name=self.app_name,
                user=user,
                group=group,
                build_path=self.build_path,
                env_file=env_file,
            )
        return build_sandbox.build_spec(
            app=self.store.get_app(self.domain),
            app_name=self.app_name,
            phase=phase,
            state=state,
            user=builder,
            group=builder_group,
            build_path=self.build_path,
            apps_dir=self.config.apps_directory,
            cache=self._sandbox_cache,
            env_file=env_file,
            shared=self.app_path / SHARED_DIR if released else None,
            tasks_max=build_sandbox.BUILD_TASKS_MAX,
        )

    def sandbox_trial(self, staged: "StagedRelease") -> None:
        """
        Install and build a tree in the sandbox, activating and recording nothing.

        What ``noust app sandbox test`` runs for a monorepo: the current commit,
        exported to a scratch directory, built the way an enabled sandbox would
        build it. Migrations are left alone: a trial must not touch the data.

        Args:
            staged: The exported tree.

        Raises:
            NoustError: The install or the build failed, with its output.
        """
        self._build_root = staged.path
        self._sandbox_forced = True
        self._sandbox_regime = False
        self._sandbox_cache = None
        if not self.workspaces:
            try:
                self._discover_workspaces()
            except DeploymentError as e:
                # Only the build timeout estimate depends on the count.
                self.logger.debug(f"Could not enumerate workspaces: {e}")
        self._install_dependencies()
        self._run_prisma_migrations(migrate=False)
        self._build_all()

    def _service_account(self) -> tuple[str, str]:
        """
        Name the account this monorepo's units run as, which its files go to.

        Returns:
            Its own account when it has one (a monorepo created from 4.0), the
            configured service account otherwise: the one answer to "as whom"
            every other application type asks too
            (:func:`noust.managers.app_identity.service_account`).
        """
        return app_identity.service_account(self.store.get_app(self.domain), self.config)

    def _generate_password(self, length: int = 32) -> str:
        """Generate a secure random password."""
        alphabet = string.ascii_letters + string.digits
        return "".join(secrets.choice(alphabet) for _ in range(length))

    def deploy(self) -> bool:
        """
        Deploy the monorepo with all workspaces.

        Returns:
            True if deployment was successful.

        Raises:
            DeploymentError: A step failed, or the application directory
                already holds files and replacing them was not asked for.
            AppBusyError: Another operation is running on the application.
        """
        require_server_role("native_deploy")
        with app_lock(self.domain, "deploy"), claim_name(self.domain, store=self.store):
            return self._deploy()

    def _deploy(self) -> bool:
        """
        Deploy the monorepo, holding the application's lock.

        Returns:
            True if deployment was successful.
        """
        total_steps = 11

        # Track if this is a new deployment (for rollback)
        existing = self.store.get_app(self.domain)
        require_not_released(existing, self.domain)
        self._is_new_deployment = not existing
        if self.deploy_target is None:
            # Before the fetch, which empties a directory it is not updating,
            # and the rollback, which deletes the one it deployed into.
            self.deploy_target = claim_deploy_target(
                self.app_path,
                domain=self.domain,
                existing=existing,
                replace=self.replace_existing,
            )

        # Pre-flight checks
        self.logger.debug("Running pre-flight validation...")
        self._pre_flight_check()

        # Register app in store
        app = self._register_app_in_store(AppStatus.DEPLOYING.value)
        if self._is_new_deployment:
            # Created from 3.1: it builds in the sandbox from its first build.
            # The row goes with the application's if this deployment is undone.
            build_sandbox.adopt_new_app(self.domain, preview=False, store=self.store)
        # Created from 4.0: it runs as an account of its own, one for all its
        # workspaces, made before anything is handed to it. One from before
        # keeps the shared account until `noust app identity migrate`.
        app_identity.adopt_new_app(
            self.domain,
            app_name=self.app_name,
            app_type="monorepo",
            is_static=False,
            runner=self.runner,
            store=self.store,
            new=self._is_new_deployment,
        )
        if self._is_new_deployment:
            # Created from 4.0: every workspace's unit is written hardened from the first
            # deployment (a read-only filesystem but for the application's own directory, no
            # capability); each unit asks for the directives when it is made. One from before
            # is hardened by `noust app hardening`, never by a redeploy.
            unit_hardening.adopt_new_app(self.domain, store=self.store)

        self.deploy_hooks = DeploymentHooks()
        recorder = self._recorder()
        try:
            with recording(recorder, git_branch=self.branch):
                try:
                    result = self._deploy_steps(app, total_steps)
                except DeploymentError as exc:
                    self.deploy_hooks.say_schema_changed(exc)
                    raise
        finally:
            self.deploy_hooks.record(
                self.store, recorder.deployment_id, self.logger, domain=self.domain
            )
        self.last_deployment_id = recorder.deployment_id
        return result

    def _deploy_steps(self, app: App, total_steps: int) -> bool:
        """
        Run the deployment steps, undoing a new deployment that fails.

        Args:
            app: The application row, updated with the outcome.
            total_steps: How many steps are reported.

        Returns:
            True if deployment was successful.
        """
        from noust.core.exceptions import CertificateError

        ssl_obtained = False
        try:
            # Step 1: Fetch source
            self.logger.step(1, total_steps, "Fetching source code", Icons.DOWNLOAD)
            self._fetch_source()
            note_source()

            # Step 2: Discover workspaces
            self.logger.step(2, total_steps, "Discovering workspaces", Icons.SEARCH)
            self._discover_workspaces()
            self._keep_ports_free()

            # Step 3: Provision databases
            self.logger.step(3, total_steps, "Provisioning databases", Icons.DATABASE)
            if self.skip_database:
                self.logger.substep("Database provisioning skipped")
            else:
                self._provision_databases()

            # Step 4: Configure environment
            self.logger.step(4, total_steps, "Configuring environment", Icons.GEAR)
            self._configure_environment()

            # Step 5: Install dependencies
            self.logger.step(5, total_steps, "Installing dependencies", Icons.PACKAGE)
            self._install_dependencies()

            # Step 6: Prisma migrations
            self.logger.step(6, total_steps, "Running database migrations", Icons.DATABASE)
            self._run_prisma_migrations()

            # Step 7: Build
            self.logger.step(7, total_steps, "Building applications", Icons.BUILD)
            self._build_all()

            # After the build too: one that runs as root (a monorepo from
            # before 3.1) leaves its output root's, unwritable by the units.
            self._set_permissions()
            self._run_pre_deploy_hooks()

            # Step 8: Create sites (without SSL initially)
            self.logger.step(8, total_steps, "Creating site configurations", Icons.GLOBE)
            self._create_sites(with_ssl=False)

            # Step 9: SSL certificate
            if self.ssl:
                self.logger.step(9, total_steps, "Obtaining SSL certificate", Icons.LOCK)
                try:
                    self._obtain_certificate()
                    ssl_obtained = True
                    self.logger.substep("Updating site configurations with SSL")
                    self._create_sites(with_ssl=True)
                except (CertificateError, NoustError) as e:
                    # No certificate still leaves every workspace reachable over
                    # HTTP; that is not worth throwing the build away for.
                    self.logger.warning(f"SSL certificate failed: {e}")
                    self.logger.warning("Continuing deployment without SSL...")
            else:
                self.logger.step(9, total_steps, "Skipping SSL certificate", Icons.LOCK)

            # Step 10: Create services
            self.logger.step(10, total_steps, "Creating systemd services", Icons.GEAR)
            self._create_services()

            # Step 11: Start and verify
            self.logger.step(11, total_steps, "Starting applications", Icons.ROCKET)
            self._start_and_verify()
            self._run_post_deploy_hooks()

            # Update app status
            app.status = AppStatus.RUNNING.value
            app.ssl_enabled = ssl_obtained
            app.deployed_at = datetime.now().isoformat()
            self.store.update_app(app)

            # Show summary
            self._show_deployment_summary(ssl_obtained)

            return True

        except Exception as e:
            # Update app status to failed
            app.status = AppStatus.FAILED.value
            self.store.update_app(app)
            self.logger.error(f"Deployment failed: {e}")

            # Rollback partial deployment for new apps
            if self._is_new_deployment:
                self.logger.warning("Rolling back partial deployment...")
                try:
                    self._rollback()
                    self.logger.info("Rollback completed successfully")
                # Rollback is the last line of defence; whatever it hits, the
                # original failure is what the caller must see.
                except Exception as rollback_error:
                    self.logger.warning(f"Rollback error: {rollback_error}")
                    self.logger.warning("Rollback had some errors. Manual cleanup may be needed.")

            raise

    def update(self, on_step: StepReporter | None = None) -> UpdateResult:
        """
        Rebuild every workspace of a monorepo that is already deployed.

        The CLI used to do this itself: it built a deployer, assigned
        ``app_path``, ``app_name``, ``domain`` and ``package_manager`` by hand
        and then called four private methods in order. That made the update a
        second pipeline that no test could reach and that drifted from
        :meth:`deploy` every time either side changed.

        For a registered application, every unit it records is then
        restarted and probed behind the health gate, inside this update's
        history row, so a workspace that does not answer fails the update it
        belongs to (see the module's docstring for how it goes back). An
        application with no row leaves restarting to the caller, and says so
        with ``restarted=None``.

        Args:
            on_step: Called as each step begins.

        Returns:
            What was done, for the caller to present.

        Raises:
            DeploymentError: When the deployer was not configured, when
                dependency installation fails, or when a workspace did not
                pass the health gate; by then the previous commit has been
                put back if there was one, and the message says whether it
                answers.
            BuildError: When the build fails.
        """
        if not self.app_path or self.app_path == Path():
            raise DeploymentError(
                "Deployer was not configured",
                details="Call configure(domain=..., source=...) before update().",
            )

        self.deploy_hooks = DeploymentHooks()
        report = on_step or (lambda _message: None)
        released = self._release.enabled()
        if released and self._rehearsing():
            self.logger.info(
                f"Would build a new release of {self.domain}, switch every workspace to it "
                "behind the health check, and keep the one that serves to go back to"
            )
            return UpdateResult(
                package_manager=self.package_manager,
                prisma_updated=False,
                is_static=False,
                start_command="",
                restarted=(),
            )
        recorder = self._recorder()
        try:
            with recording(
                recorder,
                git_branch=self.branch,
                on_failure=(lambda _exc: self._release.abandon()) if released else None,
            ):
                try:
                    result = (
                        self._release.update(report) if released else self._update_steps(report)
                    )
                except DeploymentError as exc:
                    self.deploy_hooks.say_schema_changed(exc)
                    raise
                self._run_post_deploy_hooks(report)
        finally:
            self.deploy_hooks.record(
                self.store, recorder.deployment_id, self.logger, domain=self.domain
            )
        self.last_deployment_id = recorder.deployment_id
        state = self.deploy_hooks
        return replace(
            result,
            hooks=tuple(state.runs),
            schema_changed=state.schema_changed,
            warnings=tuple(state.warnings),
        )

    def _update_steps(self, report: StepReporter) -> UpdateResult:
        """
        Rebuild every workspace in place.

        Args:
            report: Called as each step begins.

        Returns:
            What was done.
        """
        if not self.workspaces:
            report("Discovering workspaces")
            try:
                self._discover_workspaces()
            except (DeploymentError, DomainConflictError) as e:
                # Only the build timeout estimate depends on the count, so a
                # layout this cannot read must not block a rebuild; nor must a
                # name, because an update makes no unit.
                self.logger.debug(f"Could not enumerate workspaces: {e}")

        # A shared variable that changed or a secret that was rotated reaches the workspaces
        # now, before anything is built; each is told its commit.
        self._variables.refresh()
        self._write_workspace_facts()

        report("Installing dependencies")
        self._install_dependencies()

        report("Running database migrations")
        prisma_updated = self._run_prisma_migrations()

        report("Building applications")
        self._build_all()
        self._set_permissions()
        self._run_pre_deploy_hooks(report)

        units = self._units()
        restarted: tuple[str, ...] | None = None
        if units is not None:
            report("Restarting workspaces")
            outcome = self._restart_and_probe(units)
            if not outcome.healthy:
                report("Putting the previous commit back")
                raise self._go_back(units, outcome.evidence)
            restarted = outcome.restarted

        return UpdateResult(
            package_manager=self.package_manager,
            prisma_updated=prisma_updated,
            # Every workspace of a monorepo runs as its own unit; there is
            # nothing static about it.
            is_static=False,
            start_command="",
            restarted=restarted,
        )

    def _units(self) -> list[Service] | None:
        """
        List the units the application's workspaces run as.

        Returns:
            The units the store records for it, by name, or None when the
            application has no row, which leaves restarting to the caller.
        """
        app = self.store.get_app(self.domain)
        if app is None or app.id is None:
            return None
        units = sorted(
            (s for s in self.store.list_services() if s.app_id == app.id), key=lambda s: s.name
        )
        if not units:
            self.logger.warning(
                f"No units are recorded for {self.domain}; redeploy it to create them"
            )
        return units

    def _rehearsing(self) -> bool:
        """
        Report whether this is a ``--dry-run``, where nothing was restarted to probe.

        Returns:
            True under a rehearsing filesystem.
        """
        return isinstance(self.fs, DryRunFileSystem)

    def _gates(self, units: Sequence[Service]) -> WorkspaceGates:
        """
        Build the gate every workspace's unit must pass.

        Args:
            units: The units.

        Returns:
            The gates, probing each unit's own port with the application's health check. The
            probe is looked up here, at call time, so it is the one this module holds.
        """
        return WorkspaceGates(
            units,
            check=HealthCheck.for_app(self.store.get_app(self.domain)),
            services=self.service_manager,
            logger=self.logger,
            probe=wait_until_healthy,
            rehearsing=self._rehearsing(),
        )

    def _restart_and_probe(self, units: Sequence[Service]) -> WorkspaceRestart:
        """
        Restart every unit, then probe each one.

        All of them are restarted before any is probed, so the stretch in
        which some workspaces run the new build and others the old one is as
        short as it can be. A unit with a port is probed over HTTP with the
        application's health check; one without (a worker) has to be running.

        Args:
            units: The units.

        Returns:
            What was restarted, and whether every unit passed.
        """
        return self._gates(units).outcome()

    def _go_back(self, units: Sequence[Service], evidence: str) -> DeploymentError:
        """
        Put the previous commit back after a workspace failed the gate.

        The tree is checked out at the commit it was on before the update,
        installed and built again (Prisma's client is generated, but no
        migration runs: a migration cannot be undone, and the old tree's are
        already applied), and every unit restarted and probed. Nothing is
        restarted on a tree whose rebuild failed.

        Args:
            units: The application's units.
            evidence: What the gate saw.

        Returns:
            The error to raise, which says whether the previous commit is
            back and answering.
        """
        attempted = f"The update of {self.domain} did not pass its health check"
        self.logger.warning(attempted)
        if not self.previous_commit:
            return DeploymentError(
                f"{attempted}; the tree is not a git checkout, so there was no commit to go "
                "back to",
                details=f"{evidence}\n\nThe workspaces are running the new build. Restore "
                f"the backup taken before the update with: noust rollback {self.domain}",
            )

        previous = self.previous_commit[:7]
        self._attempted_git = self._git_info()()
        self.logger.substep(f"Going back to commit {previous}")
        try:
            self.source_manager.checkout_commit(self.app_path, self.previous_commit)
            self._install_dependencies()
            self._run_prisma_migrations(migrate=False)
            self._build_all()
            self._set_permissions()
        except NoustError as exc:
            return DeploymentError(
                f"{attempted}; commit {previous} could not be put back",
                details=f"{evidence}\n\nPutting commit {previous} back failed, and nothing "
                f"was restarted on the half-built tree:\n{exc}",
            )

        again = self._restart_and_probe(units)
        if again.healthy:
            return RolledBackError(
                f"{attempted}; commit {previous} is serving again", details=evidence
            )
        return DeploymentError(
            f"{attempted}; commit {previous} was rebuilt and restarted but is not answering either",
            details=f"{evidence}\n\nAfter going back:\n{again.evidence}",
        )

    def _pre_flight_check(self) -> None:
        """Perform pre-deployment validation."""
        issues = []

        # Check pnpm is installed
        if not self.runner.exists("pnpm"):
            issues.append("pnpm is not installed. Install it with: npm install -g pnpm")

        # Check git for git sources
        if self.source and (
            is_ssh_url(self.source)
            or self.source.startswith("https://")
            or self.source.endswith(".git")
        ):
            if not self.runner.exists("git"):
                issues.append("git is not installed")
            else:
                issues.extend(repository_unreachable(self.runner, self.source, self.domain or None))

        # Check disk space
        apps_dir = self.config.apps_directory
        if apps_dir.exists():
            usage = shutil.disk_usage(apps_dir)
            free_gb = usage.free / (1024**3)
            if free_gb < 2:
                issues.append(f"Low disk space: {free_gb:.1f}GB free (recommend 2GB+)")

        if issues:
            raise DeploymentError(
                "Pre-flight checks failed", details="\n".join(f"  - {issue}" for issue in issues)
            )

    def _fetch_source(self) -> None:
        """
        Fetch source code from repository or local path, never emptying a directory with files.

        Raises:
            DeploymentError: The directory held files (``--force``) and is not
                a git checkout.
        """
        if self.deploy_target is not None and self.deploy_target.had_files:
            fetch_into_target(
                self.deploy_target,
                self.source_manager,
                self.source,
                branch=self.branch,
                domain=self.domain,
                logger=self.logger,
            )
            return
        self.source_manager.fetch(
            source=self.source,
            destination=self.app_path,
            branch=self.branch,
            force=not self._is_new_deployment,
        )

    def _discover_workspaces(self) -> None:
        """
        Discover and analyze workspace apps.

        Raises:
            DeploymentError: There is none that can be deployed.
            ValidationError: The unit of a new one would be one of Noust's or of the system's.
            DomainConflictError: The unit of a new one is another application's.
        """
        self.workspaces = self._workspace_helper.analyze_all_workspaces(
            self.build_path,
            subdomain_overrides=self.subdomain_overrides,
        )

        # Filter workspaces if specified
        if self.workspace_filter:
            self.workspaces = [ws for ws in self.workspaces if ws.name in self.workspace_filter]

        if not self.workspaces:
            raise DeploymentError(
                "No deployable workspaces found",
                details="Check that apps/ directory contains valid applications",
            )

        app = self.store.get_app(self.domain)
        for ws in self.workspaces:
            unit = f"{self.app_name}-{ws.name}"
            row = self.store.get_service(unit)
            if row is None or row.app_id not in (None, app.id if app else None):
                require_new_unit(self.domain, unit, store=self.store)
            self.logger.substep(
                f"{ws.name} ({ws.app_type}) -> {ws.subdomain}.{self.domain}:{ws.port}"
            )

    def _keep_ports_free(self) -> None:
        """
        Move a workspace off a port another application owns or something already listens on.

        A workspace's port is the one its ``package.json`` names or a default (3000 and up by
        position), which knew nothing of the other applications of the server: the first real
        deployment beside a Spring Boot application on 3001 got a unit that could never bind, and a
        warning that it "may not be running correctly". A workspace that has a port keeps it: a
        redeploy must not take it away. One that is new, or names another port than it had, is moved
        like those of a new deployment, because its site goes to that port.

        Raises:
            DeploymentError: There is no free port left to give a workspace.
        """
        taken = claimed_ports(self.store, self.runner)
        claimed: set[int] = set()
        app = self.store.get_app(self.domain)
        units = {
            row.name: row.port
            for row in self.store.list_services()
            if app is not None and row.app_id == app.id
        }
        if not self._is_new_deployment and not units:
            # One whose units were never recorded: what listens may be itself.
            return
        for workspace in self.workspaces:
            unit = f"{self.app_name}-{workspace.name}"
            had = units.get(unit)
            if unit in units and had in (None, workspace.port):
                claimed.add(workspace.port)
                continue
            if (
                workspace.port in taken
                or workspace.port in claimed
                or not is_port_available(workspace.port)
            ):
                moved = (
                    had
                    if had and had not in claimed
                    else find_available_port(start=self.base_port, exclude=taken | claimed)
                )
                if moved is None:
                    raise DeploymentError(
                        f"There is no free port for the {workspace.name} workspace",
                        details=f"{workspace.port} is taken and the search from {self.base_port} "
                        "found none.",
                    )
                self.logger.substep(
                    f"{workspace.name}: port {workspace.port} is in use, using {moved}"
                )
                workspace.port = moved
            claimed.add(workspace.port)

    def _detect_database_requirements(self) -> dict[str, DatabaseConfig]:
        """Detect required databases from project configuration."""
        databases = {}

        # Check docker-compose.yml
        compose_file = self.app_path / "docker-compose.yml"
        if compose_file.exists():
            try:
                import yaml

                with open(compose_file) as f:
                    compose = load_compose(f)

                services = compose.get("services", {})
                for svc_config in services.values():
                    image = svc_config.get("image", "")

                    if "postgres" in image.lower():
                        # Extract default values from environment
                        env = svc_config.get("environment", {})
                        if isinstance(env, list):
                            env = dict(e.split("=", 1) for e in env if "=" in e)

                        databases["postgresql"] = DatabaseConfig(
                            engine="postgresql",
                            name=env.get("POSTGRES_DB", f"{self.app_name}_db"),
                            user=env.get("POSTGRES_USER", f"{self.app_name}_user"),
                            password=self._generate_password(),
                            port=5432,
                        )

                    elif "redis" in image.lower():
                        databases["redis"] = DatabaseConfig(
                            engine="redis",
                            name="",
                            port=6379,
                            db_number=0,
                        )

            except ImportError:
                self.logger.debug("PyYAML not available, skipping docker-compose parsing")
            except (yaml.YAMLError, OSError, AttributeError) as e:
                self.logger.debug(f"Error parsing docker-compose.yml: {e}")

        # Check for Prisma (indicates PostgreSQL needed)
        prisma_schema = self.app_path / "packages" / "database" / "prisma" / "schema.prisma"
        if prisma_schema.exists() and "postgresql" not in databases:
            try:
                content = prisma_schema.read_text()
                if 'provider = "postgresql"' in content:
                    databases["postgresql"] = DatabaseConfig(
                        engine="postgresql",
                        name=f"{self.app_name}_db",
                        user=f"{self.app_name}_user",
                        password=self._generate_password(),
                        port=5432,
                    )
            except OSError as e:
                self.logger.debug(f"Error reading Prisma schema: {e}")

        return databases

    def _provision_databases(self) -> None:
        """Provision required databases."""
        self.databases = self._detect_database_requirements()

        if not self.databases:
            self.logger.substep("No databases detected")
            return

        for db_type, db_config in list(self.databases.items()):
            try:
                if db_type == "postgresql":
                    self._provision_postgresql(db_config)
                elif db_type == "redis":
                    self._provision_redis(db_config)
            except NoustError as e:
                # Its credentials are detection-time guesses, so writing a URL
                # from them gives the application one that cannot authenticate.
                del self.databases[db_type]
                variable = _DATABASE_URL_VARIABLES.get(db_type, "the database URL")
                self.logger.warning(f"Database provisioning failed for {db_type}: {e.message}")
                if e.details:
                    self.logger.warning(e.details)
                self.logger.warning(
                    f"{variable} was not written: the workspaces start without it. "
                    "Fix the cause above and redeploy."
                )

    def _provision_postgresql(self, db_config: DatabaseConfig) -> None:
        """
        Provision the PostgreSQL database and user this monorepo needs.

        Delegates to the shared :func:`provision_database` helper, which is
        idempotent (a retry after a failed deploy reuses what the first
        attempt made) and ownership-checked (it refuses a database another
        application already owns). ``createdb`` is requested because Prisma
        needs it to create its shadow database during migrations.

        Args:
            db_config: The name and user this monorepo's detection chose.
                Updated in place with the real password and port, so
                :meth:`_configure_environment` builds ``DATABASE_URL`` from
                credentials that actually match what was created - not the
                password generated at detection time, which is stale once an
                existing user's real password is reused instead.

        Raises:
            NoustError: Provisioning failed, or the name or the user the
                repository asks for is not this application's to use (another
                application's, or the server's own). The caller drops the
                database from :attr:`databases`, so no URL is written from
                the detection-time guess, and logs why.
        """
        credentials = provision_database(
            "postgresql",
            name=db_config.name,
            user=db_config.user,
            domain=self.domain,
            createdb=True,  # Prisma needs this for its shadow database.
            logger=self.logger,
        )
        db_config.password = credentials.password
        db_config.port = credentials.port

    def _provision_redis(self, db_config: DatabaseConfig) -> None:
        """Verify Redis is available."""
        try:
            from noust.managers.database import DatabaseRegistry

            manager = DatabaseRegistry.get("redis")
            if not manager:
                self.logger.warning("Redis manager not available")
                return

            if not manager.is_installed():
                self.logger.warning("Redis is not installed")
                return

            self.logger.substep("Redis verified")

        except ImportError:
            self.logger.debug("Database manager not available")

    def _configure_environment(self) -> None:
        """Configure environment variables for all workspaces.

        Uses EnvManager to discover variables from .env.example files,
        auto-generate secrets, and write .env files. Falls back to
        manual configuration for database URLs and workspace ports.
        """
        from noust.deployers.helpers import EnvManager

        env_manager = EnvManager(verbose=self.verbose)

        # What was given at creation is resolved first: a reference becomes its value and is
        # remembered as the text it came from, so every deploy resolves it again.
        refuse_reserved(self.env_vars)
        given, written_as = self._variables.expand(self.env_vars)
        self.env_vars = given

        # Build database URLs
        if "postgresql" in self.databases:
            db = self.databases["postgresql"]
            db_url = f"postgresql://{db.user}:{db.password}@{db.host}:{db.port}/{db.name}"
            self.env_vars["DATABASE_URL"] = db_url

        if "redis" in self.databases:
            db = self.databases["redis"]
            self.env_vars["REDIS_HOST"] = db.host
            self.env_vars["REDIS_PORT"] = str(db.port)
            self.env_vars["REDIS_URL"] = f"redis://{db.host}:{db.port}/{db.db_number}"

        # Global environment
        self.env_vars["NODE_ENV"] = "production"

        # Discover variables from .env.example files
        discovered = env_manager.discover(self.app_path)
        if discovered:
            self.logger.substep(f"Discovered {len(discovered)} env variables")
            # What Noust provides (DATABASE_URL, REDIS_*) is not asked for.
            auto_values = env_manager.prompt_non_interactive(discovered, self.env_vars)
            # CLI-provided and database env vars take precedence
            for key, val in self.env_vars.items():
                auto_values[key] = val
            self.env_vars.update(auto_values)

        # What only the build is given is in no file the workspaces load.
        build_only = {name for name, kind in self._env_audience.items() if kind == BUILD}
        runtime = {k: v for k, v in self.env_vars.items() if k not in build_only}

        # Create .env files for each workspace
        for ws in self.workspaces:
            ws_env = runtime.copy()
            ws_env["PORT"] = str(ws.port)
            ws_env.update(ws.env_vars)

            self._write_env_file(self._workspace_env_file(ws), ws_env)
            self.logger.substep(f"Created {ws.path}/.env.production")

        # The root .env is the application's: what `noust env` and the console show and edit
        # (a change to it reaches the workspaces' files), and what Prisma reads. The two
        # variables the units set themselves are not the operator's to edit there.
        root_env_file = self.app_path / ".env"
        shared = {k: v for k, v in runtime.items() if k not in ("PORT", "NODE_ENV")}
        if shared:
            self._write_env_file(root_env_file, shared)
        self._variables.remember(self.env_vars, written_as, names=set(given))
        self._variables.refresh()
        self._write_workspace_facts()

    @property
    def _variables(self) -> DeploymentVariables:
        """
        Returns:
            The variables of this deployment, the one implementation every type of application
            shares (:mod:`noust.deployers.helpers.deployment_variables`).
        """
        if self._deployment_variables is None:
            self._deployment_variables = DeploymentVariables(
                store=self.store,
                domain=self.domain,
                logger=self.logger,
                fs=lambda: self.fs,
                manager=lambda: EnvManager(verbose=self.verbose, fs=self.fs),
                row=lambda: self.store.get_app(self.domain) if self.domain else None,
                deployment=self._deployment,
                audience=self._env_audience,
            )
        return self._deployment_variables

    def _deployment(self, workspace: MonorepoWorkspace | None = None) -> Deployment:
        """
        Describe this deployment for the references and the variables Noust sets.

        Args:
            workspace: The workspace the facts are for: it answers on a name of its own, so its
                ``NOUST_URL`` is that one. None describes the application.

        Returns:
            Where the application (or the workspace) answers and what is being built.
        """
        commit, branch = self._git_info()()
        staged = self._release.staged
        return describe_deployment(
            self.store,
            f"{workspace.subdomain}.{self.domain}" if workspace is not None else self.domain,
            row=self.store.get_app(self.domain) if self.domain else None,
            ssl=self.ssl,
            branch=self.branch or branch,
            commit=commit,
            release=staged.id if staged is not None else None,
            port=workspace.port if workspace is not None else None,
        )

    def _write_workspace_facts(self) -> None:
        """
        Write what Noust says about the deployment beside each workspace, and make its unit load it.

        ``NOUST_URL`` and the rest go in a file of the workspace's directory in the tree being
        built: on releases that is the release itself, so going back to an earlier one gives the
        workspace that release's commit with no further step. Each workspace answers on a name
        of its own, and is told that one. A unit written before this loads the file from the
        next update on.
        """
        if self._rehearsing() or not self.domain:
            return
        manager = EnvManager(verbose=self.verbose, fs=self.fs)
        for workspace in self.workspaces:
            target = self.build_path / workspace.path / RELEASE_ENV_NAME
            if not workspace.path or escapes(target, self.build_path):
                self.logger.warning(f"{workspace.name}: its directory leaves the tree; not told")
                continue
            facts = self._deployment(workspace).environment()
            if facts and target.parent.is_dir():
                manager.write_env_file(target, facts)
        # A duck-typed service manager of a test implements what its test needs; a real one
        # always reads its units.
        app = self.store.get_app(self.domain)
        if getattr(self.service_manager, "read_unit", None) is None or app is None:
            return
        for unit in self.store.list_services():
            if unit.app_id != app.id or not unit.working_directory:
                continue
            try:
                if attach_release_env(self.service_manager, unit.name, unit.working_directory):
                    self.logger.substep(f"{unit.name} now loads what Noust says about each release")
            except NoustError as exc:
                self.logger.warning(f"The unit of {unit.name} is left as it is: {exc}")

    def _write_env_file(self, path: Path, env_vars: dict[str, str]) -> None:
        """
        Write environment variables to a file.

        The workspace units load these files with ``EnvironmentFile=``, so
        they are written by the one writer whose quoting systemd and dotenv
        read alike, owner-only, since they hold DATABASE_URL with the password
        this deployer generated. The variables are validated first: they
        include what ``--env-file`` or ``env_vars`` gave, and a newline in one
        would add another variable to the service's environment.

        Args:
            path: File to write.
            env_vars: Variables to record, one per line.

        Raises:
            EnvironmentValidationError: When a name or a value is unusable.
        """
        # The workspace directory is the repository's: one committed as a link
        # would carry this root-owned write of the database password wherever
        # it points.
        if escapes(path, self.app_path):
            raise SecurityError(
                f"Refusing to write {path}: a directory above it is a symbolic link "
                "that leads out of the application",
                details="Remove the link from the repository, or make it a real directory.",
            )
        EnvManager(fs=self.fs).write_env_file(path, validate_environment(env_vars))

    def _workspace_env_file(self, workspace: MonorepoWorkspace) -> Path:
        """
        Return the env file of one workspace, which its unit loads.

        Args:
            workspace: The workspace.

        Returns:
            ``<app>/<workspace>/.env.production``.
        """
        return self.app_path / workspace.path / ".env.production"

    def _install_dependencies(self) -> None:
        """Install dependencies using pnpm."""
        # Verify pnpm
        # Not negotiable: a turbo/pnpm workspace declares its internal
        # dependencies with pnpm's workspace protocol, which npm cannot
        # resolve at all.
        self.package_manager = self._pm_helper.verify("pnpm", negotiable=False)

        result = self._run(
            list(PNPM_INSTALL),
            timeout=600,
            phase=BuildPhase.INSTALL,
        )

        if not result.success:
            raise DeploymentError(
                "Failed to install dependencies", details=result.stderr or result.stdout
            )

    # Deploy hooks ----------------------------------------------------------

    def _hook_set(self) -> HookSet:
        """
        Read the hooks this deployment runs, once, from the monorepo's root.

        Returns:
            The operator's, the repository's ``noust.yaml``, or none.

        Raises:
            ValidationError: The document that applies is not valid.
        """
        return self.deploy_hooks.resolve(
            self.store.get_app(self.domain) if self.domain else None,
            self.build_path,
            self.store,
            app_type=self.APP_TYPE,
            serves=True,
        )

    def _hook_executor(self) -> CommandHookExecutor:
        """
        Run hooks where the monorepo's migrations run: the release phase, at its root.

        Returns:
            The executor.
        """
        return CommandHookExecutor(
            run=lambda argv, *, cwd, timeout: self._run(
                argv, cwd=cwd, timeout=timeout, phase=BuildPhase.RELEASE
            ),
            root=self.build_path,
            app_type=self.APP_TYPE,
        )

    def _run_pre_deploy_hooks(self, report: StepReporter | None = None) -> None:
        """
        Run the ``pre_deploy`` hooks, once built and before any unit restarts.

        Args:
            report: Called when there are hooks to run.

        Raises:
            HookFailedError: A hook failed; nothing was restarted.
        """
        if not self._hook_set().pre_deploy:
            return
        if report is not None:
            report("Running pre-deploy hooks")
        self.deploy_hooks.run_pre(self._hook_executor(), self.logger)

    def _run_post_deploy_hooks(self, report: StepReporter | None = None) -> None:
        """
        Run the ``post_deploy`` hooks once every workspace answered; a failure is a warning.

        Args:
            report: Called when there are hooks to run.
        """
        if not self._hook_set().post_deploy:
            return
        if report is not None:
            report("Running post-deploy hooks")
        self.deploy_hooks.run_post(self._hook_executor(), self.logger)

    def _migrate_with_prisma(self, argv: list[str], *, timeout: int = COMMAND_TIMEOUT) -> None:
        """
        Apply the monorepo's Prisma migrations, aborting when they fail.

        Args:
            argv: The command that migrates.
            timeout: Its deadline in seconds.

        Raises:
            DeploymentError: The migration failed, with its own output: new
                code must not start against a schema it was not written for.
        """
        # A migration is not a build: the application's identity and
        # secrets, never the build account's.
        result = self._run(argv, timeout=timeout, phase=BuildPhase.RELEASE)
        output = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part)
        command = " ".join(argv)
        if not result.success:
            self.deploy_hooks.note_prisma(
                output, applied=prisma_applied_any(output), ok=False, command=command
            )
            raise DeploymentError(
                f"Prisma migrations failed ({command} exited with {result.exit_code})",
                details="Nothing was restarted: what served before is still serving. Fix the "
                "migration and deploy again, or declare it as a pre_deploy hook in noust.yaml."
                + (f"\n\n{output}" if output else ""),
                output=output,
            )
        self.deploy_hooks.note_prisma(
            output, applied=prisma_applied_migrations(output), ok=True, command=command
        )

    def _run_prisma_migrations(self, migrate: bool = True) -> bool:
        """
        Run Prisma migrations if detected.

        A migration that fails aborts the deployment (3.2; it was a warning).
        Declared deploy hooks replace the automatic migration: what the
        project says explicitly wins.

        Args:
            migrate: Also apply migrations. Going back to a previous commit
                only regenerates the client: a migration cannot be undone.

        Returns:
            True when a Prisma client was generated or a migration ran, so an
            update can report whether the database was touched.

        Raises:
            DeploymentError: The migration failed.
        """
        if migrate and self.domain and self._hook_set().declared:
            self.logger.substep(
                "Deploy hooks are declared, so Prisma's automatic migration does not run"
            )
            migrate = False
        # Check for project scripts first (preferred method)
        package_json = self.build_path / "package.json"
        has_db_scripts = False

        if package_json.exists():
            try:
                data = json.loads(package_json.read_text())
                scripts = data.get("scripts", {})
                has_db_scripts = "db:generate" in scripts or "db:migrate" in scripts
            except (json.JSONDecodeError, OSError, AttributeError) as e:
                self.logger.debug(f"Could not read {package_json}: {e}")

        if has_db_scripts:
            # Use project's own Prisma scripts
            self.logger.substep("Using project db scripts for Prisma")

            if "db:generate" in scripts:
                self.logger.substep("Generating Prisma client (pnpm db:generate)")
                result = self._run(["pnpm", "db:generate"], timeout=120)
                if not result.success:
                    self.logger.warning(f"Prisma generate failed: {result.stderr}")

            if migrate and "db:migrate" in scripts:
                self.logger.substep("Running Prisma migrations (pnpm db:migrate)")
                self._migrate_with_prisma(["pnpm", "db:migrate"], timeout=120)

            return True

        # Fallback: Check for Prisma schema directly
        prisma_dirs = [
            self.build_path / "packages" / "database" / "prisma",
            self.build_path / "prisma",
        ]

        for prisma_dir in prisma_dirs:
            schema_file = prisma_dir / "schema.prisma"
            if schema_file.exists():
                self.logger.substep(
                    f"Found Prisma schema: {schema_file.relative_to(self.build_path)}"
                )

                # Generate client
                self.logger.substep("Generating Prisma client")
                result = self._run(
                    ["pnpm", "exec", "prisma", "generate", "--schema", str(schema_file)],
                )
                if not result.success:
                    self.logger.warning(f"Prisma generate failed: {result.stderr}")

                # Check for migrations
                migrations_dir = prisma_dir / "migrations"
                if not migrate:
                    self.logger.substep("Migrations left as they are")
                elif migrations_dir.exists() and any(migrations_dir.iterdir()):
                    self.logger.substep("Running Prisma migrations")
                    self._migrate_with_prisma(
                        [
                            "pnpm",
                            "exec",
                            "prisma",
                            "migrate",
                            "deploy",
                            "--schema",
                            str(schema_file),
                        ]
                    )
                else:
                    self.logger.substep("No migrations to run")

                return True

        self.logger.substep("No Prisma schema found")
        return False

    def _set_permissions(self) -> None:
        """
        Hand the deployed tree over to the account the services run as.

        The deployment ran as root, so without this step the workspace units
        cannot write into their own app directory and fail at start with
        EACCES.
        """
        user, group = self._service_account()
        if self._release.enabled():
            # On releases that is the release just built and shared/, where the .env lives; the
            # application directory itself stays root's, because the units never write there.
            shared = self.app_path / SHARED_DIR
            for tree, env_files in (
                (self.build_path, self._env_files(self.build_path)),
                (shared, [shared / ".env"]),
            ):
                if tree.is_dir():
                    hand_over_tree(
                        tree,
                        user=user,
                        group=group,
                        runner=self.runner,
                        fs=self.fs,
                        logger=self.logger,
                        env_files=env_files,
                    )
            return
        hand_over_tree(
            self.app_path,
            user=user,
            group=group,
            runner=self.runner,
            fs=self.fs,
            logger=self.logger,
            env_files=self._env_files(),
        )

    def _env_files(self, root: Path | None = None) -> list[Path]:
        """
        List the environment files this deployment writes.

        Args:
            root: The tree to list them in; the application directory by default.

        Returns:
            The per-workspace files, and the root one Prisma reads.
        """
        base = root or self.app_path
        files = [base / ws.path / ".env.production" for ws in self.workspaces]
        files.append(base / ".env")
        # Only what this deployment wrote: a name the repository committed as a
        # link is not a secret of ours, and following it would reach the host.
        return [path for path in files if not path.is_symlink() and not escapes(path, base)]

    def _build_all(self) -> None:
        """Build all applications using Turborepo."""
        build_timeout = self._turbo_helper.estimate_build_timeout(
            self.build_path, len(self.workspaces)
        )

        self.logger.substep(f"Building {len(self.workspaces)} workspace(s)")

        result = self._run(
            ["pnpm", "build"],
            timeout=build_timeout,
        )

        if not result.success:
            # Check for OOM
            if result.exit_code == 137:
                raise OutOfMemoryError(
                    "Build process was killed (likely out of memory)",
                    details=(
                        "The build process was terminated, possibly due to insufficient memory.\n\n"
                        "Try:\n"
                        "  - Increasing server memory\n"
                        "  - Building fewer workspaces at once\n"
                        "  - Setting NODE_OPTIONS='--max-old-space-size=4096'"
                    ),
                )
            sentence = say("deploy_failure.build_failed")
            raise BuildError(sentence.text, details=result.stderr or result.stdout, coded=sentence)

    def _webserver_manager(self) -> NginxManager | ApacheManager:
        """
        Return the manager for the configured web server.

        Returns:
            An NginxManager or an ApacheManager.
        """
        if self.webserver == "nginx":
            return NginxManager(verbose=self.verbose)
        return ApacheManager(verbose=self.verbose)

    def _create_sites(self, with_ssl: bool = False) -> None:
        """
        Create nginx/apache site configurations for all workspaces.

        Args:
            with_ssl: Render the configurations with TLS enabled.
        """
        manager = self._webserver_manager()
        if isinstance(manager, NginxManager):
            self._create_nginx_sites(manager, with_ssl)
        else:
            self._create_apache_sites(manager, with_ssl)

        load_app_site(manager, self.domain, self.logger)

    def _create_nginx_sites(self, manager: NginxManager, with_ssl: bool) -> WriteOutcome:
        """
        Write the nginx site serving every workspace, unless the operator wrote it.

        Through the manager, which reads the names the application answers
        on from the store (its aliases and redirects) and records the site.

        Args:
            manager: The nginx manager.
            with_ssl: Render the TLS server blocks.

        Returns:
            Whether it was written or the operator's own was kept.
        """
        template_path = Path(__file__).parent.parent / "templates" / "nginx" / "monorepo.conf.j2"

        # Fallback to generating config programmatically if template doesn't exist
        if not template_path.exists():
            return self._create_nginx_sites_inline(manager, with_ssl)

        context = {
            "domain": self.domain,
            "workspaces": self.workspaces,
            "ssl": with_ssl,
            "port": self.workspaces[0].port if self.workspaces else None,
            "primary_subdomain": self.workspaces[0].subdomain if self.workspaces else "app",
            "hsts": hsts_header(Config()),
        }
        outcome = write_template_site(
            manager, self.domain, template="monorepo", context=context, logger=self.logger
        )
        self._created_sites.append(self.domain)

        # Register sites in store
        for ws in self.workspaces:
            self._register_site_in_store(ws, with_ssl)
        return outcome

    def webserver_manager(self) -> NginxManager | ApacheManager:
        """
        Return the manager of the web server that serves this monorepo.

        Returns:
            An NginxManager or an ApacheManager.
        """
        return self._webserver_manager()

    def has_certificate(self) -> bool:
        """
        Tell whether a certificate lineage for this monorepo is on disk.

        Returns:
            True when certbot's live directory holds one for the domain.
        """
        return certificate_on_disk(self.cert_manager, self.domain)

    def obtain_certificate(self, *, force: bool = False) -> None:
        """
        Order a certificate for the domain, every workspace's subdomain and every alias.

        Args:
            force: Not supported: a monorepo's certificate is ordered by its deploy.

        Raises:
            CertificateError: When certbot fails, with its output.
            ValidationError: When ``force`` is asked for.
        """
        if force:
            raise ValidationError(
                f"The certificate of {self.domain} is ordered by its deploy",
                details=f"Redeploy it to order it again: noust update {self.domain}",
            )
        if not self.workspaces:
            self.workspaces = self._workspaces_from_store()
        self._obtain_certificate()

    def reduce_certificate(self) -> bool:
        """
        Leave the certificate as it is.

        Its names include the subdomain of every workspace, which only a deploy of
        the monorepo knows, so a certificate ordered from the domain rows alone would
        drop them.

        Returns:
            False: nothing was ordered.
        """
        return False

    def refresh_site(self, *, with_ssl: bool) -> None:
        """
        Render the deployed monorepo's site again, test the configuration and load it.

        How a change to its domains reaches nginx. The workspaces are the
        ones the store records (their units and their sites), which is what
        the deploy rendered from; nothing is read from the tree or built.

        Args:
            with_ssl: Render the TLS server blocks.

        Raises:
            ValidationError: nginx rejected the configuration (the previous
                file is back), or the store records no workspace.
            DeploymentError: nginx did not reload.
        """
        if not self.workspaces:
            self.workspaces = self._workspaces_from_store()
        if not self.workspaces:
            raise ValidationError(
                f"No workspace of {self.domain} is recorded",
                details=f"Redeploy it to record them: noust create -d {self.domain} --force",
            )
        manager = self._webserver_manager()
        if not isinstance(manager, NginxManager):
            raise ValidationError(
                f"{self.domain} is not served by nginx",
                details="Monorepos are only ever served through nginx.",
            )
        refresh_app_site(manager, self.domain, lambda: self._create_nginx_sites(manager, with_ssl))

    def _workspaces_from_store(self) -> list[MonorepoWorkspace]:
        """
        Rebuild the workspaces a deploy rendered the site from, out of the store.

        Each workspace is a unit ``<app>-<workspace>`` with its port, and a
        site ``<subdomain>.<domain>`` proxying to that port.

        Returns:
            The workspaces, the primary first (the one whose port the
            application row records, as the deploy wrote it), then in unit
            name order; empty when none is recorded.
        """
        app = self.store.get_app(self.domain)
        if app is None or app.id is None:
            return []
        prefix = f"{self.app_name}-"
        suffix = f".{self.domain}"
        subdomains = {
            site.proxy_port: site.domain.removesuffix(suffix)
            for site in self.store.list_sites()
            if site.app_id == app.id and site.domain.endswith(suffix) and site.proxy_port
        }
        workspaces = []
        for unit in sorted(self.store.list_services(), key=lambda s: s.name):
            if unit.app_id != app.id or not unit.name.startswith(prefix) or not unit.port:
                continue
            name = unit.name.removeprefix(prefix)
            workspaces.append(
                MonorepoWorkspace(
                    name=name, subdomain=subdomains.get(unit.port, name), port=unit.port
                )
            )
        # The domain itself redirects to the primary workspace, so it must
        # stay the one the deploy put first.
        return sorted(workspaces, key=lambda ws: ws.port != app.port)

    def _create_nginx_sites_inline(self, manager: NginxManager, with_ssl: bool) -> WriteOutcome:
        """
        Create nginx config inline without template file.

        Args:
            manager: The nginx manager.
            with_ssl: Render the TLS server blocks.

        Returns:
            Whether it was written or the operator's own was kept.
        """
        lines = [
            f"# Nginx configuration for {self.domain} (Monorepo)",
            f"# {paths.UNIT_MARKER}",
            "",
        ]

        # Upstream blocks
        for ws in self.workspaces:
            upstream_name = ws.name.replace("-", "_")
            lines.extend(
                [
                    f"upstream {upstream_name}_backend {{",
                    f"    server 127.0.0.1:{ws.port};",
                    "}",
                    "",
                ]
            )

        # HTTP server for ACME challenges
        server_names = f"{self.domain} " + " ".join(
            f"{ws.subdomain}.{self.domain}" for ws in self.workspaces
        )
        lines.extend(
            [
                "server {",
                "    listen 80;",
                "    listen [::]:80;",
                f"    server_name {server_names};",
                "",
                "    location /.well-known/acme-challenge/ {",
                "        root /var/www/html;",
                "        allow all;",
                "    }",
                "",
            ]
        )

        if with_ssl:
            lines.extend(
                [
                    "    location / {",
                    "        return 301 https://$host$request_uri;",
                    "    }",
                    "}",
                    "",
                ]
            )

            # HTTPS servers for each workspace
            for ws in self.workspaces:
                upstream_name = ws.name.replace("-", "_")
                lines.extend(
                    [
                        "server {",
                        *self._tls_listeners(manager),
                        f"    server_name {ws.subdomain}.{self.domain};",
                        "",
                        f"    ssl_certificate /etc/letsencrypt/live/{self.domain}/fullchain.pem;",
                        f"    ssl_certificate_key /etc/letsencrypt/live/{self.domain}/privkey.pem;",
                        "",
                        "    ssl_protocols TLSv1.2 TLSv1.3;",
                        "    ssl_prefer_server_ciphers off;",
                        "",
                        f"    access_log /var/log/nginx/{ws.subdomain}.{self.domain}.access.log;",
                        f"    error_log /var/log/nginx/{ws.subdomain}.{self.domain}.error.log;",
                        "",
                        "    location / {",
                        f"        proxy_pass http://{upstream_name}_backend;",
                        "        proxy_http_version 1.1;",
                        "        proxy_set_header Host $host;",
                        "        proxy_set_header X-Real-IP $remote_addr;",
                        "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
                        "        proxy_set_header X-Forwarded-Proto $scheme;",
                        "        proxy_set_header Upgrade $http_upgrade;",
                        '        proxy_set_header Connection "upgrade";',
                        "    }",
                        "}",
                        "",
                    ]
                )
        else:
            # HTTP-only configuration
            for ws in self.workspaces:
                upstream_name = ws.name.replace("-", "_")
                lines.extend(
                    [
                        f"    location @{upstream_name} {{",
                        f"        proxy_pass http://{upstream_name}_backend;",
                        "        proxy_http_version 1.1;",
                        "        proxy_set_header Host $host;",
                        "        proxy_set_header X-Real-IP $remote_addr;",
                        "        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;",
                        "        proxy_set_header X-Forwarded-Proto $scheme;",
                        "        proxy_set_header Upgrade $http_upgrade;",
                        '        proxy_set_header Connection "upgrade";',
                        "    }",
                        "",
                    ]
                )

            lines.append("}")

        outcome = self._install_nginx_site("\n".join(lines))

        for ws in self.workspaces:
            self._register_site_in_store(ws, with_ssl)
        return outcome

    @staticmethod
    def _tls_listeners(manager: NginxManager) -> list[str]:
        """
        Write the TLS listeners of one server block the way this server's nginx reads HTTP/2.

        Through the template every site is written with, so that the form is spelled once.

        Args:
            manager: The nginx manager, which knows the version.

        Returns:
            The lines: the two listeners, and ``http2 on;`` after them from nginx 1.25.1.
        """
        text = manager.jinja_env.get_template("_listen_tls.j2").render(
            http2_separate=manager.http2_as_directive()
        )
        return text.splitlines()

    def _install_nginx_site(self, config_content: str) -> WriteOutcome:
        """
        Write the site configuration and enable it, unless the operator wrote it.

        Through this deployer's filesystem, which is what a rehearsal records.
        The link is made unconditionally: the previous "if not exists" skipped
        a dangling link, which left the site disabled with no way to notice.

        Args:
            config_content: The rendered nginx configuration.

        Returns:
            Whether it was written or the operator's own was kept.
        """
        outcome = write_app_site(
            self.domain,
            lambda: config_content,
            logger=self.logger,
            manager=NginxManager(verbose=self.verbose),
            fs=self.fs,
        )
        self._created_sites.append(self.domain)
        return outcome

    def _create_apache_sites(self, manager: ApacheManager, with_ssl: bool) -> None:
        """Create Apache configurations (simplified version)."""
        self.logger.warning("Apache support for monorepos is limited")
        # Similar implementation for Apache would go here
        pass

    def _register_site_in_store(self, workspace: MonorepoWorkspace, with_ssl: bool) -> None:
        """Register a site in the store."""
        from noust.managers.nginx_manager import NginxManager

        app = self.store.get_app(self.domain)
        app_id = app.id if app else None

        subdomain = f"{workspace.subdomain}.{self.domain}"

        existing_site = self.store.get_site(subdomain)

        site = Site(
            id=existing_site.id if existing_site else None,
            app_id=app_id,
            domain=subdomain,
            webserver=self.webserver,
            # Every workspace is served from the monorepo's one site file.
            config_path=str(NginxManager().config_path(self.domain)),
            enabled=True,
            is_static=False,
            proxy_port=workspace.port,
            ssl_enabled=with_ssl,
            ssl_certificate=f"/etc/letsencrypt/live/{self.domain}/fullchain.pem"
            if with_ssl
            else None,
            ssl_key=f"/etc/letsencrypt/live/{self.domain}/privkey.pem" if with_ssl else None,
        )

        if existing_site:
            self.store.update_site(site)
        else:
            self.store.create_site(site)

    def _obtain_certificate(self) -> None:
        """Obtain SSL certificate for all subdomains."""
        domains = [self.domain] + [f"{ws.subdomain}.{self.domain}" for ws in self.workspaces]

        self.logger.substep(f"Requesting certificate for {len(domains)} domain(s)")

        self.cert_manager.create(
            domains=domains,
            webserver=self.webserver,
        )

    def _create_services(self) -> None:
        """Create systemd services for each workspace."""
        for ws in self.workspaces:
            service_name = f"{self.app_name}-{ws.name}"
            working_dir = self.app_path / ws.path

            # Determine start command
            start_command = self._get_workspace_start_command(ws, working_dir)

            # Resolve to absolute path
            start_command = self._path_resolver.resolve_command(start_command)

            self.logger.substep(f"Creating service: {service_name}")

            # Only what is not secret goes inline: a unit is 0644 and
            # systemctl show prints Environment= to any local user. The
            # create-time variables, the database URL and the workspace's own
            # are in the 0600 file _configure_environment wrote, which the
            # unit loads and which carries this same PORT.
            env = {
                "PORT": str(ws.port),
                "NODE_ENV": "production",
                # HOME is needed for pnpm to write its cache
                "HOME": str(self.app_path),
            }

            # Create service. The unit names the account itself: its name is the
            # workspace's, not the application's, so ServiceManager cannot find
            # the application's account from it.
            user, group = self._service_account()
            self.service_manager.create_service(
                name=service_name,
                application=self.domain,
                user=user,
                group=group,
                command=start_command,
                working_directory=str(working_dir),
                environment=env,
                environment_file=str(self._workspace_env_file(ws)),
                # What Noust says about the deployment, from a file of the release.
                runtime_environment_file=str(working_dir / RELEASE_ENV_NAME),
                description=f"Noust: {ws.subdomain}.{self.domain} ({ws.app_type})",
                limits=ResourceLimits.of(self.store.get_app(self.domain)),
            )

            # Enable service
            self.service_manager.enable(service_name)

            # Register in store
            self._register_service_in_store(ws, service_name, start_command, env)

            self._created_services.append(service_name)

    def _get_workspace_start_command(self, workspace: MonorepoWorkspace, working_dir: Path) -> str:
        """Get the start command for a workspace."""
        if workspace.start_command:
            # Check if it's a script name
            if not workspace.start_command.startswith("/"):
                return f"pnpm run {workspace.start_command}"
            return workspace.start_command

        # Detect based on app type
        if workspace.app_type == "nextjs":
            return "pnpm run start"

        if workspace.app_type == "nodejs":
            # Check for NestJS
            if (working_dir / "nest-cli.json").exists():
                return "node dist/main"
            return "pnpm run start"

        return "pnpm run start"

    def _register_service_in_store(
        self,
        workspace: MonorepoWorkspace,
        service_name: str,
        command: str,
        env: dict[str, str],
    ) -> None:
        """Register a service in the store."""
        from noust.core.config import SYSTEMD_DIR

        app = self.store.get_app(self.domain)
        app_id = app.id if app else None

        existing_service = self.store.get_service(service_name)
        user, group = self._service_account()

        service = Service(
            id=existing_service.id if existing_service else None,
            app_id=app_id,
            name=service_name,
            unit_file=str(SYSTEMD_DIR / f"{service_name}.service"),
            working_directory=str(self.app_path / workspace.path),
            command=command,
            user=user,
            group=group,
            enabled=True,
            status="inactive",
            port=workspace.port,
            environment=env,
        )

        if existing_service:
            self.store.update_service(service)
        else:
            self.store.create_service(service)

    def _start_and_verify(self) -> None:
        """Start all services and verify they're running."""
        for service_name in self._created_services:
            self.logger.substep(f"Starting {service_name}")

            try:
                self.service_manager.start(service_name)
            except NoustError as e:
                raise ServiceError(f"Failed to start {service_name}", details=str(e)) from e

            # Update status in store
            self.store.update_service_status(service_name, active=True, enabled=True)

        # Health checks
        time.sleep(3)  # Give services time to start

        for ws in self.workspaces:
            service_name = f"{self.app_name}-{ws.name}"
            status = self.service_manager.get_status(service_name)

            # get_status answers a bool; comparing it with "active" warned always.
            if not status.get("active"):
                self.logger.warning(f"Service {service_name} may not be running correctly")

    def _register_app_in_store(self, status: str) -> App:
        """
        Register or update the application row.

        Through the same registrar as every other deployer, so a redeploy
        keeps what the row holds that this deployment does not know: the
        layout, the retention and the resource limits.

        Args:
            status: Lifecycle status to record.

        Returns:
            The stored row.
        """
        # Workspaces are stored as JSON in env_vars.
        workspaces_json = json.dumps(
            [
                {
                    "name": ws.name,
                    "path": ws.path,
                    "app_type": ws.app_type,
                    "subdomain": ws.subdomain,
                    "port": ws.port,
                }
                for ws in self.workspaces
            ]
        )
        env_with_meta = {
            name: value
            for name, value in self.env_vars.items()
            if self._env_audience.get(name) != BUILD
        }
        env_with_meta["_workspaces"] = workspaces_json

        return StoreRegistrar(self.store).register_app(
            domain=self.domain,
            app_type=self.APP_TYPE,
            source=self.source,
            branch=self.branch,
            port=self.workspaces[0].port if self.workspaces else None,
            app_path=self.app_path,
            webserver=self.webserver,
            ssl_enabled=self.ssl,
            status=status,
            is_static=False,
            env_vars=env_with_meta,
        )

    def _recorder(self) -> DeploymentRecorder:
        """
        Build the recorder a deploy or an update writes history with.

        Returns:
            A recorder, built where every deployer's is.
        """
        return recorder_for(
            self,
            git_info=self._git_info(),
            release_id=lambda: self._release.staged.id if self._release.staged else None,
        )

    def _git_info(self) -> GitInfo:
        """
        Answer the commit and branch a history row records.

        Returns:
            A reader of the checkout, which answers what was attempted
            instead once a failed update has put the previous commit back.
        """
        checkout = checkout_git_info(self.source_manager, self.app_path)
        cache = checkout_git_info(self.source_manager, self.app_path / REPO_CACHE_DIR)

        def read() -> tuple[str | None, str | None]:
            if self._attempted_git is not None:
                return self._attempted_git
            staged = self._release.staged
            if staged is not None:
                # A release is exported without its history: its commit is what was staged, and
                # the branch is the one the repository cache follows.
                return staged.short_commit, self.branch or cache()[1]
            return checkout()

        return read

    def _show_deployment_summary(self, ssl_obtained: bool) -> None:
        """Show deployment summary."""
        self.logger.success("Monorepo deployed successfully!")
        self.logger.blank()

        protocol = "https" if ssl_obtained else "http"

        self.logger.info("Deployed workspaces:")
        for ws in self.workspaces:
            url = f"{protocol}://{ws.subdomain}.{self.domain}"
            self.logger.key_value(f"  {ws.name}", url)

        self.logger.blank()
        self.logger.key_value("App Path", str(self.app_path))

        if self.ssl and not ssl_obtained:
            self.logger.blank()
            self.logger.warning("SSL was requested but could not be obtained.")
            self.logger.info("To add SSL later, run:")
            domains = [self.domain] + [f"{ws.subdomain}.{self.domain}" for ws in self.workspaces]
            self.logger.info(f"  certbot --nginx -d {' -d '.join(domains)}")

        self.logger.blank()
        self.logger.info("Useful commands:")
        for ws in self.workspaces:
            service_name = f"{self.app_name}-{ws.name}"
            self.logger.info(f"  systemctl status {service_name}")

    def _rollback(self) -> None:
        """Rollback partial deployment."""
        self.logger.debug("Rolling back partial deployment...")
        errors = []

        # Stop and remove services
        for service_name in self._created_services:
            try:
                self.service_manager.stop(service_name)
                self.service_manager.delete_service(service_name, application=self.domain)
            except (NoustError, OSError) as e:
                errors.append(f"Service cleanup error: {e}")

        # Remove site configuration; an operator's is kept, and said so.
        try:
            remove_app_site(self.domain, logger=self.logger, manager=self._webserver_manager())
        except (NoustError, OSError) as e:
            errors.append(f"Site cleanup error: {e}")

        # Remove files: only what this deploy put there. A directory that held
        # files before it is not this deploy's to delete.
        if self.deploy_target is not None:
            self.deploy_target.undo_fetch(self.fs, self.logger)
        elif self.app_path and self.app_path.exists():
            try:
                self.fs.remove_tree(self.app_path)
            except OSError as e:
                errors.append(f"File cleanup error: {e}")

        # Clean store records
        try:
            # The store deletes by natural key. Passing row ids matched nothing,
            # so every failed monorepo deployment left its rows behind.
            for service_name in self._created_services:
                service = self.store.get_service(service_name)
                if service:
                    self.store.delete_service(service.name)

            for ws in self.workspaces:
                site = self.store.get_site(f"{ws.subdomain}.{self.domain}")
                if site:
                    self.store.delete_site(site.domain)

            app = self.store.get_app(self.domain)
            if app:
                self.store.delete_app(app.domain)
        except (NoustError, sqlite3.Error) as e:
            errors.append(f"Store cleanup error: {e}")

        if errors:
            for error in errors:
                self.logger.warning(error)


DeployerRegistry.register(MonorepoDeployer)
