# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Checks that run before a deployment is allowed to start.

Validating the machine is not the deployer's job; the deployer only needs the
answer. Each check returns the problems it found, so a run reports every issue
at once rather than failing on the first one and hiding the other three.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from noust.core.exceptions import NoustError
from noust.core.runner import CommandRunner
from noust.core.store import App, NoustStore, get_store, runs_as_instances
from noust.managers import source_reach
from noust.managers.source_manager import (
    GIT_AUTH_FAILURE_MESSAGE,
    SourceManager,
    git_auth_fix,
    git_environment,
    is_git_auth_failure,
    split_url_credentials,
)
from noust.validators import port as port_validator
from noust.validators.source import is_archive_url
from noust.validators.ssh import is_ssh_url

#: A repository probe answers in seconds or is not going to answer.
GIT_PROBE_TIMEOUT = 30

#: Below this, a build fails halfway through with a confusing error instead of
#: an out-of-space one.
MINIMUM_FREE_GB = 1.0

_GIT_SCHEMES = ("https://", "http://", "git://", "ssh://")


def missing_programs(runner: CommandRunner, programs: list[str]) -> list[str]:
    """
    Report which of the required programs are not installed.

    Args:
        runner: Runner whose PATH lookup decides.
        programs: Executable names the deployment needs.

    Returns:
        The names that were not found.
    """
    return [program for program in programs if not runner.exists(program)]


def repository_unreachable(
    runner: CommandRunner, source: str, domain: str | None = None
) -> list[str]:
    """
    Check that a git source can be reached with the current credentials.

    Args:
        runner: Runner used to invoke git.
        source: Source URL or local path. Local paths are not probed.
        domain: The application it is for.

    Returns:
        The problems found, empty when the repository answers.

    Raises:
        SourceError: The host may not be reached (:mod:`noust.managers.source_reach`), or the
            repository is not one a team was given.
    """
    # An archive URL (a recipe's release tarball, say) is downloaded, not
    # cloned: ls-remote would call it an unreachable repository.
    if not (source.startswith(_GIT_SCHEMES) or is_ssh_url(source)) or is_archive_url(source):
        return []

    # Run from a directory that is certain to exist. After `noust delete` the
    # operator's shell is often still sitting in the directory that was just
    # removed; the child would inherit that cwd and git would abort with
    # "Unable to read current working directory", which surfaced as an opaque
    # "Repository not accessible" even when the credentials were fine.
    safe_cwd = Path.home() if Path.home().exists() else Path("/")

    bare, auth = split_url_credentials(source.split("#", 1)[0])
    manager = SourceManager(runner=runner, domain=domain)
    args = ["ls-remote", "--exit-code", bare]
    with source_reach.open_way(manager, args, None) as way:
        # What will sign the clone in signs in the probe too: a repository only a token reaches is
        # not "not accessible".
        env = {**git_environment(), **(auth or source_reach.sign_in(manager, way, None, 0))}
        probe = runner.run(
            ["git", *args],
            cwd=safe_cwd,
            env=way.environment(env) if way is not None else env,
            timeout=GIT_PROBE_TIMEOUT,
        )
        probe = way.read(probe) if way is not None else probe
    if probe.success:
        return []

    if is_git_auth_failure(probe.stderr or ""):
        refused = source_reach.refused(bare, domain, probe)
        if refused is not None:
            raise refused
    # git's own first line says what went wrong. Repeating it beats replacing
    # it with a summary that is true of half a dozen different causes.
    detail = next(iter((probe.stderr or "").strip().splitlines()), "")
    issues = [
        f"Repository not accessible: {bare} ({detail})"
        if detail
        else f"Repository not accessible: {bare}"
    ]
    if is_git_auth_failure(probe.stderr or ""):
        issues.append(f"{GIT_AUTH_FAILURE_MESSAGE}. {git_auth_fix(bare)}")
    if "Permission denied" in str(probe.stderr):
        issues.append("Check SSH key configuration: noust setup ssh --test")
    return issues


def insufficient_disk_space(directory: Path) -> list[str]:
    """
    Check that there is room to clone and build.

    Args:
        directory: Directory the application will be written to.

    Returns:
        The problems found, empty when there is room or the check is impossible.
    """
    if not directory.exists():
        return []
    try:
        free_gb = shutil.disk_usage(str(directory)).free / (1024**3)
    except OSError:
        # An unreadable mount point is not evidence of a full disk.
        return []
    if free_gb < MINIMUM_FREE_GB:
        return [f"Insufficient disk space: {free_gb:.1f}GB free (need 1GB minimum)"]
    return []


def over_disk_limit(app: App | None, runner: CommandRunner) -> list[str]:
    """
    Check that an application is not over the disk limit it was given.

    Args:
        app: The application's row; None for a first deploy, which has no limit yet.
        runner: Runner ``du`` goes through.

    Returns:
        The problems found, empty when it has no limit or is under it.
    """
    from noust.managers.app_disk import deploy_refusal

    return deploy_refusal(app, runner=runner)


def port_taken(
    port: int, *, allowed_owner_port: int | None, store: NoustStore | None = None
) -> list[str]:
    """
    Check that nothing else listens on the port, and that no other application owns it.

    Args:
        port: Port the application will bind.
        allowed_owner_port: Port recorded for the app being redeployed. When it
            matches, the listener is this application's own previous process.
        store: Where the applications are read. Defaults to the process-wide
            store.

    Returns:
        The problems found, empty when the port is free or ours.
    """
    if allowed_owner_port == port:
        return []
    issues = [] if port_validator.is_port_available(port) else [f"Port {port} is already in use"]
    return issues + port_owned_by_app(port, store=store if store is not None else get_store())


def port_owned_by_app(port: int, *, store: NoustStore) -> list[str]:
    """
    Check that the port is not an application's, whether or not it listens now.

    A stopped application, and the idle instance of one in zero-downtime
    mode, listen on nothing and still own their port: an application given
    it would answer the other's health gate, which then switches the other
    domain to it. The automatic port choice skips these ports; this refuses
    them when one is asked for. The caller leaves out the port the
    application being redeployed already has.

    Args:
        port: Port the application will bind.
        store: Where the applications are read.

    Returns:
        The problems found, empty when no application owns the port.
    """
    # Imported here: the blue/green engine imports the deployers' helpers.
    from noust.deployers.bluegreen import GREEN, color_port, ports_of

    for owner in store.list_apps():
        if port not in ports_of(owner):
            continue
        idle = runs_as_instances(owner) and port == color_port(owner, GREEN) and port != owner.port
        role = " (its green instance's, in zero-downtime mode)" if idle else ""
        return [
            f"Port {port} belongs to {owner.domain}{role}. Choose another port, or leave it "
            "out to have a free one chosen"
        ]
    return []


def webserver_down(manager: object, name: str) -> list[str]:
    """
    Check that the web server the site will be added to is running.

    Args:
        manager: Nginx or Apache manager.
        name: Web server name, for the message.

    Returns:
        The problems found, empty when it is running or cannot be queried.
    """
    try:
        running = bool(manager.is_running())  # type: ignore[attr-defined]
    except (NoustError, OSError, AttributeError):
        # An unanswerable question is not a failed check; the site step will
        # report the real problem with a real error message.
        return []
    return [] if running else [f"{name} is not running"]
