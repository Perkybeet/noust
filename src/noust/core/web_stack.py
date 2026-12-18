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
its own (:data:`noust.core.paths.WEB_ENV_DIR`), installed with pip from the list of versions and
hashes this Noust carries (:mod:`noust.core.web_stack_lock`), and puts it in front of
``sys.path`` of the process that is about to import the web layer
(:func:`activate_environment`). The process is the package's own Noust: nothing is copied, an
upgrade of the package replaces the code and leaves the directory as it is, and the system's
Python is never written to. Nothing here runs by itself at install time: a directory is made
by ``noust web install`` and by the installer, which are commands somebody launched.

The copy does not age by itself, and making it again must never leave the console without one
(:func:`renew_environment`). Each copy is a *generation* of its own, ``python3.11-<stamp>``, and
the marker (``environment.json``) names the live one: a new generation is built beside the live
one, judged by the same rule, tried (the whole console is imported and its application built with
it, in a process of its own) and only then does the marker change, in one atomic write. A console
that is running keeps importing from the generation it started on, so the one before is kept until
no process has any of its files mapped.
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import importlib
import importlib.metadata as metadata
import json
import logging
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from noust import __version__
from noust.core import paths, web_stack_lock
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

#: What an error tells the operator to run again: the command that makes the first copy, and the
#: one that makes a copy that exists again.
INSTALL_COMMAND = "noust web install"
RENEW_COMMAND = "noust web install --renew"

#: Time the trial of a new copy may take: the whole console is imported and its application and
#: schema are built (24 seconds were measured on a small server, with the machine busy).
PROBE_TIMEOUT = 300

#: The module that makes that trial. It is outside ``noust.web`` on purpose: importing a package
#: runs its ``__init__``, and the one of ``noust.web`` imports FastAPI before anything could put
#: the copy under trial in front of it.
PROBE_MODULE = "noust.core.web_stack_probe"

#: Where ``python -m`` is run from. It puts the current directory ahead of everything it imports, and
#: these run as root from wherever the operator is: a ``pip.py`` in somebody's home would be run.
PYTHON_CWD = Path("/")

#: Free space a renewal wants where the copy lives: the live one, the one being built beside it
#: and what pip unpacks, which a full disk would otherwise stop halfway.
MIN_FREE_BYTES = 400 * 1024 * 1024

#: The file a renewal holds while it runs; another one finding it taken stops at once.
LOCK_NAME = ".lock"

#: What a generation is called: this interpreter's tag, and after a dash the moment it was made.
#: The first copies of 4.4 are only the tag, which is still read.
GENERATION = re.compile(r"python\d+\.\d+(?:-[0-9A-Za-z]{1,32})?")

