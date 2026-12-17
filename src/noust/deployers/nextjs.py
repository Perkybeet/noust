# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Next.js deployer for Noust.
"""

import json
from pathlib import Path
from typing import ClassVar

from noust.core.exceptions import DeploymentError
from noust.core.fs import FileSystem
from noust.core.runner import CommandRunner
from noust.core.server_text import say
from noust.deployers.base import BaseDeployer
from noust.deployers.helpers.health import failure_output
from noust.deployers.helpers.sandbox import BuildPhase
from noust.deployers.registry import DeployerRegistry


class NextJSDeployer(BaseDeployer):
    """
    Deployer for Next.js applications.

    Handles deployment of Next.js applications with support for
    both standalone and standard output modes.
    """

    APP_TYPE = "nextjs"
    DISPLAY_NAME = "Next.js"

    DETECTION_FILES: ClassVar[list[str]] = [
        "next.config.js",
        "next.config.mjs",
        "next.config.ts",
    ]

    DEFAULT_PORT = 3000

    # See DEFAULT_DETECTION_PRIORITY in interface.py for the full order.
    DETECTION_PRIORITY = 70

    SYSTEM_DEPS: ClassVar[list[str]] = ["node", "npm"]

    RUNTIME_LANGUAGES: ClassVar[frozenset[str]] = frozenset({"node"})
    PRIMARY_RUNTIME: ClassVar[str | None] = "node"

    def __init__(
        self,
        verbose: bool = False,
        runner: CommandRunner | None = None,
        fs: FileSystem | None = None,
    ):
        """
        Initialize the Next.js deployer.

        Args:
            verbose: Enable verbose logging.
            runner: Command runner used for installs and builds. Defaults to the
                process-wide runner.
            fs: Filesystem every change goes through. Defaults to the
                process-wide one.
        """
        super().__init__(verbose=verbose, runner=runner, fs=fs)
        self.is_standalone = False

    def detect(self, path: Path) -> bool:
        """Detect if path contains a Next.js project."""
        # Check for next.config files
        for f in self.DETECTION_FILES:
            if (path / f).exists():
                return True

        # Check package.json for next dependency
        package_json = path / "package.json"
        if package_json.exists():
            try:
                with open(package_json) as handle:
                    pkg = json.load(handle)
                    deps = pkg.get("dependencies", {})
                    dev_deps = pkg.get("devDependencies", {})
                    return "next" in deps or "next" in dev_deps
            except (json.JSONDecodeError, OSError) as e:
                self.logger.debug(f"Failed to read package.json for Next.js detection: {e}")

        return False

    def _check_standalone_mode(self) -> bool:
        """Check if the project uses standalone output mode."""
        config_files = ["next.config.js", "next.config.mjs", "next.config.ts"]

        for config_file in config_files:
            config_path = self.build_path / config_file
            if config_path.exists():
                try:
                    content = config_path.read_text()
                    if "output" in content and "standalone" in content:
                        return True
                except OSError as e:
                    self.logger.debug(
                        f"Failed to read {config_file} for standalone mode check: {e}"
                    )

        return False

    def _tool_dirs(self) -> list[Path]:
        """
        List the ``node_modules/.bin`` directories of the project and its workspace.

        Returns:
            The project's first, then each ancestor's up to the tree's root.
        """
        return [
            directory / "node_modules" / ".bin"
            for directory in self._pm_helper.directories_up(self.build_path, self.tree_root)
        ]

    def get_install_command(self) -> list[str]:
        """Get dependency installation command."""
        return self._get_pm_install_command()

    def get_build_command(self) -> list[str]:
        """Get build command."""
        return self._get_pm_run_command("build")

    def get_start_command(self) -> str:
        """Get start command."""
        if self.is_standalone:
            return "node .next/standalone/server.js"

        pm = self.package_manager
        if pm == "pnpm":
            return "pnpm run start"
        elif pm == "yarn":
            return "yarn start"
        elif pm == "bun":
            return "bun run start"
        else:
            return "npm run start"

    def get_health_check(self) -> str:
        """Get health check endpoint."""
        return "/"

    def pre_install(self) -> bool:
        """Pre-installation hook."""
        # Call parent to detect package manager and prisma
        super().pre_install()
        self.logger.debug(f"Detected package manager: {self.package_manager}")
        return True

    def post_build(self) -> bool:
        """
        Put the assets a standalone server serves next to it.

        A standalone build ships only the server: without ``.next/static`` and
        ``public`` beside it every page 404s its own CSS. The copy is one more
        command of the build, run as the account that built, because everything
        it reads and writes is the build's own output: a link left there leads
        no further than the build itself could reach.

        Returns:
            True.

        Raises:
            DeploymentError: The files could not be copied.
        """
        self.is_standalone = self._check_standalone_mode()
        if not self.is_standalone:
            return True
        self.logger.debug("Standalone output mode detected")
        server = Path(".next") / "standalone"
        if not (self.build_path / server).is_dir():
            return True
        for source, target in (
            (Path(".next") / "static", server / ".next" / "static"),
            (Path("public"), server / "public"),
        ):
            if not (self.build_path / source).is_dir():
                continue
            for command in (["mkdir", "-p", str(target)], ["cp", "-a", f"{source}/.", str(target)]):
                result = self._run(command, timeout=300, phase=BuildPhase.BUILD)
                if not result.success:
                    raise DeploymentError.from_text(
                        say(
                            "deploy_nextjs.assets_not_copied",
                            source=str(source),
                            target=str(target),
                            output=failure_output(result),
                        )
                    )
        return True

    def get_template_context(self) -> dict:
        """Get template context with Next.js specifics."""
        context = super().get_template_context()
        context.update(
            {
                "is_nextjs": True,
                "is_standalone": self.is_standalone,
            }
        )
        return context


# Register the deployer
DeployerRegistry.register(NextJSDeployer)
