# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Whether this system's web packages suffice for the console, and Noust's own copy of them where
they do not.

The console runs on FastAPI, Starlette, pydantic, uvicorn and psutil. A distribution packages
them at the version it froze: Debian 12 has FastAPI 0.92, which reads ``Annotated[..., Depends()]``
as a required body (every route answers 422 and the page never reaches the sign-in), and Ubuntu
22.04 has pydantic 1.8.2, which cannot read ``X | None`` (the service restarts in a loop).
Asking whether a module *imports* said yes to both. This module asks the version, once, and
every reader of the answer is the same code: the installer, ``noust web install``, ``noust web
enable``, the unit's start, ``noust setup doctor`` and the web layer's own first import.

Where the system's packages do not suffice, Noust keeps the console's packages in a directory of
its own (:data:`noust.core.paths.WEB_ENV_DIR`), installed with pip, and puts it in front of
``sys.path`` of the process that is about to import the web layer
(:func:`activate_environment`). The process is the package's own Noust: nothing is copied, an
upgrade of the package replaces the code and leaves the directory as it is, and the system's
Python is never written to. Nothing here runs by itself at install time: a directory is made
by ``noust web install`` and by the installer, which are commands somebody launched.
"""

from __future__ import annotations

import importlib
import importlib.metadata as metadata
import json
import logging
import os
import re
import stat
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from noust.core import paths
from noust.core.exceptions import DependencyError
from noust.core.fs import FileSystem, get_fs
from noust.core.package_family import INSTALL_COMMANDS, PackageFamily, detect_family
from noust.core.runner import CommandRunner, get_runner
from noust.core.server_text import say
from noust.core.timeutil import utc_now_iso

log = logging.getLogger(__name__)

#: The file whose presence says Noust made the directory: what is not marked is never activated
#: and never removed.
MARKER_NAME = "environment.json"

#: Time pip may take to fetch and unpack the whole set on a slow link and a slow disk.
INSTALL_TIMEOUT = 900


@dataclass(frozen=True)
class WebRequirement:
    """
    A package the console runs on.

    Attributes:
        module: The name it is imported by.
        distribution: Its name in the package's metadata, which says the version without
            importing it.
        system_package: What Debian, Ubuntu, Fedora and openSUSE call it, for the command
            that installs it from the distribution.
        minimum: The oldest version the console is known to work with: the lowest stack
            whose whole test run was passed. A package below it is as good as missing.
        pip: What pip installs into the directory of Noust's own: ``pyproject.toml``'s
            ``web`` extra, with a ceiling so that a release years old is never given the
            major version that came after it.
        required: Whether the console cannot run without it. The others belong to features
            that say so themselves when they are used (a central's proxy, a passkey).
    """

    module: str
    distribution: str
    system_package: str
    minimum: tuple[int, ...]
    pip: str
    required: bool = True

    @property
    def minimum_text(self) -> str:
        """The minimum as it is written (``0.101.0``)."""
        return ".".join(str(part) for part in self.minimum)


#: The one table. The floors of ``pip`` are those of ``pyproject.toml``'s ``web`` extra, and
#: ``tests/test_web_stack.py`` holds the two to each other and the ceilings to the versions the
#: suite runs on. The ``minimum`` is lower than the pip floor for what a distribution freezes:
#: Ubuntu 24.04's FastAPI 0.101 with pydantic 1.10 is a stack the console runs on (the CI job
#: "Panel on pydantic 1" holds it), while Debian 12's FastAPI 0.92 (no ``Annotated`` dependencies,
#: which arrived in 0.95) and Ubuntu 22.04's pydantic 1.8.2 (no ``X | None``) are not.
REQUIREMENTS: tuple[WebRequirement, ...] = (
    WebRequirement("fastapi", "fastapi", "python3-fastapi", (0, 101, 0), "fastapi>=0.109.0,<1"),
    WebRequirement(
        "starlette", "starlette", "python3-starlette", (0, 31, 1), "starlette>=0.36.0,<2"
    ),
    WebRequirement("pydantic", "pydantic", "python3-pydantic", (1, 10, 0), "pydantic>=2.0,<3"),
    WebRequirement(
        "uvicorn", "uvicorn", "python3-uvicorn", (0, 27, 0), "uvicorn[standard]>=0.27.0,<1"
    ),
    WebRequirement("psutil", "psutil", "python3-psutil", (5, 9, 0), "psutil>=5.9.0,<8"),
    WebRequirement(
        "httpx", "httpx", "python3-httpx", (0, 23, 0), "httpx>=0.25.0,<1", required=False
    ),
    WebRequirement(
        "websockets",
        "websockets",
        "python3-websockets",
        (10, 4),
        "websockets>=10.4,<18",
        required=False,
    ),
    WebRequirement(
        "cryptography",
        "cryptography",
        "python3-cryptography",
        (3, 4),
        "cryptography>=3.4,<51",
        required=False,
    ),
)


def parse_version(text: str) -> tuple[int, ...]:
    """
    Read the numbers a version starts with.

    Args:
        text: ``0.92.0``, ``1.10.4``, ``2.0.0rc1`` or a distribution's ``5.9.4+b1``.

    Returns:
        The leading dot-separated numbers, ``(0, 92, 0)``; an empty tuple when it starts with
        none, which is below every minimum.
    """
    found = re.match(r"\d+(?:\.\d+)*", text.strip())
    if found is None:
        return ()
    return tuple(int(part) for part in found.group(0).split("."))


@dataclass(frozen=True)
class Shortfall:
    """
    One package that is not there or is too old.

    Attributes:
        requirement: What is needed.
        found: The version found, or None when it is not installed at all.
    """

    requirement: WebRequirement
    found: str | None

    @property
    def too_old(self) -> bool:
        """Whether it is installed, at a version below the minimum."""
        return self.found is not None

    def describe(self) -> str:
        """
        Say it in one phrase.

        Returns:
            ``fastapi 0.92.0 (0.101.0 or later is needed)``, or ``fastapi (not installed)``.
        """
        name = self.requirement.distribution
        if self.found is None:
            return f"{name} (not installed)"
        return f"{name} {self.found} ({self.requirement.minimum_text} or later is needed)"


@dataclass(frozen=True)
class StackVerdict:
    """
    What the console's packages are worth where they were looked at.

    Attributes:
        where: ``system`` (the interpreter's own packages) or ``environment`` (Noust's copy).
        versions: What was found, by distribution name; None for what is not installed.
        shortfalls: The required packages that are missing or too old.
    """

    where: Literal["system", "environment"]
    versions: Mapping[str, str | None]
    shortfalls: tuple[Shortfall, ...]

    @property
    def valid(self) -> bool:
        """Whether the console can run on this stack."""
        return not self.shortfalls

    @property
    def system_packages(self) -> list[str]:
        """The distribution's packages for what falls short, each once."""
        return [item.requirement.system_package for item in self.shortfalls]

    @property
    def pip_requirements(self) -> list[str]:
        """What pip would install for what falls short."""
        return [item.requirement.pip for item in self.shortfalls]

    def describe(self) -> str:
        """
        Say what falls short, or what is there.

        Returns:
            The shortfalls joined by a comma; the versions of the required packages when none.
        """
        if self.shortfalls:
            return ", ".join(item.describe() for item in self.shortfalls)
        return ", ".join(
            f"{req.distribution} {self.versions[req.distribution]}"
            for req in REQUIREMENTS
            if req.required and self.versions.get(req.distribution)
        )


def judge(
    versions: Mapping[str, str | None], where: Literal["system", "environment"]
) -> StackVerdict:
    """
    Decide from versions whether the stack suffices: the one rule everything asks.

    Args:
        versions: Each distribution's version, None for what is not installed.
        where: Where they were read.

    Returns:
        The verdict. A required package that is missing, or below its minimum, falls short.
    """
    shortfalls: list[Shortfall] = []
    for requirement in REQUIREMENTS:
        if not requirement.required:
            continue
        found = versions.get(requirement.distribution)
        if found is None or parse_version(found) < requirement.minimum:
            shortfalls.append(Shortfall(requirement, found))
    return StackVerdict(where=where, versions=dict(versions), shortfalls=tuple(shortfalls))


def installed_versions(search: Sequence[str] | None = None) -> dict[str, str | None]:
    """
    Read the version of every package of the table from the metadata beside it.

    Reading metadata imports nothing, so asking has no effect of its own, and a package whose
    module imports but whose metadata says another version is judged by what is installed.

    Args:
        search: The directories to look in; the interpreter's ``sys.path`` when None.

    Returns:
        Each distribution's version, None when no directory has it. The first directory that
        has one wins, the way an import would find it.
    """
    where = list(search) if search is not None else sys.path
    found: dict[str, str | None] = {}
    for requirement in REQUIREMENTS:
        found[requirement.distribution] = None
        for dist in metadata.Distribution.discover(name=requirement.distribution, path=where):
            found[requirement.distribution] = dist.version
            break
    return found


def system_verdict() -> StackVerdict:
    """
    Judge the packages this process would import, as it is.

    Returns:
        The verdict; ``environment`` when :func:`activate_environment` has put Noust's own copy
        in front, ``system`` otherwise.
    """
    site = environment_site()
    where: Literal["system", "environment"] = (
        "environment" if site is not None and str(site) in sys.path else "system"
    )
    return judge(installed_versions(), where)


def distribution_verdict() -> StackVerdict:
    """
    Judge this system's own packages, whether or not Noust's copy is in front of them.

    The doctor runs inside the console too, whose process has already put the copy first, and
    must still say what the system is worth: that is what decides whether the copy is needed.

    Returns:
        The verdict over every directory of ``sys.path`` but the copy's.
    """
    site = environment_site()
    search = [entry for entry in sys.path if site is None or entry != str(site)]
    return judge(installed_versions(search), "system")


def python_tag() -> str:
    """
    Name the interpreter a directory of packages was made for.

    Returns:
        ``python3.11``: packages are built for one minor version, so a directory is kept per
        version and a release upgrade of the system leaves the old one unused instead of broken.
    """
    return f"python{sys.version_info.major}.{sys.version_info.minor}"


def environment_root() -> Path:
    """
    Return the directory of Noust's own copy of the console's packages.

    Returns:
        :data:`noust.core.paths.WEB_ENV_DIR`.
    """
    return paths.WEB_ENV_DIR


def environment_site() -> Path | None:
    """
    Return where the packages for this interpreter are, when the directory has any.

    Returns:
        ``<root>/<python tag>``, or None when the directory is not there.
    """
    root = environment_root()
    if not root.is_dir():
        return None
    return root / python_tag()


State = Literal["absent", "unmanaged", "unsafe", "other_python", "incomplete", "ready"]


@dataclass(frozen=True)
class EnvironmentReport:
    """
    What Noust's own copy of the console's packages is.

    Attributes:
        state: ``absent`` (no directory), ``unmanaged`` (a directory Noust did not make),
            ``unsafe`` (somebody who is not root could change it), ``other_python`` (made for
            another Python than this one's), ``incomplete`` (made, but not enough) or ``ready``.
        root: The directory.
        site: Where this interpreter's packages are, or would be.
        verdict: What the packages in it are worth, when there are any to look at.
        detail: What is wrong, for the states that are not ``absent`` or ``ready``.
    """

    state: State
    root: Path
    site: Path
    verdict: StackVerdict | None = None
    detail: str = ""

    @property
    def ready(self) -> bool:
        """Whether the console can run on it."""
        return self.state == "ready"


def _unsafe_entry(path: Path, owners: frozenset[int], *, above: bool = False) -> str | None:
    """
    Say why a directory or a file may not be trusted with code that runs as root.

    Args:
        path: A directory, a file or a link of the tree.
        owners: The accounts that may own it.
        above: Whether it is a directory over the one that matters. A sticky one (``/tmp``)
            does not let anybody replace what another account owns, so it is allowed to be
            writable; one that is not sticky is not.

    Returns:
        The reason, or None when only its owner can change it.
    """
    try:
        info = path.lstat()
    except OSError as exc:
        return f"{path} cannot be read ({exc.strerror})"
    if stat.S_ISLNK(info.st_mode):
        return f"{path} is a link"
    if info.st_uid not in owners:
        return f"{path} belongs to the account {info.st_uid}"
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH) and not (above and info.st_mode & stat.S_ISVTX):
        return f"{path} can be written by its group or by everyone"
    return None


