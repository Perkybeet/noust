# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Setup commands: prepare the machine, then prove it is ready.

The configuration directory is deliberately owner-only. ``config.yaml`` holds the
MySQL root password, the SMTP account and the OpenAI API key, and Noust is a
root-only tool (it drives systemd, nginx and certbot), so nothing legitimate
reads that directory as another account. The consequence, and it is intentional:
running the web panel or any Noust command as a non-root user will not be able to
read ``/etc/noust/config.yaml``. That is the privilege model, not a bug to be
fixed by widening the directory.

Two things this module refuses to do, because both were lies the previous
version told:

- **Install by guessing.** Every install used to be ``apt-get``, so on Fedora,
  openSUSE or Arch the wizard reported progress while installing nothing. The
  package manager is detected, and when there is none Noust says so instead of
  failing one opaque command at a time.
- **Report success it did not achieve.** ``setup init`` printed "Setup
  Complete!" and exited 0 even when every single install had failed. The exit
  status and the final message now describe what actually happened.
- **Change the machine during a rehearsal.** ``setup init --dry-run`` created
  /etc/noust, wrote config.yaml and installed the man page, because the flag only
  swapped the command runner and every one of those is a plain filesystem call.
  Every write here now goes through :mod:`noust.core.fs`, and each step reports
  what is on disk afterwards rather than what it asked for.