#: Where the processes' memory maps are read from, to know which generation a running one uses.
_PROC = Path("/proc")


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
        "cryptography>=3.4,<52",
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
        The verdict; ``environment`` when :func:`activate_environment` has put a generation of
        Noust's own copy in front (the one this process started on, which a renewal since may
        have replaced as the live one), ``system`` otherwise.
    """
    where: Literal["system", "environment"] = (
        "environment" if running_generation() is not None else "system"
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
    search = [entry for entry in sys.path if generation_of(entry) is None]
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


def _read_marker(root: Path) -> dict[str, Any]:
    """
    Read the marker of the copy, whatever state it is in.

    Args:
        root: The copy's directory.

    Returns:
        What it says; empty when it is missing, cannot be read or is not an object, so that a
        marker somebody damaged is a state of the copy and not an exception of whoever asks.
    """
    try:
        data = json.loads((root / MARKER_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _sites(marker: Mapping[str, Any]) -> dict[str, str]:
    """The generation each Python tag has as live, as the marker names them and only the valid."""
    named = marker.get("sites")
    if not isinstance(named, dict):
        return {}
    return {
        tag: name
        for tag, name in named.items()
        if isinstance(tag, str)
        and isinstance(name, str)
        and GENERATION.fullmatch(name)
        and name.split("-", 1)[0] == tag
    }


def site_name(root: Path | None = None) -> str:
    """
    Name the live generation of this interpreter's packages.

    Args:
        root: The copy's directory; :func:`environment_root` when None.

    Returns:
        The directory under the root the marker names, or the tag alone (how the first copies
        of 4.4 were laid out) when it names none. A name is only taken when it is a generation
        of this Python: a marker that says ``../../etc`` is not followed.
    """
    return _sites(_read_marker(root or environment_root())).get(python_tag(), python_tag())


def generation_of(entry: str | os.PathLike[str]) -> str | None:
    """
    Say whether a ``sys.path`` entry is a generation of Noust's own copy.

    Args:
        entry: A directory of ``sys.path``.

    Returns:
        Its name, or None when the entry is not one directly under the copy's directory.
    """
    path = Path(entry)
    if path.parent != environment_root() or not GENERATION.fullmatch(path.name):
        return None
    return path.name


def running_generation() -> str | None:
    """
    Name the generation this process imports from.

    Returns:
        The generation of the copy in front of this process's ``sys.path``, or None when there
        is none. After a renewal it is not the live one for a process that was started before.
    """
    for entry in sys.path:
        name = generation_of(entry)
        if name is not None:
            return name
    return None


def environment_site() -> Path | None:
    """
    Return where the live packages for this interpreter are, when the directory has any.

    Returns:
        ``<root>/<live generation>``, or None when the directory is not there.
    """
    root = environment_root()
    if not root.is_dir():
        return None
    return root / site_name(root)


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
    for path in (root / MARKER_NAME, root / site_name(root)):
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
    site = root / site_name(root)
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
            {
                p.name.split("-", 1)[0]
                for p in root.iterdir()
                if p.is_dir() and p.name.startswith("python")
            }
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
    if running_generation() is not None:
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


@dataclass(frozen=True)
class Renewal:
    """
    What making the copy again did.

    Attributes:
        changed: Whether a new generation is live now. False when the live one was already
            installed from this Noust's list (only its stamp was renewed), and under a rehearsal.
        site: The live generation's directory.
        previous: The name of the generation that was live before, kept so that a process that
            started on it keeps its files, and so that the marker can be put back on it; None
            when there was none.
        changes: Each distribution whose version differs, as ``(name, before, after)``, those of
            the console's table first.
        previous_stamps: ``(made_at, confirmed_at)`` the marker had for the generation that was
            live before, which the marker gives back when it is put back on it; None when it did
            not say.
        previous_lock: The list the generation that was live before was installed from, which the
            marker gives back with it; None when it was not installed from one.
    """

    changed: bool
    site: Path
    previous: str | None = None
    changes: tuple[tuple[str, str | None, str | None], ...] = ()
    previous_stamps: tuple[str, str] | None = None
    previous_lock: str | None = None


def _canonical(name: str) -> str:
    """The form of a distribution's name that two spellings of it share (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def all_versions(directory: Path) -> dict[str, str]:
    """
    Read every distribution in a directory of packages, not only the console's table.

    Args:
        directory: A directory of packages.

    Returns:
        Each distribution's version by its canonical name.
    """
    found: dict[str, str] = {}
    for dist in metadata.Distribution.discover(path=[str(directory)]):
        name = dist.metadata["Name"]
        if name:
            found.setdefault(_canonical(name), dist.version)
    return found


def version_changes(
    before: Mapping[str, str], after: Mapping[str, str]
) -> tuple[tuple[str, str | None, str | None], ...]:
    """
    Say what differs between two sets of versions.

    Args:
        before: Versions by canonical name.
        after: Versions by canonical name.

    Returns:
        ``(name, before, after)`` for each name whose version differs (None where a side lacks
        it), the console's table first.
    """
    table = [requirement.distribution for requirement in REQUIREMENTS]
    names = sorted(set(before) | set(after), key=lambda n: (n not in table, n))
    return tuple(
        (name, before.get(name), after.get(name))
        for name in names
        if before.get(name) != after.get(name)
    )