def _trusted_owners() -> frozenset[int]:
    """The accounts allowed to own what is run as the one running this: root and itself."""
    return frozenset({0, os.geteuid()})


def unsafe_reason(root: Path) -> str | None:
    """
    Check that nobody but the owner can change what is going to be imported.

    The console runs as root and imports what is in this directory: if somebody else could
    write there, the directory would be a way to become root. The directories above it matter as
    much (a replaced parent replaces the child), so they are looked at too.

    Args:
        root: The environment's directory.

    Returns:
        The first reason found, or None.
    """
    owners = _trusted_owners()
    for path in (root, *root.parents):
        if path.parent == path:
            break
        if path.exists() or path.is_symlink():
            reason = _unsafe_entry(path, owners, above=path != root)
            if reason is not None:
                return reason
    for path in (root / MARKER_NAME, root / python_tag()):
        if path.exists() or path.is_symlink():
            reason = _unsafe_entry(path, owners)
            if reason is not None:
                return reason
    return None


def environment_state() -> EnvironmentReport:
    """
    Look at Noust's own copy of the console's packages.

    Returns:
        What it is: ``ready`` only when it was made by Noust, nobody else can change it, it is
        for this Python and what is in it passes the same judgement as the system's would.
    """
    root = environment_root()
    site = root / python_tag()
    if not root.exists():
        return EnvironmentReport("absent", root, site)
    marker = root / MARKER_NAME
    if not marker.is_file():
        return EnvironmentReport(
            "unmanaged", root, site, detail=f"{root} has no {MARKER_NAME}: Noust did not make it"
        )
    reason = unsafe_reason(root)
    if reason is not None:
        return EnvironmentReport("unsafe", root, site, detail=reason)
    if not site.is_dir():
        made_for = sorted(
            p.name for p in root.iterdir() if p.is_dir() and p.name.startswith("python")
        )
        return EnvironmentReport(
            "other_python",
            root,
            site,
            detail=f"made for {', '.join(made_for) or 'no Python'}, and this is {python_tag()}",
        )
    verdict = judge(installed_versions([str(site)]), "environment")
    if not verdict.valid:
        return EnvironmentReport("incomplete", root, site, verdict, detail=verdict.describe())
    return EnvironmentReport("ready", root, site, verdict)