"""

from __future__ import annotations

import os
import sys
from argparse import Namespace
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import click

from noust.cli.app import Context, NoustGroup, global_flags, pass_context
from noust.core import paths, retired_names
from noust.core.config import (
    DEFAULT_APPS_DIR,
    DEFAULT_CONFIG_PATH,
    DEFAULT_LOG_DIR,
    SECRET_DIR_MODE,
    secure_directory,
)
from noust.core.exceptions import NoustError
from noust.core.fs import FileSystem, get_fs
from noust.core.logger import Logger
from noust.core.package_family import FAMILY_PROGRAMS, detect_family
from noust.core.runner import get_runner
from noust.core.utils import command_exists, run_command, run_trusted_installer
from noust.managers import setup_doctor

if TYPE_CHECKING:
    from noust.core.dependencies import DependencyChecker, SetupSummary

#: Where a system-wide man page belongs. A module constant so a test can point
#: it somewhere harmless.
MAN_PAGE_DIR = Path("/usr/share/man/man1")

#: Shells Noust can generate completions for, in the order they are offered.
COMPLETION_SHELLS = ("bash", "zsh", "fish")

#: Environment variable Click reads to produce completions for ``noust``.
COMPLETE_VAR = "_NOUST_COMPLETE"


class SetupError(NoustError):
    """The machine cannot be prepared as asked."""


def _exit(code: int) -> NoReturn:
    """
    Leave the command with a status the calling shell can test.

    Args:
        code: Process exit status.

    Raises:
        click.exceptions.Exit: Always; this is how Click unwinds.
    """
    click.get_current_context().exit(code)


# ---------------------------------------------------------------------------
# Distribution packages
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PackageManager:
    """
    How to install software on one family of distributions.

    Attributes:
        program: Executable that drives the package database.
        refresh: Argument vector that refreshes the package lists.
        install: Argument vector prefix that installs without prompting.
        packages: Noust's name for a package to this family's name for it.
        services: Noust's name for a daemon to this family's unit name.
    """

    program: str
    refresh: tuple[str, ...]
    install: tuple[str, ...]
    packages: dict[str, str]
    services: dict[str, str]

    def package_for(self, name: str) -> str | None:
        """
        Translate a Noust package name into a distribution package name.

        Args:
            name: Noust's name for the package, such as "certbot-nginx".

        Returns:
            The distribution's package name, or None when this family does not
            ship it.
        """
        return self.packages.get(name)

    def service_for(self, name: str) -> str:
        """
        Translate a Noust daemon name into a systemd unit name.

        Args:
            name: Noust's name for the daemon, such as "apache".

        Returns:
            The unit name to hand to systemctl.
        """
        return self.services.get(name, name)


#: Supported package managers, most widely deployed first. Detection is by the
#: presence of the executable, which is also what tells apt-based and dnf-based
#: systems apart on machines that carry both.
PACKAGE_MANAGERS: tuple[PackageManager, ...] = (
    PackageManager(
        program="apt-get",
        refresh=("apt-get", "update"),
        install=("apt-get", "install", "-y"),
        packages={
            "git": "git",
            "curl": "curl",
            "nginx": "nginx",
            "apache": "apache2",
            "certbot": "certbot",
            "certbot-nginx": "python3-certbot-nginx",
            "certbot-apache": "python3-certbot-apache",
            "nodejs": "nodejs",
        },
        services={"nginx": "nginx", "apache": "apache2"},
    ),
    PackageManager(
        program="dnf",
        refresh=("dnf", "makecache"),
        install=("dnf", "install", "-y"),
        packages={
            "git": "git",
            "curl": "curl",
            "nginx": "nginx",
            "apache": "httpd",
            "certbot": "certbot",
            "certbot-nginx": "python3-certbot-nginx",
            "certbot-apache": "python3-certbot-apache",
            "nodejs": "nodejs",
        },
        services={"nginx": "nginx", "apache": "httpd"},
    ),
    PackageManager(
        program="zypper",
        refresh=("zypper", "--non-interactive", "refresh"),
        install=("zypper", "--non-interactive", "install"),
        packages={
            "git": "git",
            "curl": "curl",
            "nginx": "nginx",
            "apache": "apache2",
            "certbot": "certbot",
            "certbot-nginx": "python3-certbot-nginx",
            "certbot-apache": "python3-certbot-apache",
            "nodejs": "nodejs",
        },
        services={"nginx": "nginx", "apache": "apache2"},
    ),
    PackageManager(
        program="pacman",
        refresh=("pacman", "-Sy", "--noconfirm"),
        install=("pacman", "-S", "--noconfirm", "--needed"),
        packages={
            "git": "git",
            "curl": "curl",
            "nginx": "nginx",
            "apache": "apache",
            "certbot": "certbot",
            "certbot-nginx": "certbot-nginx",
            "certbot-apache": "certbot-apache",
            "nodejs": "nodejs",
        },
        services={"nginx": "nginx", "apache": "httpd"},
    ),
)


def detect_package_manager() -> PackageManager | None:
    """
    Find the package manager this machine actually uses.

    Returns:
        The first supported package manager present, or None when Noust cannot
        install software here.
    """
    runner = get_runner()
    # Which of apt, dnf and zypper this is has one answer, the same one the
    # messages that say how to install something use.
    _, program = detect_family(runner)
    families = {name for _, name in FAMILY_PROGRAMS}
    for manager in PACKAGE_MANAGERS:
        if manager.program == program:
            return manager
        # pacman is not a family the rest of Noust drives, so only this wizard
        # asks for it, and only when none of the three is there.
        if not program and manager.program not in families and runner.exists(manager.program):
            return manager
    return None


def _install_packages(
    logger: Logger,
    manager: PackageManager,
    label: str,
    names: list[str],
) -> str | None:
    """
    Install one or more packages, naming what went wrong if it fails.

    Args:
        logger: Logger used to report progress.
        manager: The detected package manager.
        label: Human name of what is being installed, for the messages.
        names: Noust package names to translate and install.

    Returns:
        None on success, or a sentence describing the failure.
    """
    resolved = [pkg for pkg in (manager.package_for(name) for name in names) if pkg]
    if not resolved:
        return f"{label} is not packaged for {manager.program}; install it by hand"

    logger.substep(f"Installing {label} ({' '.join(resolved)})...")
    result = run_command([*manager.install, *resolved])
    if result.success:
        logger.success(f"{label} installed")
        return None

    detail = (result.stderr or result.stdout).strip().splitlines()
    reason = detail[-1] if detail else f"exit code {result.exit_code}"
    logger.warning(f"Failed to install {label}: {reason}")
    return f"{label}: {reason}"


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _create_config_directory(logger: Logger, fs: FileSystem | None = None) -> bool:
    """
    Create the directory that holds config.yaml, owner-only.

    Args:
        logger: Logger used to report progress.
        fs: Filesystem to change. Defaults to the process-wide one.

    Returns:
        True if the directory exists and is private afterwards, or if this is a
        rehearsal and nothing was created.
    """
    config_dir = DEFAULT_CONFIG_PATH.parent
    logger.substep(f"Creating config directory: {config_dir}")
    try:
        secure_directory(config_dir, fs=fs or get_fs())
    except OSError as e:
        logger.warning(f"Failed to create config directory: {e}")
        return False

    if not config_dir.is_dir():
        # A rehearsal refused the creation. Nothing to inspect, and nothing to
        # report as a failure either: the run was never going to change anything.
        logger.debug(f"{config_dir} was not created")
        return True

    if config_dir.stat().st_mode & 0o077:
        logger.warning(
            f"{config_dir} is readable by other accounts; it holds credentials. "
            f"Fix it with: chmod {SECRET_DIR_MODE:o} {config_dir}"
        )
        return False

    logger.success(f"Created {config_dir}")
    return True


def _detect_shell() -> str | None:
    """
    Work out which shell invoked Noust.

    Returns:
        "bash", "zsh", "fish", or None when $SHELL says something else.
    """
    shell_path = os.environ.get("SHELL", "")
    for shell in COMPLETION_SHELLS:
        if shell in shell_path:
            return shell
    return None


def _prompts_possible() -> bool:
    """
    Decide whether the wizard may ask questions.

    Returns:
        True when both ends of the terminal are attached, so a prompt would be
        seen and could be answered.
    """
    return sys.stdin.isatty() and sys.stdout.isatty()


# ---------------------------------------------------------------------------
# setup completions
# ---------------------------------------------------------------------------


def completion_source(shell: str) -> str:
    """
    Generate the completion script for a shell from the command tree.

    Generated, never handwritten: the tree has 108 subcommands and a
    handwritten script goes stale the first time one is added.

    Args:
        shell: "bash", "zsh" or "fish".

    Returns:
        The script to install.

    Raises:
        SetupError: If Click cannot generate completions for that shell.
    """
    from click.shell_completion import get_completion_class

    completion_cls = get_completion_class(shell)
    if completion_cls is None:
        raise SetupError(
            f"Cannot generate completions for {shell}",
            details=f"Supported shells: {', '.join(COMPLETION_SHELLS)}",
        )

    from noust.cli.app import cli as root_command

    return completion_cls(root_command, {}, paths.NAME, COMPLETE_VAR).source()


def _completion_target(shell: str, user_only: bool) -> Path:
    """
    Work out where a shell looks for the completion file.

    Args:
        shell: "bash", "zsh" or "fish".
        user_only: Install under the invoking user's home instead of system-wide.

    Returns:
        The file to write.
    """
    home = Path.home()
    if shell == "bash":
        if user_only:
            return home / ".local/share/bash-completion/completions/noust"
        return Path("/etc/bash_completion.d/noust")
    if shell == "zsh":
        if user_only:
            return home / ".zsh/completions/_noust"
        system_dir = Path("/usr/share/zsh/site-functions")
        if not system_dir.exists():
            system_dir = Path("/usr/local/share/zsh/site-functions")
        return system_dir / "_noust"
    if user_only:
        return home / ".config/fish/completions/noust.fish"
    return Path("/usr/share/fish/vendor_completions.d/noust.fish")


def _completion_instructions(shell: str, target: Path, user_only: bool) -> list[str]:
    """
    Say what the user has to do for the new file to take effect.

    Args:
        shell: "bash", "zsh" or "fish".
        target: Where the script was written.
        user_only: Whether it went into the user's home.

    Returns:
        Lines to print, in order.
    """
    if shell == "bash":
        lines = ["Start a new shell, or run: source " + str(target)]
        if user_only:
            lines.append("Requires bash-completion; on most systems it is already installed.")
        return lines
    if shell == "zsh":
        lines = []
        if user_only:
            lines.append(f"Add to ~/.zshrc: fpath=({target.parent} $fpath)")
        lines.append("Then run: autoload -Uz compinit && compinit")
        return lines
    return ["Completions are live in new shells, or run: exec fish"]


def _run_completions(logger: Logger, shell: str | None, user_only: bool, to_stdout: bool) -> int:
    """
    Generate shell completions and install or print them.

    Args:
        logger: Logger used to report progress.
        shell: Target shell, or None to detect it from $SHELL.
        user_only: Install under the invoking user's home instead of system-wide.
        to_stdout: Print the script instead of writing it anywhere.

    Returns:
        Exit code.
    """
    if not shell:
        shell = _detect_shell()
        if not shell:
            logger.error(
                "Could not tell which shell you use",
                details=f"Name it: noust setup completions --shell {'|'.join(COMPLETION_SHELLS)}",
            )
            return 1

    script = completion_source(shell)

    if to_stdout:
        click.echo(script)
        return 0

    logger.header("Noust Shell Completions")
    logger.key_value("Shell", shell)

    target = _completion_target(shell, user_only)

    if not user_only and os.geteuid() != 0:
        logger.error(
            f"Writing {target} needs root",
            details="Run this with sudo, or use --user-only to install it for yourself.",
        )
        return 1

    try:
        get_fs().write_text(target, script)
    except OSError as e:
        logger.error(
            f"Could not write {target}: {e}",
            details="Run this with sudo, or use --user-only to install it for yourself.",
        )
        return 1

    if not target.exists():
        # A rehearsal. Saying it was installed and then telling the user to
        # source a file that is not there is the lie this seam exists to stop.
        return 0

    logger.success(f"Installed {shell} completions to {target}")
    for line in _completion_instructions(shell, target, user_only):
        logger.info(line)
    return 0


# ---------------------------------------------------------------------------
# setup init
# ---------------------------------------------------------------------------


def _report_current_state(logger: Logger, summary: SetupSummary) -> None:
    """
    Print what is already installed, before anything is changed.

    Args:
        logger: Logger used to report progress.
        summary: System summary from the dependency checker.
    """
    from noust.core.utils import get_system_info

    logger.blank()
    logger.info("Current System Status:")

    sys_info = get_system_info()
    logger.key_value("  OS", sys_info.get("os", "Unknown"))
    logger.key_value("  Kernel", sys_info.get("kernel", "Unknown"))

    webserver = summary["webserver"]
    logger.key_value("  Web Server", webserver if webserver else "not installed")

    if summary["nodejs"]["installed"]:
        logger.key_value("  Node.js", str(summary["nodejs"]["version"]))
        installed_pms = [
            pm for pm, info in summary["nodejs"]["package_managers"].items() if info["installed"]
        ]
        logger.key_value("  Package Managers", ", ".join(installed_pms) if installed_pms else "npm")
    else:
        logger.key_value("  Node.js", "not installed")

    if summary["python"]["installed"]:
        logger.key_value("  Python", str(summary["python"]["version"]))
    else:
        logger.key_value("  Python", "not installed")

    logger.key_value("  Git", "installed" if command_exists("git") else "not installed")
    logger.key_value("  Certbot", "installed" if command_exists("certbot") else "not installed")
    logger.blank()


def normalise_webserver(name: str | None) -> str:
    """
    Translate a detected web server into the name the rest of Noust uses.

    The dependency checker reports the package name it found, "apache2" on
    Debian and "httpd" on Fedora, while the deployers compare against "apache".
    Writing the package name into config.yaml is how a machine ends up
    configured for a web server nothing recognises.

    Args:
        name: What was detected, or None when nothing was.

    Returns:
        "nginx" or "apache".
    """
    if name in ("apache2", "httpd", "apache"):
        return "apache"
    return "nginx"


def _default_choices(summary: SetupSummary) -> dict[str, Any]:
    """
    Build the choices the wizard makes when nobody is there to answer.

    Args:
        summary: System summary from the dependency checker.

    Returns:
        The same shape the prompts return.
    """
    return {
        "install_git": not command_exists("git"),
        "install_webserver": summary["webserver"] is None,
        "webserver_choice": normalise_webserver(summary["webserver"]),
        "install_nodejs": not summary["nodejs"]["installed"],
        "package_managers": ["npm"],
        "install_certbot": not command_exists("certbot"),
        "ssl_email": "",
    }


def _interactive_setup_prompts(summary: SetupSummary) -> dict[str, Any] | None:
    """
    Ask the operator what to install.

    Uses questionary rather than inquirer: inquirer has no package in Debian or
    Ubuntu, so on the distributions Noust targets most this wizard was never
    interactive at all.

    Args:
        summary: System summary from the dependency checker.

    Returns:
        Configuration choices, or None if the operator cancelled.
    """
    import questionary

    answers = _default_choices(summary)

    if not command_exists("git"):
        answers["install_git"] = questionary.confirm(
            "Git is not installed. Install it now?", default=True
        ).ask()
        if answers["install_git"] is None:
            return None

    if summary["webserver"] is None:
        install_webserver = questionary.confirm(
            "No web server found. Install one?", default=True
        ).ask()
        if install_webserver is None:
            return None
        answers["install_webserver"] = install_webserver

        if install_webserver:
            choice = questionary.select(
                "Which web server?",
                choices=[
                    questionary.Choice("Nginx (recommended)", value="nginx"),
                    questionary.Choice("Apache", value="apache"),
                ],
                default="nginx",
            ).ask()
            if choice is None:
                return None
            answers["webserver_choice"] = choice

    if not summary["nodejs"]["installed"]:
        install_nodejs = questionary.confirm(
            "Node.js is not installed. Install it? Required for JavaScript apps.", default=True
        ).ask()
        if install_nodejs is None:
            return None
        answers["install_nodejs"] = install_nodejs

    selected = [
        pm for pm, info in summary["nodejs"]["package_managers"].items() if info["installed"]
    ]
    package_managers = questionary.checkbox(
        "Which package managers should be available? Space to toggle, Enter to confirm.",
        choices=[
            questionary.Choice("npm (ships with Node.js)", value="npm", checked=True),
            questionary.Choice(
                "pnpm (fast, disk efficient)", value="pnpm", checked="pnpm" in selected
            ),
            questionary.Choice("yarn", value="yarn", checked="yarn" in selected),
            questionary.Choice("bun", value="bun", checked="bun" in selected),
        ],
    ).ask()
    if package_managers is None:
        return None
    answers["package_managers"] = package_managers or ["npm"]

    if not command_exists("certbot"):
        install_certbot = questionary.confirm(
            "Certbot is not installed. Install it? Required for HTTPS certificates.", default=True
        ).ask()
        if install_certbot is None:
            return None
        answers["install_certbot"] = install_certbot

    ssl_email = questionary.text(
        "Email for expiry notices from Let's Encrypt (Enter to skip)", default=""
    ).ask()
    if ssl_email is None:
        return None
    answers["ssl_email"] = ssl_email.strip()

    return answers


def _install_node_package_manager(logger: Logger, pm: str) -> str | None:
    """
    Install one Node.js package manager.

    Args:
        logger: Logger used to report progress.
        pm: Package manager name.

    Returns:
        None on success, or a sentence describing the failure.
    """
    if pm == "bun":
        # Bun is not packaged by any distribution Noust targets; its own
        # installer is on the trusted whitelist.
        result = run_trusted_installer("https://bun.sh/install")
    else:
        result = run_command(["npm", "install", "-g", pm])

    if result.success:
        logger.success(f"{pm} installed")
        return None

    reason = (result.stderr or result.stdout).strip().splitlines()
    logger.warning(f"Failed to install {pm}: {reason[-1] if reason else result.exit_code}")
    return f"{pm}: {reason[-1] if reason else f'exit code {result.exit_code}'}"


def _install_dependencies(
    logger: Logger, manager: PackageManager, choices: dict[str, Any]
) -> list[str]:
    """
    Install everything the operator asked for.

    Args:
        logger: Logger used to report progress.
        manager: The detected package manager.
        choices: Answers from the prompts, or the non-interactive defaults.

    Returns:
        One sentence per failure. Empty when everything was installed.
    """
    failures: list[str] = []

    logger.substep(f"Refreshing package lists with {manager.program}...")
    refresh = run_command(list(manager.refresh))
    if not refresh.success:
        # Not fatal: the installs below may still succeed from a stale index,
        # and saying so is more useful than stopping.
        logger.warning(f"Could not refresh package lists ({manager.program})")

    if choices.get("install_git") and not command_exists("git"):
        failure = _install_packages(logger, manager, "Git", ["git"])
        if failure:
            failures.append(failure)

    webserver = choices.get("webserver_choice", "nginx")
    if choices.get("install_webserver"):
        failure = _install_packages(logger, manager, webserver, [webserver])
        if failure:
            failures.append(failure)
        else:
            unit = manager.service_for(webserver)
            run_command(["systemctl", "enable", unit])
            run_command(["systemctl", "start", unit])

    certbot_was_there = command_exists("certbot")
    certbot_ready = certbot_was_there
    if choices.get("install_certbot") and not certbot_ready:
        failure = _install_packages(logger, manager, "Certbot", ["certbot"])
        if failure:
            failures.append(failure)
        certbot_ready = failure is None

    if certbot_ready:
        _install_certbot_plugin(logger, manager, webserver, look=certbot_was_there)

    # Nothing to ask of an nginx that is not there: not installed, or a rehearsal that skipped it.
    if webserver == "nginx" and command_exists("nginx"):
        _make_room_for_long_names(logger)

    return failures


def _make_room_for_long_names(logger: Logger) -> None:
    """
    Raise nginx's table of server names, once, where nobody has.

    A domain longer than the default bucket makes nginx refuse the whole configuration. The
    setting lives in ``http``, so it is written here, once, in a file of its own that http
    includes. What it cannot or should not do is said and goes on: it is not a failed setup.

    Args:
        logger: Logger used to report progress.
    """
    from noust.managers import nginx_hash_bucket as table

    try:
        outcome = table.HashBucket(table.server_manager()).ensure()
    except (NoustError, OSError) as exc:
        logger.warning(f"nginx: {table.DIRECTIVE} was not set, and nothing was changed")
        # nginx's own words, as they came.
        for line in (getattr(exc, "output", "") or str(exc)).splitlines():
            logger.info(line)
        return
    where = outcome.files[0] if outcome.files else ""
    if outcome.action == "written":
        logger.success(f"nginx: {table.DIRECTIVE} set to {table.BUCKET_SIZE} ({where})")
        if not outcome.reloaded:
            logger.info("nginx reads it the next time it reloads")
    elif outcome.action == "would_write":
        logger.info(f"nginx: {table.DIRECTIVE} would be set to {table.BUCKET_SIZE}")
    elif outcome.action == "already":
        logger.info(f"nginx: {table.DIRECTIVE} is already set by Noust ({where})")
    elif outcome.action == "set_elsewhere":
        logger.info(f"nginx: {table.DIRECTIVE} is already set in {where}, which is left alone")
    elif outcome.action == "operator_file":
        logger.warning(
            f"{where} exists and Noust did not write it, so {table.DIRECTIVE} was left alone"
        )
    elif outcome.action == "renewals_first":
        names = ", ".join(Path(name).stem for name in outcome.files)
        logger.warning(
            f"nginx: {table.DIRECTIVE} was left alone. The certbot here renews these "
            f"certificates through nginx and does not read that setting where Noust keeps it, so "
            f"they would stop renewing: {names}. Domains too long for nginx wait for certbot 1.24 "
            "or newer (its snap is); then run noust setup init again"
        )
    elif outcome.action == "unreadable":
        logger.warning(
            f"nginx: its configuration could not be read, so {table.DIRECTIVE} was left alone"
        )
        # nginx's own words, as they came.
        for line in outcome.output.splitlines():
            logger.info(line)


def _install_certbot_plugin(
    logger: Logger, manager: PackageManager, webserver: str, *, look: bool
) -> None:
    """
    Install the certbot plugin of the web server, when certbot lacks it.

    Without it certbot cannot prove a name through the web server that already answers on port
    80, and Noust falls back to webroot with a warning at every issuance. Certbot is often there
    before Noust (the distribution's, or installed by hand) without the plugin, so this does not
    depend on who installed certbot. A plugin that cannot be had is not a failed setup: webroot
    works without it, so this warns, says so, and goes on.

    Args:
        logger: Logger used to report progress.
        manager: The detected package manager.
        webserver: ``nginx`` or ``apache``.
        look: Whether to ask certbot which plugins it has. False for the certbot this run has
            just installed, which comes without any: there is nothing to ask.
    """
    from noust.core.certbot_versions import nginx_plugin_clashes, version_of
    from noust.managers.cert_manager import certbot_lists_plugin

    name = f"certbot-{webserver}"
    # A rehearsal has not installed certbot, so there is no version to read in one.
    if webserver == "nginx" and command_exists("certbot"):
        # The step after this one writes the setting the plugin of an old certbot cannot see.
        found = run_command(["certbot", "--version"], timeout=60)
        version = version_of(f"{found.stdout}\n{found.stderr}")
        if nginx_plugin_clashes(version):
            logger.warning(
                f"The certbot nginx plugin is not installed: certbot {version} does not see the "
                "server_names_hash_bucket_size Noust sets for nginx and would add a second one, "
                "which nginx refuses. Certificates are issued through webroot, which works "
                "without it; certbot 1.24 or newer brings a plugin that reads it"
            )
            return
    if look and certbot_lists_plugin(run_command(["certbot", "plugins"], timeout=60), webserver):
        logger.substep(f"The certbot {webserver} plugin is already installed")
        return
    if not manager.package_for(name):
        logger.warning(
            f"The certbot {webserver} plugin is not packaged for {manager.program}; "
            "certificates are issued through webroot instead, which works without it"
        )
        return
    failure = _install_packages(logger, manager, f"The certbot {webserver} plugin", [name])
    if failure:
        # _install_packages said why; what is left to say is that nothing is lost by it.
        logger.warning("Certificates are issued through webroot meanwhile, which works without it")


def _install_node_environment(
    logger: Logger, manager: PackageManager, choices: dict[str, Any]
) -> list[str]:
    """
    Install Node.js and the requested package managers.

    Args:
        logger: Logger used to report progress.
        manager: The detected package manager.
        choices: Answers from the prompts, or the non-interactive defaults.

    Returns:
        One sentence per failure. Empty when everything was installed.
    """
    failures: list[str] = []

    if choices.get("install_nodejs") and not command_exists("node"):
        logger.substep("Installing Node.js 20.x LTS...")
        setup_result = run_trusted_installer("https://deb.nodesource.com/setup_20.x")
        if setup_result.success:
            failure = _install_packages(logger, manager, "Node.js", ["nodejs"])
            if failure:
                failures.append(failure)
        else:
            logger.warning("Could not add the NodeSource repository")
            failures.append("Node.js: the NodeSource repository could not be added")

    for pm in choices.get("package_managers", ["npm"]):
        if pm == "npm":
            continue  # npm ships with Node.js
        if command_exists(pm):
            logger.substep(f"{pm} already installed")
            continue
        if not command_exists("npm") and pm != "bun":
            failures.append(f"{pm}: npm is not available to install it")
            logger.warning(f"Cannot install {pm}: npm is not available")
            continue
        logger.substep(f"Installing {pm}...")
        failure = _install_node_package_manager(logger, pm)
        if failure:
            failures.append(failure)

    return failures


def _create_directories(logger: Logger) -> list[str]:
    """
    Create the directories a deployment writes into.

    Args:
        logger: Logger used to report progress.

    Returns:
        One sentence per failure. Empty when all directories exist.
    """
    failures: list[str] = []
    fs = get_fs()

    # Served content and logs are deliberately world-readable: the web server's
    # account has to traverse the first, and an operator should be able to tail
    # the second without sudo. The config directory is not, and secure_directory
    # is what enforces that.
    for label, path in (("apps", DEFAULT_APPS_DIR), ("log", DEFAULT_LOG_DIR)):
        logger.substep(f"Creating {label} directory: {path}")
        try:
            fs.make_dir(path, mode=0o755, parents=True)
            if path.is_dir():
                # mkdir's mode is masked by the umask, and a directory left by
                # an earlier run may be anything at all; the web server's
                # account has to be able to traverse this one.
                fs.chmod(path, 0o755)
        except OSError as e:
            logger.warning(f"Failed to create {label} directory: {e}")
            failures.append(f"{path}: {e}")
        else:
            # Report the directory that is there, not the one that was asked
            # for: during a rehearsal the seam creates nothing.
            if path.is_dir():
                logger.success(f"Created {path}")
            else:
                logger.debug(f"{path} was not created")

    if not _create_config_directory(logger, fs=fs):
        failures.append(f"{DEFAULT_CONFIG_PATH.parent}: could not be created privately")

    return failures


def _write_config(logger: Logger, choices: dict[str, Any]) -> list[str]:
    """
    Record the operator's choices in config.yaml.

    Args:
        logger: Logger used to report progress.
        choices: Answers from the prompts, or the non-interactive defaults.

    Returns:
        One sentence per failure. Empty when the file was written.
    """
    from noust.core.config import Config

    existed = DEFAULT_CONFIG_PATH.exists()
    config = Config()

    ssl_email = choices.get("ssl_email", "")
    if ssl_email:
        config.set("ssl.email", ssl_email)
    config.set("webserver", choices.get("webserver_choice", "nginx"))
    # The package managers picked are installed by the wizard; nothing ever
    # read a record of them back, so none is written (nodejs.* is obsolete).

    # save() reports failure by returning False, having logged the reason. An
    # unchecked call is how a wizard ends up announcing a configuration file it
    # never managed to write.
    if not config.save():
        logger.warning(f"Could not save {DEFAULT_CONFIG_PATH}")
        return [f"{DEFAULT_CONFIG_PATH}: could not be written, see the error above"]

    if not DEFAULT_CONFIG_PATH.exists():
        # A rehearsal: the seam refused the write and reported it, so claiming
        # the file was created would contradict what the operator just read.
        logger.debug(f"{DEFAULT_CONFIG_PATH} was not written")
        return []

    logger.success(f"{'Updated' if existed else 'Created'} {DEFAULT_CONFIG_PATH}")
    return []


def _install_man_page(logger: Logger) -> None:
    """
    Copy the man page into place, if one shipped with this install.

    A missing man page is not a setup failure, so nothing here is reported as
    one.

    Args:
        logger: Logger used to report progress.
    """
    destination = MAN_PAGE_DIR / "noust.1"
    sources = [
        Path(__file__).resolve().parents[4] / "man" / "noust.1",
        Path("/usr/local/share/man/man1/noust.1"),
        Path("/usr/share/man/man1/noust.1"),
    ]
    source = next((path for path in sources if path.exists()), None)

    if source is None:
        logger.debug("No man page shipped with this install, skipping")
        return
    if source == destination:
        logger.debug("Man page already installed")
        return

    logger.substep("Installing man page...")
    try:
        # Copied as text rather than with shutil: the seam is what makes a
        # rehearsal leave nothing behind, and a man page is roff source.
        get_fs().write_text(destination, source.read_text(encoding="utf-8"), mode=0o644)
    except (OSError, UnicodeDecodeError) as e:
        logger.debug(f"Could not install the man page: {e}")
        return

    if not destination.exists():
        return

    run_command(["mandb", "-q"])
    logger.success("Man page installed (man noust)")


def _report_final_state(logger: Logger, checker: DependencyChecker, failures: list[str]) -> None:
    """
    Say what the machine looks like now, and what did not work.

    Args:
        logger: Logger used to report progress.
        checker: Dependency checker, re-queried after the installs.
        failures: One sentence per thing that failed.
    """
    logger.blank()
    if failures:
        logger.header("Setup finished with problems")
    else:
        logger.header("Setup complete")
    logger.blank()

    final_summary = checker.get_setup_summary()
    logger.info("Final System Status:")
    if final_summary["webserver"]:
        logger.key_value("  Web Server", str(final_summary["webserver"]))
    if command_exists("node"):
        logger.key_value("  Node.js", str(checker.get_version("node")))
        installed = [pm for pm in ("npm", "pnpm", "yarn", "bun") if command_exists(pm)]
        logger.key_value("  Package Managers", ", ".join(installed))
    if command_exists("certbot"):
        logger.key_value("  SSL (Certbot)", "ready")
    if command_exists("git"):
        logger.key_value("  Git", "ready")

    logger.blank()
    if failures:
        logger.error(f"{len(failures)} step(s) did not complete:")
        for failure in failures:
            logger.list_item(failure)
        logger.blank()
        logger.info("Fix the causes above and run 'sudo noust setup init' again.")
        logger.blank()
        return

    logger.info("Next steps:")
    logger.info("  1. Deploy your first app: noust create -d example.com -s <git-url> -t nextjs")
    logger.info("  2. Set up SSH for Git: noust setup ssh --generate")
    logger.info("  3. Install shell completions: noust setup completions")
    logger.info("  4. Run diagnostics: noust setup doctor")
    logger.blank()


def _run_init(logger: Logger, assume_defaults: bool) -> int:
    """
    Prepare this machine for deployments.

    Args:
        logger: Logger used to report progress.
        assume_defaults: Install the defaults without asking anything.

    Returns:
        Exit code. Non-zero when any step failed, so a provisioning script that
        checks the status sees the truth.
    """
    if os.geteuid() != 0:
        logger.error(
            "Initial setup needs root",
            details="Run: sudo noust setup init",
        )
        return 1

    manager = detect_package_manager()
    if manager is None:
        supported = ", ".join(pm.program for pm in PACKAGE_MANAGERS)
        logger.error(
            "No supported package manager on this system",
            details=(
                f"Noust installs software with one of: {supported}. "
                "Install nginx, git, certbot and Node.js by hand, then run "
                "'noust setup doctor' to confirm."
            ),
        )
        return 1

    logger.header("Noust Initial Setup")
    logger.info("This prepares the machine for deploying web applications.")
    logger.key_value("Package manager", manager.program)
    logger.blank()

    from noust.core.dependencies import DependencyChecker

    checker = DependencyChecker(verbose=logger.verbose)

    logger.step(1, 6, "Analyzing system requirements")
    summary = checker.get_setup_summary()
    _report_current_state(logger, summary)

    if assume_defaults:
        logger.step(2, 6, "Using default configuration")
        choices = _default_choices(summary)
    else:
        logger.step(2, 6, "Configuration options")
        answers = _interactive_setup_prompts(summary)
        if answers is None:
            logger.info("Setup cancelled")
            return 130
        choices = answers

    failures: list[str] = []

    logger.step(3, 6, "Installing system dependencies")
    failures += _install_dependencies(logger, manager, choices)

    logger.step(4, 6, "Setting up the Node.js environment")
    failures += _install_node_environment(logger, manager, choices)

    logger.step(5, 6, "Creating Noust directories")
    failures += _create_directories(logger)

    logger.step(6, 6, "Writing the configuration file")
    failures += _write_config(logger, choices)
    _install_man_page(logger)

    _report_final_state(logger, checker, failures)
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# setup permissions
# ---------------------------------------------------------------------------


def _run_permissions(logger: Logger) -> int:
    """
    Check that Noust can write where it needs to.

    Args:
        logger: Logger used to report progress.

    Returns:
        Exit code.
    """
    logger.header("Noust Permissions Check")
    logger.blank()

    issues: list[str] = []

    for label, path in (("Apps", DEFAULT_APPS_DIR), ("Log", DEFAULT_LOG_DIR)):
        if not path.exists():
            logger.warning(f"{label} directory does not exist: {path}")
            issues.append(str(path))
        elif os.access(path, os.W_OK):
            logger.success(f"{label} directory writable: {path}")
        else:
            logger.warning(f"{label} directory not writable: {path}")
            issues.append(str(path))

    # The config directory holds credentials, so "too open" is as much a problem
    # as "not readable": Noust runs as root and nothing else needs to read it.
    config_dir = DEFAULT_CONFIG_PATH.parent
    if config_dir.exists():
        if not os.access(config_dir, os.R_OK):
            logger.warning(f"Config directory not readable: {config_dir}")
            issues.append(str(config_dir))
        elif config_dir.stat().st_mode & 0o077:
            logger.warning(
                f"Config directory exposes credentials to other accounts: {config_dir} "
                f"(expected mode {SECRET_DIR_MODE:o})"
            )
            issues.append(str(config_dir))
        else:
            logger.success(f"Config directory readable: {config_dir}")

    nginx_available = Path("/etc/nginx/sites-available")
    if nginx_available.exists():
        if os.access(nginx_available, os.W_OK):
            logger.success("Nginx sites-available writable")
        else:
            logger.info("Nginx sites-available requires root")

    systemd_dir = Path("/etc/systemd/system")
    if systemd_dir.exists():
        if os.access(systemd_dir, os.W_OK):
            logger.success("Systemd directory writable")
        else:
            logger.info("Systemd directory requires root")

    logger.blank()

    if issues:
        logger.warning("Some directories need to be created or have their permissions fixed")
        logger.info("Run: sudo noust setup init")
    else:
        logger.success("All permissions OK")
        logger.info("Note: changing nginx or systemd still requires root")

    return 0


# ---------------------------------------------------------------------------
# setup ssh
# ---------------------------------------------------------------------------


def _print_public_key(logger: Logger, public_key: str) -> None:
    """
    Show a public key with the lines that make it easy to copy.

    Args:
        logger: Logger used to report progress.
        public_key: The key material.
    """
    logger.blank()
    click.echo("-" * 70)
    click.echo(public_key)
    click.echo("-" * 70)
    logger.blank()


def _run_ssh(
    logger: Logger, generate: bool, key_type: str, show: bool, test_host: str | None
) -> int:
    """
    Set up or inspect the SSH key Noust clones private repositories with.

    Args:
        logger: Logger used to report progress.
        generate: Create a key when none exists.
        key_type: Key algorithm to generate.
        show: Print the public key.
        test_host: Host to open a test connection to, such as github.com.

    Returns:
        Exit code.
    """
    from noust.validators.ssh import (
        generate_ssh_key,
        get_all_ssh_keys,
        get_public_key,
        get_ssh_directory,
        ssh_key_exists,
        test_ssh_connection,
    )

    logger.header("Noust SSH Setup")
    logger.blank()

    key_exists, key_path = ssh_key_exists()
    logger.key_value("SSH Directory", str(get_ssh_directory()))

    if key_exists:
        logger.key_value("SSH Key Found", str(key_path))
        all_keys = get_all_ssh_keys()
        if len(all_keys) > 1:
            logger.key_value("Additional Keys", ", ".join(str(k.name) for k in all_keys[1:]))
    else:
        logger.key_value("SSH Key Found", "None")

    logger.blank()

    if not key_exists:
        if not generate:
            logger.error(
                "No SSH key on this system",
                details=(
                    "Create one with: noust setup ssh --generate\n"
                    f"Or by hand with: ssh-keygen -t {key_type}"
                ),
            )
            return 1

        logger.step(1, 3, "Generating SSH key")
        success, new_key_path, message = generate_ssh_key(
            key_type=key_type,
            comment=f"noust@{os.uname().nodename}",
        )
        if not success or new_key_path is None:
            logger.error(message)
            return 1

        logger.success(f"SSH key generated: {new_key_path}")
        key_path = new_key_path
        key_exists = True

    public_key = get_public_key(key_path)

    if show or generate:
        if public_key:
            logger.info("Your public SSH key:")
            _print_public_key(logger, public_key)
            logger.info("Add this key to your Git provider:")
            logger.blank()
            logger.info("  GitHub:    https://github.com/settings/keys")
            logger.info("  GitLab:    https://gitlab.com/-/user_settings/ssh_keys")
            logger.info("  Bitbucket: https://bitbucket.org/account/settings/ssh-keys/")
            logger.blank()
        else:
            logger.warning("Could not read the public key")

    if test_host:
        logger.info(f"Testing SSH connection to {test_host}...")
        success, message = test_ssh_connection(test_host)
        if success:
            logger.success(f"SSH connection to {test_host} works")
            return 0

        logger.error(
            f"SSH connection to {test_host} failed: {message}",
            details=f"Add the public key below to the account you clone with on {test_host}.",
        )
        if public_key:
            _print_public_key(logger, public_key)
        return 1

    if not show:
        logger.success("SSH key is configured")
        logger.blank()
        logger.info("Useful commands:")
        logger.info("  noust setup ssh --show              Show your public key")
        logger.info("  noust setup ssh --test github.com   Test the connection")

    return 0


# ---------------------------------------------------------------------------
# setup doctor
# ---------------------------------------------------------------------------


def _doctor_environment() -> setup_doctor.DoctorEnvironment:
    """
    Describe this machine to the doctor with the names this module is tested through.

    Returns:
        The environment: the install command of the package manager found here, and the
        directories and programs as this module sees them.
    """
    manager = detect_package_manager()
    return setup_doctor.DoctorEnvironment(
        command_exists=command_exists,
        run=run_command,
        install_hint=" ".join(manager.install) if manager else "",
        apps_dir=DEFAULT_APPS_DIR,
        log_dir=DEFAULT_LOG_DIR,
        config_path=DEFAULT_CONFIG_PATH,
        include_ssh=True,
    )


def _print_doctor_section(logger: Logger, section: setup_doctor.DoctorSection) -> int:
    """
    Draw one section of the doctor's report.

    Args:
        logger: Logger used to report progress.
        section: The section.

    Returns:
        How many of its items are warnings that count towards the summary.
    """
    logger.section(section.title)
    writers: dict[str, Callable[[str], None]] = {
        "ok": logger.success,
        "info": logger.info,
        "warn": logger.warning,
        "fail": logger.error,
    }
    counted = 0
    for item in section.items:
        writers[item.status](item.text)
        if item.status == "warn" and item.counted:
            counted += 1
        if item.fix:
            logger.info(f"  Fix: {item.fix}")
        for note in item.notes:
            logger.info(f"  {note}")
    if section.explain and any(item.status == "warn" for item in section.items):
        logger.info(f"  {section.explain}")
    logger.blank()
    return counted


def _run_doctor(logger: Logger) -> int:
    """
    Check everything a deployment depends on and say how to fix what is broken.

    The checks are :func:`noust.managers.setup_doctor.collect`, which the console shows too;
    this only draws them.

    Args:
        logger: Logger used to report progress.

    Returns:
        Exit code. Non-zero when something is missing that deployments need.
    """
    logger.header("Noust System Diagnostics")
    logger.blank()

    report = setup_doctor.collect(_doctor_environment())
    for section in report.sections:
        _print_doctor_section(logger, section)

    issues, warnings = report.issues, report.warnings
    logger.section("Summary")
    if not issues and not warnings:
        logger.success("All checks passed. This machine is ready for deployments.")
    elif not issues:
        logger.warning(f"{warnings} warning(s). Deployments will work, some features will not.")
    else:
        logger.error(f"{issues} issue(s) and {warnings} warning(s) found.")
        logger.info("Run 'sudo noust setup init' to fix most of these automatically.")
    logger.blank()

    return 0 if issues == 0 else 1


def _report_platform(logger: Logger) -> int:
    """
    Say where this machine stands against the platforms Noust declares.

    A release outside the table is a warning, not an issue: a server that
    already runs Noust is not made unusable by the table having no position on
    it, but nothing was tested there and the operator should know before a
    deployment depends on it (``docs/PLATFORMS.md``).

    Args:
        logger: Logger used to report progress.

    Returns:
        How many warnings it raised.
    """
    return _print_doctor_section(logger, setup_doctor.platform_section())


# ---------------------------------------------------------------------------
# argparse bridge
# ---------------------------------------------------------------------------


def _run_railpack(logger: Logger, *, force: bool) -> int:
    """
    Install the pinned, checksum-verified Railpack release.

    Args:
        logger: Logger of the command.
        force: Install it again even when that version is already there.

    Returns:
        Exit code.

    Raises:
        NoustError: The download, its checksum or the install failed.
    """
    from noust.core.store import get_store
    from noust.managers.railpack import RailpackInstaller

    logger.header("Railpack")
    installer = RailpackInstaller(
        logger=logger, work_dir=get_store().db_path.parent / "downloads" / "railpack"
    )
    outcome = installer.install(force=force)
    if outcome.changed:
        logger.info(
            "Container applications built with --builder railpack need no Dockerfile now: "
            "noust create --type container --builder railpack -d DOMAIN -s REPOSITORY"
        )
    return 0


def handle_setup(args: Namespace) -> int:
    """
    Dispatch a setup action parsed by argparse.

    Kept while the argparse parser is still wired up; both entry points call the
    same functions, so there is one implementation of each action.

    Args:
        args: Parsed arguments.

    Returns:
        Exit code.
    """
    logger = Logger(verbose=getattr(args, "verbose", False))
    action = getattr(args, "action", None)

    try:
        if action == "completions":
            return _run_completions(
                logger,
                shell=getattr(args, "shell", None),
                user_only=getattr(args, "user_only", False),
                to_stdout=False,
            )
        if action == "init":
            return _run_init(logger, assume_defaults=not _prompts_possible())
        if action == "permissions":
            return _run_permissions(logger)
        if action == "ssh":
            return _run_ssh(
                logger,
                generate=getattr(args, "generate", False),
                key_type=getattr(args, "key_type", "ed25519"),
                show=getattr(args, "show", False),
                test_host=getattr(args, "test_host", None),
            )
        if action == "doctor":
            return _run_doctor(logger)
        if action == "railpack":
            return _run_railpack(logger, force=getattr(args, "force", False))
    except NoustError as e:
        logger.error(str(e), details=e.details or "")
        return 1

    print(f"Unknown action: {action}", file=sys.stderr)
    return 1


# ---------------------------------------------------------------------------
# Click commands
# ---------------------------------------------------------------------------


@click.group("setup", cls=NoustGroup)
@global_flags
def cli() -> None:
    """Prepare this server, and check that it stayed prepared."""


@cli.command("init")
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    help="Take the defaults instead of asking. Use this in provisioning scripts.",
)
@global_flags
@pass_context
def init(ctx: Context, yes: bool) -> None:
    """
    Install what deployments need and create Noust's directories.

    Needs root: it installs packages, writes to /etc and to /var.
    """
    _exit(_run_init(ctx.logger, assume_defaults=yes or not _prompts_possible()))


@cli.command("completions")
@click.option(
    "-s",
    "--shell",
    type=click.Choice(COMPLETION_SHELLS),
    help="Shell to generate for. Detected from $SHELL when omitted.",
)
@click.option(
    "-u",
    "--user-only",
    is_flag=True,
    help="Install for the current user instead of system-wide. Needs no root.",
)
@click.option(
    "--stdout",
    "to_stdout",
    is_flag=True,
    help="Print the script instead of installing it, to pipe or inspect.",
)
@global_flags
@pass_context
def completions(ctx: Context, shell: str | None, user_only: bool, to_stdout: bool) -> None:
    """
    Install tab completion for noust.

    The script is generated from the command tree, so it never falls behind the
    commands it completes.
    """
    _exit(_run_completions(ctx.logger, shell=shell, user_only=user_only, to_stdout=to_stdout))


@cli.command("permissions")
@global_flags
@pass_context
def permissions(ctx: Context) -> None:
    """Check that Noust can write to the directories it owns."""
    _exit(_run_permissions(ctx.logger))


@cli.command("ssh")
@click.option("-g", "--generate", is_flag=True, help="Create a key if this machine has none.")
@click.option(
    "-t",
    "--type",
    "key_type",
    type=click.Choice(["ed25519", "rsa", "ecdsa"]),
    default="ed25519",
    show_default=True,
    help="Algorithm to generate the key with.",
)
@click.option("-T", "--test", "test_host", metavar="HOST", help="Try to connect to a Git host.")
@click.option("-S", "--show", is_flag=True, help="Print the public key to add to your Git host.")
@global_flags
@pass_context
def ssh(ctx: Context, generate: bool, key_type: str, test_host: str | None, show: bool) -> None:
    """
    Set up the SSH key Noust clones private repositories with.

    With no options it reports what is already configured.
    """
    _exit(
        _run_ssh(
            ctx.logger,
            generate=generate,
            key_type=key_type,
            show=show,
            test_host=test_host,
        )
    )


@cli.command("doctor")
@global_flags
@pass_context
def doctor(ctx: Context) -> None:
    """
    Diagnose this machine and say how to fix what is wrong.

    Exits non-zero when something deployments depend on is missing.
    """
    _exit(_run_doctor(ctx.logger))


def _run_rename(logger: Logger) -> int:
    """
    Finish the renaming 4.0 begins, as far as it can be finished without restarting anything.

    Args:
        logger: Logger used to report progress.

    Returns:
        Exit code: 1 when a step failed, 0 otherwise (what was kept on purpose is not a failure).
    """
    from noust.managers import name_migration

    logger.header("Renaming what Noust keeps")
    failed = False
    for outcome in name_migration.NameMigration().run():
        logger.section(outcome.step)
        for item in outcome.changed:
            logger.success(item)
        for item in outcome.kept:
            logger.warning(item)
        for item in outcome.failed:
            logger.error(item)
            failed = True
        if not (outcome.changed or outcome.kept or outcome.failed):
            logger.info("Nothing to rename")
    kept = name_migration.NameMigration().findings()
    waiting = [finding for finding in kept if finding.waits_for_operator]
    if waiting:
        logger.blank()
        logger.warning("These wait for you; Noust never edits what somebody else wrote:")
        for finding in waiting:
            logger.info(f"  {finding.text}")
            for note in finding.notes:
                logger.info(f"    {note}")
            if finding.fix:
                logger.info(f"    Fix: {finding.fix}")
    return 1 if failed else 0


@cli.command("rename")
@global_flags
@pass_context
def rename(ctx: Context) -> None:
    """
    Finish the renaming that 4.0 begins, without restarting anything.

    Renames what Noust holds and nothing needs to stop for: the upstream names of blue/green
    and Compose relays (not those a site you wrote still names: it says which line to change),
    the files in each application's tree, the read-only accounts of the databases, the image
    tags of Compose stacks, and the first line of the sites and units written before 3.0.
    Units are renamed by their application's next update, backups by the next backup.
    Safe to repeat.
    """
    _exit(_run_rename(ctx.logger))


def _run_compose_gate(logger: Logger, *, only: str | None, remove: bool) -> int:
    """
    Bring the Compose stacks under the check of their start, or take it out of their units.

    Args:
        logger: Logger used to report progress.
        only: One application's domain; every stack when None.
        remove: Take the gate out of the units instead.

    Returns:
        Exit code: 1 when a stack was left as it was (and it says why), 0 otherwise.
    """
    from noust.deployers import compose_upgrade

    if remove:
        changed = compose_upgrade.remove_gates(
            only=only, on_each=lambda domain: logger.success(domain)
        )
        logger.info(
            f"The unit of {len(changed)} stack(s) no longer runs the check."
            if changed
            else "No unit of a stack runs the check."
        )
        return 0
    waiting = 0
    without = 0
    outcomes = compose_upgrade.bring_up_to_date(only=only)
    for outcome in outcomes:
        if outcome.state == "overridden":
            without += 1
            replaced = outcome.directives == ("ExecStart=",)
            logger.warning(
                f"{outcome.domain}: "
                + ("unit written with the check, but " if outcome.unit else "")
                + (
                    f"an addition of the unit ({outcome.detail}) replaces what it starts, so the "
                    "stack starts something Noust did not write and judge. "
                    if replaced
                    else f"an addition of the unit ({outcome.detail}) takes it away, so the stack "
                    "starts without it. "
                )
                + "Noust never changes an addition of yours: noust health says what to do"
            )
        elif outcome.state == "edited":
            without += 1
            logger.warning(
                f"{outcome.domain}: its unit has the '# Generated by Noust' line but its start is "
                f"not the one Noust writes ({outcome.detail}), so Noust puts no check in front of it "
                "and leaves the unit as it is; noust health says what to do"
            )
        elif outcome.state == "unverified":
            waiting += 1
            logger.warning(
                f"{outcome.domain}: could not tell whether systemd runs the check: {outcome.detail}"
            )
        elif outcome.state == "pending":
            waiting += 1
            logger.warning(f"{outcome.domain}: left as it was. {outcome.detail}")
        elif outcome.state == "busy":
            waiting += 1
            logger.warning(f"{outcome.domain}: busy with another operation; run it again")
        elif outcome.state == "done":
            logger.success(
                f"{outcome.domain}: "
                + ("record written" if outcome.recorded else "record already there")
                + (
                    " from its containers (Compose could not resolve its file)"
                    if outcome.containers
                    else ""
                )
                + (
                    (
                        ", unit written with the check"
                        if outcome.check_written
                        else ", unit rewritten"
                    )
                    if outcome.unit
                    else ", unit as it was"
                )
                + (
                    (", and" if outcome.check_written else ",")
                    + " the line that pulled images at every start (before 3.2.1) taken out"
                    if outcome.pull_removed
                    else ""
                )
            )
        elif outcome.state == "own":
            without += 1
            logger.info(
                f"{outcome.domain}: its unit is yours (it has no '# Generated by Noust' line), so "
                "Noust writes nothing into it and systemd starts it without the check; what Noust "
                "starts itself is judged all the same"
            )
        else:
            logger.info(f"{outcome.domain}: already under the check")
    if not outcomes:
        logger.info("No Docker Compose stack is deployed here.")
    if without:
        logger.warning(
            f"{without} stack(s) start without the check, because their unit is yours, an addition "
            "of it takes the check away or replaces what it starts, or its start is not the one Noust "
            "writes; noust health lists them and says what to do"
        )
    return 1 if waiting else 0


@cli.command("compose-gate")
@click.option("--app", "only", metavar="DOMAIN", help="Only this application.")
@click.option(
    "--remove",
    is_flag=True,
    help="Take the check out of the units (going back to a release before 4.3, and removing Noust, need it).",
)
@global_flags
@pass_context
def compose_gate_command(ctx: Context, only: str | None, remove: bool) -> None:
    """
    Hold the start of every Compose stack to what was judged, without starting anything.

    What a server that updated to 4.3 does by itself (the package runs it, and the console runs it
    again every ten minutes for the stacks it could not resolve): for each stack,
    writes down what it runs with today and what its containers have (so that it goes on starting),
    and only then writes its unit with the check in it and runs daemon-reload. Nothing is started,
    stopped or recreated. A stack that cannot be resolved is left as it was and the reason is said.
    Safe to repeat. A unit its operator made theirs (it has no '# Generated by Noust' line) is
    never rewritten, so it gets no check. With --remove it takes the check out of the units again,
    also of those, since the line is Noust's: the package's removal runs it, and so should you
    before a pip uninstall (the line lets a start through where Noust is gone, so nothing stops
    starting either way).
    """
    _exit(_run_compose_gate(ctx.logger, only=only, remove=remove))


def _run_units(logger: Logger, *, remove: bool = False) -> int:
    """
    Write again what an earlier version left in Noust's units, starting and stopping nothing.

    Args:
        logger: Where to report.
        remove: Load every application's file directly again, before going back to a version
            earlier than 4.4.

    Returns:
        0: what was written is said.
    """
    from noust.managers.unit_upgrade import bring_up_to_date

    written = bring_up_to_date(remove=remove)
    for name in written.settled:
        logger.success(f"one-time task {name}: it records how it ended from a unit of its own")
    for name in written.guarded:
        how = "directly, as before 4.4" if remove else "through a copy read as its owner"
        logger.success(f"{name}: loads the application's variables {how}")
    if written.settled or written.guarded:
        logger.info("Each unit uses what it was written with from its next start.")
    else:
        logger.info("Every unit of Noust's was already written this way.")
    for unit, source, reason in written.unreadable:
        logger.warning(f"{unit} will not start until {source} is put right: {reason}")
    sites = written.sites
    for domain in sites.sites:
        if remove:
            logger.success(f"site of {domain}: checks links from the directory it serves down")
        else:
            logger.success(f"site of {domain}: follows a link only to what the link's owner owns")
    if sites.links:
        logger.success(
            f"{len(sites.links)} link(s) of Noust's given to the owner of what they lead into"
        )
    for server, said in sites.refused.items():
        logger.warning(f"{server} refused the sites written again, so they were put back:\n{said}")
    for domain, reason in sites.unreadable:
        logger.warning(f"The site of {domain} was left as it is: {reason}")
    return 0


@cli.command("units")
@click.option(
    "--remove",
    is_flag=True,
    help="Load each application's .env directly again and check a site's links from the directory "
    "it serves down (before going back to a version before 4.4).",
)
@global_flags
@pass_context
def units_command(ctx: Context, remove: bool) -> None:
    """
    Write again, without starting or stopping anything, what an earlier version left in its units.

    An application's .env is loaded through a copy made as the account that owns it, never read by
    systemd as root, and a one-time task records how it ended from a unit of its own. The sites
    Noust wrote follow a link under an application's directory only to what the link's owner owns
    (tested, then reloaded). The package runs this on every upgrade and the console when it starts.
    Safe to repeat. Run it with --remove before going back to a version earlier than 4.4.
    """
    _exit(_run_units(ctx.logger, remove=remove))


def _run_retire_links(logger: Logger, *, rehearsal: bool) -> int:
    """
    Retire the links the 3.x upgrade left under the product's old names.

    Args:
        logger: Where to report.
        rehearsal: Whether this is a ``--dry-run``: say what would go, remove nothing.

    Returns:
        0: a link that stays, and why, is a result and not a failure.
    """
    outcomes = retired_names.retire_links()
    if not outcomes:
        logger.info("Nothing to retire: 3.x left no link under the old names on this server.")
        return 0
    for outcome in outcomes:
        if outcome.retired:
            label = "would retire" if rehearsal else "retired"
            logger.check(label, f"{outcome.link}: {outcome.reason}", "ok")
        else:
            logger.check("kept", f"{outcome.link}: {outcome.reason}", "info")
    return 0


@cli.command("retire-links")
@global_flags
@pass_context
def retire_links(ctx: Context) -> None:
    """
    Remove the links an upgrade to 3.0 left under the product's old names.

    Only a link that points exactly where 3.x pointed it, whose target is there and
    that neither the configuration, an nginx site nor the store names is removed.
    A real file or directory is never touched, and each link that stays says why.
    Package upgrades run this by themselves; run it by hand after a pip install.

    With --dry-run it only says what it would do.
    """
    _exit(_run_retire_links(ctx.logger, rehearsal=ctx.dry_run))


def _run_move_store(logger: Logger, *, yes: bool, rehearsal: bool) -> int:
    """
    Move the store to the state directory, after showing what that is and asking.

    Args:
        logger: Where to report.
        yes: Go on without asking.
        rehearsal: Whether this is a ``--dry-run``: say what would be done, write nothing.

    Returns:
        0 when it was moved, rehearsed or there was nothing to move; 1 when the operator said no.

    Raises:
        SetupError: A refusal, with how to go on; or a step that failed after what had been
            written was undone.
    """
    from noust.managers import store_location

    mover = store_location.StoreMover(logger=logger)
    logger.header("Moving Noust's store")
    plan = mover.plan()
    logger.info(f"From {plan.source} to {plan.destination}")
    logger.info(
        f"{plan.files} file(s), {plan.size // 1024} KiB; {plan.secrets} secret(s) are sealed "
        f"again under the key of {plan.destination.parent}"
    )
    if plan.orphan is not None:
        logger.info(f"The empty file {plan.orphan} is replaced by the store")
    if rehearsal:
        logger.info(
            "It would stop the console, the monitor and the timers, keep a copy of both folders "
            "and both keys, copy, check, switch the store and start them again. Nothing was done."
        )
        return 0
    if not yes:
        if not _prompts_possible():
            raise SetupError(
                "This stops the console and the monitor while it moves the store",
                details="Run it again with --yes, or from a terminal to be asked.",
            )
        if not click.confirm("Stop what writes to the store and move it?", default=False):
            logger.info("Nothing was changed.")
            return 1
    result = mover.move(plan)
    logger.success(f"The store is in {plan.destination.parent}")
    if result.safety_copy is not None:
        logger.info(f"A copy of what was there is in {result.safety_copy}")
    for note in result.notes:
        logger.info(note)
    return 0


@cli.command("move-store")
@click.option(
    "-y", "--yes", is_flag=True, help="Do not ask before stopping what writes to the store."
)
@global_flags
@pass_context
def move_store(ctx: Context, yes: bool) -> None:
    """
    Move Noust's store to the state directory, with everything that lives beside it.

    For a server whose store never left ~/.local/share/noust (the doctor says so). The whole
    folder moves: the secrets are sealed again under the key of the state directory, since the
    key they are sealed under lives beside the store and a copied file would be ciphertext
    nothing opens. The console, the monitor and the timers stop while it runs; a copy of both
    folders and both keys is kept first; the copy is checked before the store is switched, and
    anything that fails is undone. The old store file is renamed, not deleted. Needs root.

    With --dry-run it only says what it would do.
    """
    _exit(_run_move_store(ctx.logger, yes=yes, rehearsal=ctx.dry_run))


@cli.command("railpack")
@click.option(
    "--force",
    is_flag=True,
    help="Install the pinned release again even when this version is already installed.",
)
@global_flags
@pass_context
def railpack(ctx: Context, force: bool) -> None:
    """
    Install Railpack, so container applications can be built without a Dockerfile.

    Downloads the one release this version of Noust pins, over HTTPS, checks it
    against the SHA-256 that release publishes, and installs it at
    /usr/local/bin/railpack. Nothing that fails its checksum is installed.
    """
    _exit(_run_railpack(ctx.logger, force=force))