@contextlib.contextmanager
def exclusive(root: Path, command: str = RENEW_COMMAND) -> Iterator[None]:
    """
    Hold the right to change the copy: one renewal at a time, across processes.

    Two renewals would build in the same directory of waiting, and the second would clear the
    first's work from under it. The lock belongs to the open file, so it is released when the
    process ends, whatever way it ends.

    Args:
        root: The copy's directory, which must exist.
        command: What the error tells the operator to run again.

    Yields:
        Nothing: the change runs inside the block.

    Raises:
        DependencyError: When another run holds it.
    """
    # O_NOFOLLOW: a link planted where the lock goes must not turn taking it into a write elsewhere.
    descriptor = os.open(
        root / LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise DependencyError.from_text(say("web_stack.busy", command=command)) from None
            raise
        yield
    finally:
        os.close(descriptor)


def _generations_in_use(root: Path) -> set[str]:
    """
    Find the generations a running process has files of.

    A console that was started before two renewals still imports from the generation it started
    on, and its compiled extensions are mapped from there: that is what says it is in use.

    Args:
        root: The copy's directory.

    Returns:
        The names of the generations some process has mapped; empty when ``/proc`` cannot be read.
    """
    needle = re.compile(re.escape(str(root)) + r"/(" + GENERATION.pattern + r")/")
    names: set[str] = set()
    try:
        processes = [entry for entry in _PROC.iterdir() if entry.name.isdigit()]
    except OSError:
        return names
    for entry in processes:
        try:
            text = (entry / "maps").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        names.update(needle.findall(text))
    return names


def _prune(fs: FileSystem, root: Path, keep: set[str]) -> None:
    """
    Remove the generations nobody can need any more.

    Args:
        fs: Removes.
        root: The copy's directory.
        keep: The live generation and the one before it.
    """
    in_use = _generations_in_use(root)
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            continue
        mine = GENERATION.fullmatch(entry.name) and entry.name.split("-", 1)[0] == python_tag()
        if not (mine or entry.name.startswith(".replaced-")):
            continue
        if entry.name not in keep and entry.name not in in_use:
            _discard(fs, entry)


def _marker_text(
    previous: Mapping[str, Any],
    *,
    site: str,
    made_at: str,
    confirmed_at: str,
    lock_digest: str | None,
) -> str:
    """
    Write the marker: what made the copy, when, for which Noust, from which list and which
    generation is live.

    Args:
        previous: The marker there was, whose entries for other Pythons are kept.
        site: The live generation of this interpreter.
        made_at: When the copy's packages were installed.
        confirmed_at: When it was last found to be the list of the Noust that looked.
        lock_digest: The SHA-256 of the list the live generation was installed from
            (:mod:`noust.core.web_stack_lock`); None for one that was not.

    Returns:
        The document.
    """
    sites = _sites(previous)
    sites[python_tag()] = site
    return (
        json.dumps(
            {
                "made_by": "noust web install",
                "python": python_tag(),
                "made_at": made_at,
                "confirmed_at": confirmed_at,
                "noust": __version__,
                "requirements": [requirement.pip for requirement in REQUIREMENTS],
                "lock": lock_digest,
                "sites": sites,
            },
            indent=2,
        )
        + "\n"
    )


def copy_stamp() -> str | None:
    """
    Say when the live copy was last looked at.

    Returns:
        When it was last found to be this Noust's list (``confirmed_at``), else when it was made,
        as an ISO 8601 UTC time; None when it says neither (a marker from before it did).
    """
    marker = _read_marker(environment_root())
    for key in ("confirmed_at", "made_at"):
        value = marker.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def the_list(command: str) -> web_stack_lock.WebLock:
    """
    Read the list of the console's packages this Noust carries for this Python and processor.

    Args:
        command: What the error tells the operator to run again.

    Returns:
        The list.

    Raises:
        DependencyError: When this Noust carries none for them: nothing is installed without one.
    """
    lock = web_stack_lock.read() if web_stack_lock.covers_this_machine() else None
    if lock is None or not lock.pins:
        raise DependencyError.from_text(
            say(
                "web_stack.no_list",
                python=web_stack_lock.python_version(),
                machine=web_stack_lock.machine(),
                pythons=", ".join(web_stack_lock.PYTHONS),
                machines=", ".join(web_stack_lock.MACHINES),
                command=command,
            )
        )
    return lock


def pip_install_argv(target: Path | None, lock: web_stack_lock.WebLock) -> list[str]:
    """
    Write the one pip command that installs the console's packages: this Noust's list, by hash,
    wheels only.

    ``--require-hashes`` refuses a file whose SHA-256 the list does not carry (another index, a
    release replaced on the same version) and a dependency the list does not pin;
    ``--only-binary :all:`` refuses a source archive, whose build would run its code as root. The
    index is still pip's own (``pip.conf``, ``PIP_INDEX_URL``), so a mirror works; what it serves is
    judged by the hashes, not by where it came from.

    Args:
        target: The directory of waiting; None for the virtual environment Noust runs in.
        lock: The list.

    Returns:
        The argv.
    """
    return [
        sys.executable,
        "-m",
        "pip",
        "install",
        *(("--target", str(target)) if target is not None else ()),
        "--disable-pip-version-check",
        "--no-input",
        "--no-cache-dir",
        "--retries",
        "2",
        "--timeout",
        "30",
        "--require-hashes",
        "--only-binary",
        ":all:",
        "--requirement",
        str(lock.path),
    ]


def _describe_changes(changes: Sequence[tuple[str, str | None, str | None]]) -> str:
    """Say differences of versions in one line: ``fastapi 0.115.11 -> 0.162.5, idna - -> 3.22``."""
    return ", ".join(f"{name} {before or '-'} -> {after or '-'}" for name, before, after in changes)


def _lock_of(marker: Mapping[str, Any]) -> str | None:
    """Read the list a marker says its live generation was installed from."""
    value = marker.get("lock")
    return value if isinstance(value, str) and value else None


def installed_from_lock() -> str | None:
    """
    Say which list the live copy was installed from.

    Returns:
        The SHA-256 of that list, or None when the marker does not say (a copy made by a build of
        4.4 that installed what PyPI resolved, without a list).
    """
    return _lock_of(_read_marker(environment_root()))


def _probe(runner: CommandRunner, staging: Path, command: str) -> None:
    """
    Try the whole console with the packages that are about to go live, in a process of its own.

    Importing is not enough: Debian 12 imported FastAPI 0.92 and answered 422 on every route,
    and the routes of the console are built lazily. The process builds the application and its
    schema with the new copy in front, in a directory of its own so that nothing real is read
    or written, and says where each package came from.

    Args:
        runner: Runs the trial.
        staging: The new copy.
        command: What the error tells the operator to run again.

    Raises:
        DependencyError: When the console does not start with it; the output is the trial's.
    """
    with tempfile.TemporaryDirectory(prefix="noust-probe-") as sandbox:
        result = runner.run(
            [sys.executable, "-m", PROBE_MODULE, str(staging)],
            timeout=PROBE_TIMEOUT,
            env={"NOUST_DATA_DIR": sandbox},
            cwd=PYTHON_CWD,
        )
    if not result.success:
        raise DependencyError.from_text(
            say("web_stack.probe_failed", command=command),
            output=(result.stderr or result.stdout).strip()[-4000:],
        )


def _make(
    *,
    runner: CommandRunner,
    fs: FileSystem,
    on_step: Callable[[str], None],
    renewing: bool,
) -> Renewal:
    """
    Build a new generation beside the live one and make it the live one if it passes.

    Args:
        runner: Runs pip and the trial.
        fs: Makes, renames and removes.
        on_step: Told what is being done.
        renewing: Whether a copy that was already installed from this list is left as it is.

    Returns:
        What was done.

    Raises:
        DependencyError: When anything fails; the copy there was is then as it was.
    """
    root = environment_root()
    tag = python_tag()
    command = RENEW_COMMAND if renewing else INSTALL_COMMAND
    staging = root / f".building-{tag}"
    now = utc_now_iso()
    unflipped: Path | None = None
    old_umask = os.umask(0o022)
    try:
        try:
            fs.make_dir(root, mode=0o755)
            with exclusive(root, command):
                # Read once the turn is ours: a run that ended a moment ago may have changed
                # which generation is live, and the one it made must not be taken for an old one.
                previous_marker = _read_marker(root)
                live_before = environment_state()
                live_name = live_before.site.name if live_before.site.is_dir() else None
                before = all_versions(live_before.site) if live_before.ready else {}
                free = shutil.disk_usage(root).free
                if free < MIN_FREE_BYTES:
                    raise DependencyError.from_text(
                        say(
                            "web_stack.no_space",
                            path=str(root),
                            free=free // (1024 * 1024),
                            needed=MIN_FREE_BYTES // (1024 * 1024),
                            command=command,
                        )
                    )
                lock = the_list(command)
                if (
                    renewing
                    and live_before.ready
                    and before == dict(lock.pins)
                    and previous_marker.get("lock") == lock.digest
                ):
                    # The live copy is this Noust's list, installed from it: there is nothing to
                    # install, and the stamp says it was looked at (no network is used).
                    fs.write_text(
                        root / MARKER_NAME,
                        _marker_text(
                            previous_marker,
                            site=live_before.site.name,
                            made_at=str(previous_marker.get("made_at") or now),
                            confirmed_at=now,
                            lock_digest=lock.digest,
                        ),
                        mode=0o644,
                    )
                    return Renewal(False, live_before.site, None, ())
                if staging.exists():
                    fs.remove_tree(staging)
                on_step(f"Installing the console's packages into {root}")
                result = runner.run(
                    pip_install_argv(staging, lock), timeout=INSTALL_TIMEOUT, cwd=PYTHON_CWD
                )
                if not result.success:
                    raise DependencyError.from_text(
                        say("web_stack.build_failed", python=tag, command=command),
                        output=(result.stderr or result.stdout).strip(),
                    )
                verdict = judge(installed_versions([str(staging)]), "environment")
                if not verdict.valid:
                    raise DependencyError.from_text(
                        say("web_stack.build_incomplete", found=verdict.describe(), command=command)
                    )
                after = all_versions(staging)
                if after != dict(lock.pins):
                    raise DependencyError.from_text(
                        say(
                            "web_stack.not_the_list",
                            found=_describe_changes(version_changes(dict(lock.pins), after)),
                            command=command,
                        )
                    )
                on_step("Checking that the whole console starts with the new packages")
                _probe(runner, staging, command)
                reason = unsafe_reason_of_tree(staging)
                if reason is not None:
                    raise DependencyError.from_text(
                        say("web_stack.unsafe", reason=reason, path=str(root))
                    )
                name = f"{tag}-{time.strftime('%Y%m%d%H%M%S', time.gmtime())}{os.urandom(2).hex()}"
                final = root / name
                fs.rename(staging, final)
                unflipped = final
                fs.write_text(
                    root / MARKER_NAME,
                    _marker_text(
                        previous_marker,
                        site=name,
                        made_at=now,
                        confirmed_at=now,
                        lock_digest=lock.digest,
                    ),
                    mode=0o644,
                )
                unflipped = None
                keep = {name} | ({live_name} if live_name else set())
                _prune(fs, root, keep)
                return Renewal(
                    True,
                    final,
                    live_name,
                    version_changes(before, after),
                    previous_stamps=_stamps_of(previous_marker),
                    previous_lock=_lock_of(previous_marker),
                )
        except OSError as exc:
            raise DependencyError.from_text(
                say(
                    "web_stack.not_written",
                    reason=exc.strerror or str(exc),
                    path=str(root),
                    command=command,
                ),
                output=str(exc),
            ) from exc
        finally:
            _discard(fs, staging)
            if unflipped is not None:
                _discard(fs, unflipped)
    finally:
        os.umask(old_umask)


def _guard(root: Path, runner: CommandRunner, command: str) -> None:
    """
    Refuse what must not be touched, before anything is run or made.

    Args:
        root: The copy's directory.
        runner: Asked which package manager there is, for the pip command.
        command: What an error tells the operator to run again.

    Raises:
        DependencyError: When the directory is not Noust's or is not safe, pip is not there, or
            this Noust carries no list for this Python and processor.
    """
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
    the_list(command)


def build_environment(
    *,
    runner: CommandRunner | None = None,
    fs: FileSystem | None = None,
    dry_run: bool = False,
    on_step: Callable[[str], None] | None = None,
) -> EnvironmentReport:
    """
    Make Noust's own copy of the console's packages for this Python, all or nothing.

    The packages of this Noust's list are installed by pip, by hash and as wheels only, into a
    directory of waiting beside the live generation, judged there by the same rule as the
    system's, checked to be exactly the list, tried (the whole console starts with them) and
    made the live generation only when they pass: a server whose network failed halfway has the
    copy it had, or none, never a half.

    Args:
        runner: Runs pip; the process-wide one by default.
        fs: Makes and moves directories; the process-wide one by default.
        dry_run: Say what would be done and change nothing.
        on_step: Told what is being done, for a terminal to show.

    Returns:
        The copy, ``ready``; under a rehearsal, what is there now.

    Raises:
        DependencyError: When pip is not there, this Noust carries no list for this Python and
            processor, the directory is not Noust's or is not safe, pip fails (its words are the
            output), what it left is not enough or not the list, the console does not start with
            it, or another run is making it.
    """
    runner = runner or get_runner()
    fs = fs or get_fs()
    say_step = on_step or (lambda _text: None)
    root = environment_root()
    _guard(root, runner, INSTALL_COMMAND)
    if dry_run:
        say_step(
            f"would install the console's packages listed in {web_stack_lock.lock_path()} "
            f"into {root}, by hash and as wheels only"
        )
        return environment_state()
    _make(runner=runner, fs=fs, on_step=say_step, renewing=False)
    return environment_state()


def renew_environment(
    *,
    runner: CommandRunner | None = None,
    fs: FileSystem | None = None,
    dry_run: bool = False,
    on_step: Callable[[str], None] | None = None,
) -> Renewal:
    """
    Make Noust's own copy again from the list this Noust carries.

    The same all-or-nothing build as :func:`build_environment`; where the live copy was installed
    from this very list nothing is installed (and nothing is downloaded) and only its stamp is
    renewed. A process that is
    running keeps the generation it started on: the live one changes, theirs does not.

    Args:
        runner: Runs pip and the trial; the process-wide one by default.
        fs: Makes, renames and removes; the process-wide one by default.
        dry_run: Say what would be done and change nothing.
        on_step: Told what is being done, for a terminal to show.

    Returns:
        What was done; under a rehearsal, nothing changed.

    Raises:
        DependencyError: As :func:`build_environment`; the copy there was is then as it was.
    """
    runner = runner or get_runner()
    fs = fs or get_fs()
    say_step = on_step or (lambda _text: None)
    root = environment_root()
    _guard(root, runner, RENEW_COMMAND)
    if dry_run:
        say_step(
            f"would build a new copy of the console's packages in {root}, try the whole console "
            "with it, and make it the live one only if it works"
        )
        site = environment_site() or root / python_tag()
        return Renewal(False, site, None, ())
    return _make(runner=runner, fs=fs, on_step=say_step, renewing=True)


def _stamps_of(marker: Mapping[str, Any]) -> tuple[str, str] | None:
    """Read ``(made_at, confirmed_at)`` of a marker, or None when it says neither."""
    made, confirmed = marker.get("made_at"), marker.get("confirmed_at")
    if isinstance(made, str) and isinstance(confirmed, str) and made and confirmed:
        return made, confirmed
    return None


def activate_generation(
    name: str,
    *,
    fs: FileSystem | None = None,
    stamps: tuple[str, str] | None = None,
    lock_digest: str | None = None,
) -> None:
    """
    Make a generation the live one: the marker is put on it.

    For going back to the one before, when the one just made did not serve.

    Args:
        name: The generation, as :attr:`Renewal.previous` names it.
        fs: Writes the marker; the process-wide one by default.
        stamps: ``(made_at, confirmed_at)`` of that generation (:attr:`Renewal.previous_stamps`).
            Without them the marker keeps the ones it has, which belong to the generation being
            left: a copy put back would read as made today and nothing would say it is behind.
        lock_digest: The list that generation was installed from (:attr:`Renewal.previous_lock`);
            None says it was not, so the copy put back reads as not being this Noust's list.

    Raises:
        DependencyError: When it is not a generation of this Python that is there.
    """
    fs = fs or get_fs()
    root = environment_root()
    valid = GENERATION.fullmatch(name) and name.split("-", 1)[0] == python_tag()
    if not valid or not (root / name).is_dir() or not (root / MARKER_NAME).is_file():
        raise DependencyError.from_text(say("web_stack.no_generation", name=name))
    marker = _read_marker(root)
    stamp = utc_now_iso()
    made_at, confirmed_at = stamps or (
        str(marker.get("made_at") or stamp),
        str(marker.get("confirmed_at") or stamp),
    )
    fs.write_text(
        root / MARKER_NAME,
        _marker_text(
            marker,
            site=name,
            made_at=made_at,
            confirmed_at=confirmed_at,
            lock_digest=lock_digest,
        ),
        mode=0o644,
    )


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
    """Remove a directory of waiting or an old generation, without hiding why a run failed."""
    if not path.exists() and not path.is_symlink():
        return
    try:
        fs.remove_tree(path)
    except OSError as exc:
        log.warning("Could not remove %s: %s", path, exc)


def remove_environment(*, fs: FileSystem | None = None, dry_run: bool = False) -> bool:
    """
    Remove Noust's own copy of the console's packages, every generation of it.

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