#: What a copy cannot replace once it is loaded: the three that decide whether the console works.
_WATCHED = ("fastapi", "starlette", "pydantic")


def _imported() -> list[str]:
    """Name the packages of the web stack this process has already imported."""
    return [name for name in _WATCHED if name in sys.modules]


def activate_environment() -> bool:
    """
    Put Noust's own copy of the console's packages in front of this process's, when needed.

    It is for the process that is about to import the web layer, and it acts only when the
    system's packages do not suffice and the copy does: where the system suffices nothing
    changes (Debian 13 and Ubuntu 24.04 run on their own packages even if a directory is left
    from before), and where there is no directory the answer is a stat. A package of the web
    stack already imported cannot be swapped, so then it does nothing and says so.

    Returns:
        True when the copy is in front of ``sys.path`` (now or already).
    """
    site = environment_site()
    if site is None:
        return False
    if str(site) in sys.path:
        return True
    if judge(installed_versions(), "system").valid:
        return False
    report = environment_state()
    if not report.ready:
        log.debug("Noust's own copy of the console's packages is not used: %s", report.detail)
        return False
    already = _imported()
    if already:
        log.warning(
            "%s was imported before Noust's own copy of the console's packages could be put in "
            "front of it; this process keeps the system's",
            already[0],
        )
        return False
    sys.path.insert(0, str(site))
    importlib.invalidate_caches()
    return True


def current_verdict() -> StackVerdict:
    """
    Judge the packages the console would run on in this process, using the copy if it is needed.

    Returns:
        The system's verdict when it is valid; otherwise the copy's when it could be put in
        front; otherwise the system's, with what falls short.
    """
    verdict = system_verdict()
    if verdict.valid:
        return verdict
    if activate_environment():
        return system_verdict()
    return verdict


def in_virtualenv() -> bool:
    """
    Say whether this interpreter is a virtual environment, which is an environment of its own.

    Returns:
        True when the packages the console needs belong in this interpreter and not in a copy.
    """
    return sys.prefix != getattr(sys, "base_prefix", sys.prefix)


def _pip_available() -> bool:
    """Whether this interpreter can run ``-m pip``."""
    import importlib.util

    return importlib.util.find_spec("pip") is not None


def _install_pip_command(runner: CommandRunner) -> str:
    """
    Name the command that gives this system pip.

    Args:
        runner: Asked which package manager there is (``core/package_family`` is the one answer).

    Returns:
        The package manager's own line. SUSE names pip after the interpreter that uses it
        (``python311-pip``), because its ``python3-pip`` belongs to the system's older Python;
        a generic line where there is no apt, dnf or zypper.
    """
    family, _program = detect_family(runner)
    if family is PackageFamily.NONE:
        return "install pip for " + sys.executable
    package = (
        f"python3{sys.version_info.minor}-pip" if family is PackageFamily.ZYPPER else "python3-pip"
    )
    return f"{INSTALL_COMMANDS[family]} {package}"


def build_environment(
    *,
    runner: CommandRunner | None = None,
    fs: FileSystem | None = None,
    dry_run: bool = False,
    on_step: Callable[[str], None] | None = None,
) -> EnvironmentReport:
    """
    Make Noust's own copy of the console's packages for this Python, all or nothing.

    The packages are installed by pip into a directory of waiting beside the final one, judged
    there by the same rule as the system's, and moved into place only when they pass: a server
    whose network failed halfway has the copy it had, or none, never a half.

    Args:
        runner: Runs pip; the process-wide one by default.
        fs: Makes and moves directories; the process-wide one by default.
        dry_run: Say what would be done and change nothing.
        on_step: Told what is being done, for a terminal to show.

    Returns:
        The copy, ``ready``; under a rehearsal, what is there now.

    Raises:
        DependencyError: When pip is not there, the directory is not Noust's or is not safe,
            pip fails (its words are the output) or what it left is not enough.
    """
    runner = runner or get_runner()
    fs = fs or get_fs()
    say_step = on_step or (lambda _text: None)
    root = environment_root()
    site = root / python_tag()

    if root.exists() and not (root / MARKER_NAME).is_file():
        raise DependencyError.from_text(say("web_stack.not_ours", path=str(root)))
    reason = unsafe_reason(root) if root.exists() else None
    if reason is not None:
        raise DependencyError.from_text(say("web_stack.unsafe", reason=reason, path=str(root)))
    if not _pip_available():
        raise DependencyError.from_text(
            say(
                "web_stack.no_pip",
                command=_install_pip_command(runner),
                python=sys.executable,
            )
        )
    if dry_run:
        say_step(f"would install the console's packages into {site}")
        return environment_state()

    staging = root / f".building-{python_tag()}"
    say_step(f"Installing the console's packages into {site}")
    old_umask = os.umask(0o022)
    try:
        fs.make_dir(root, mode=0o755)
        if staging.exists():
            fs.remove_tree(staging)
        command = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--target",
            str(staging),
            "--disable-pip-version-check",
            "--no-input",
            "--retries",
            "2",
            "--timeout",
            "30",
            *(requirement.pip for requirement in REQUIREMENTS),
        ]
        result = runner.run(command, timeout=INSTALL_TIMEOUT)
        if not result.success:
            _discard(fs, staging)
            raise DependencyError.from_text(
                say("web_stack.build_failed", python=python_tag()),
                output=(result.stderr or result.stdout).strip(),
            )
        verdict = judge(installed_versions([str(staging)]), "environment")
        if not verdict.valid:
            _discard(fs, staging)
            raise DependencyError.from_text(
                say("web_stack.build_incomplete", found=verdict.describe())
            )
        reason = unsafe_reason_of_tree(staging)
        if reason is not None:
            _discard(fs, staging)
            raise DependencyError.from_text(say("web_stack.unsafe", reason=reason, path=str(root)))
        _swap_in(fs, staging, site)
        fs.write_text(
            root / MARKER_NAME,
            json.dumps(
                {
                    "made_by": "noust web install",
                    "python": python_tag(),
                    "made_at": utc_now_iso(),
                    "requirements": [requirement.pip for requirement in REQUIREMENTS],
                },
                indent=2,
            )
            + "\n",
            mode=0o644,
        )
    finally:
        os.umask(old_umask)
    return environment_state()


def unsafe_reason_of_tree(tree: Path) -> str | None:
    """
    Check everything pip wrote, not only the top of it.

    Args:
        tree: The directory pip installed into.

    Returns:
        The first file or directory somebody else could change, or None.
    """
    owners = _trusted_owners()
    for current, directories, files in os.walk(tree):
        for name in (*directories, *files):
            reason = _unsafe_entry(Path(current) / name, owners)
            # A link is allowed inside a package (pip makes some); one that points out of the
            # directory is the case that matters and is not made by pip.
            if reason is not None and "is a link" not in reason:
                return reason
    return None


def _discard(fs: FileSystem, path: Path) -> None:
    """Remove a directory of waiting after a failure, without hiding the failure."""
    try:
        fs.remove_tree(path)
    except OSError as exc:
        log.warning("Could not remove %s: %s", path, exc)


def _swap_in(fs: FileSystem, staging: Path, site: Path) -> None:
    """
    Put the finished directory where the old one was, keeping the old until the new is in place.

    Args:
        fs: Moves and removes.
        staging: The finished directory.
        site: Where it goes.
    """
    previous = site.with_name(f".replaced-{site.name}")
    if previous.exists():
        fs.remove_tree(previous)
    if site.exists():
        fs.rename(site, previous)
    fs.rename(staging, site)
    if previous.exists():
        _discard(fs, previous)


def remove_environment(*, fs: FileSystem | None = None, dry_run: bool = False) -> bool:
    """
    Remove Noust's own copy of the console's packages.

    Args:
        fs: Removes; the process-wide one by default.
        dry_run: Say nothing and change nothing, only answer whether there is a copy to remove.

    Returns:
        True when there was one.

    Raises:
        DependencyError: When the directory exists and Noust did not make it.
    """
    fs = fs or get_fs()
    root = environment_root()
    if not root.exists():
        return False
    if not (root / MARKER_NAME).is_file():
        raise DependencyError.from_text(say("web_stack.not_ours", path=str(root)))
    if not dry_run:
        fs.remove_tree(root)
    return True
