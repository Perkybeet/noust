#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Write the lists of the console's packages Noust carries (``src/noust/core/web_stack_locks``).

Where a distribution's web packages are too old for the console, Noust installs its own copy of them
as root (``noust.core.web_stack``). What it installs is one of these lists, never what PyPI has that
day: each pins every package of the closure of ``web_stack.REQUIREMENTS`` to one version, with the
SHA-256 of every wheel of that version that a Python of :data:`~noust.core.web_stack_lock.PYTHONS`
on a processor of :data:`~noust.core.web_stack_lock.MACHINES` can install, and pip is run with
``--require-hashes --only-binary :all:``.

How a list is made, per Python:

1. ``uv pip compile`` resolves the table for that Python on each processor (glibc 2.28, wheels only),
   considering only releases at least :data:`COOLING_DAYS` days old: a release found broken or
   malicious in its first days is not taken. uv evaluates the markers for the target Python, which
   pip's ``--python-version`` does not (``exceptiongroup`` is needed below 3.11 only). The two
   processors must resolve to the same versions, or the list is not written.
2. PyPI's JSON says, for each pinned version, its files and their SHA-256. Every wheel that one of
   the target Pythons can install on one of the processors is listed (pip on Ubuntu 22.04 may choose
   another file of the same version than a newer pip does), no source archive is, and every pinned
   version must have at least one wheel for each processor.

The lists are made before a release and committed; ``tests/test_web_stack_lock.py`` fails when they
fall behind the table (``pyproject.toml``'s ``web`` extra). ``--check`` resolves again and says what
would change, without writing (it needs the network and is not part of the test run).

Needs ``uv`` (https://docs.astral.sh/uv/) and the ``packaging`` module, and the network (PyPI).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from packaging.tags import Tag, compatible_tags, cpython_tags  # noqa: E402
from packaging.utils import parse_wheel_filename  # noqa: E402

from noust.core import web_stack_lock  # noqa: E402
from noust.core.web_stack import REQUIREMENTS  # noqa: E402

#: Days a release must have been out before a list takes it.
COOLING_DAYS = 7

#: The newest glibc a resolution may assume: the oldest system that makes the copy has 2.35
#: (Ubuntu 22.04) and the RHEL family 9 has 2.34, so 2.28 leaves room. A wheel for a newer glibc of
#: a pinned version is still listed, for the pip of a newer system that prefers it.
RESOLVE_GLIBC = (2, 28)

#: The newest glibc whose wheels are listed.
LIST_GLIBC = (2, 40)

INDEX = "https://pypi.org/simple"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"


def _platforms(machine: str, newest: tuple[int, int]) -> list[str]:
    """The manylinux platform tags a processor with a glibc up to ``newest`` accepts."""
    tags = [f"manylinux_2_{minor}_{machine}" for minor in range(newest[1], 4, -1)]
    legacy = {
        "x86_64": ("manylinux2014", "manylinux2010", "manylinux1"),
        "aarch64": ("manylinux2014",),
    }
    return tags + [f"{name}_{machine}" for name in legacy[machine]]


def supported_tags(python: str, machine: str, newest: tuple[int, int]) -> set[Tag]:
    """
    Every wheel tag a CPython of a version installs on a processor.

    Args:
        python: ``3.11``.
        machine: ``x86_64`` or ``aarch64``.
        newest: The newest glibc to accept, ``(2, 28)``.

    Returns:
        The tags, the free-threaded build's left out.
    """
    major, minor = (int(part) for part in python.split("."))
    interpreter = f"cp{major}{minor}"
    platforms = _platforms(machine, newest)
    tags = set(cpython_tags(python_version=(major, minor), abis=[interpreter], platforms=platforms))
    tags |= set(
        compatible_tags(python_version=(major, minor), interpreter=interpreter, platforms=platforms)
    )
    return tags


def resolve(uv: str, python: str, machine: str, cutoff: str) -> dict[str, str]:
    """
    Resolve the console's table for one Python on one processor.

    Args:
        uv: The ``uv`` program.
        python: ``3.11``.
        machine: ``x86_64`` or ``aarch64``.
        cutoff: Releases uploaded after this moment are not considered.

    Returns:
        Each distribution's version, by canonical name.
    """
    argv = [
        uv,
        "pip",
        "compile",
        "--quiet",
        "--no-config",
        "--no-header",
        "--no-annotate",
        "--python-version",
        python,
        "--python-platform",
        f"{machine}-manylinux_{RESOLVE_GLIBC[0]}_{RESOLVE_GLIBC[1]}",
        "--only-binary",
        ":all:",
        "--exclude-newer",
        cutoff,
        "--index-url",
        INDEX,
        "-",
    ]
    result = subprocess.run(
        argv,
        input="\n".join(r.pip for r in REQUIREMENTS) + "\n",
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
        env={**os.environ, "UV_NO_CONFIG": "1"},
    )
    if result.returncode != 0:
        raise SystemExit(f"uv could not resolve Python {python} on {machine}:\n{result.stderr}")
    pins: dict[str, str] = {}
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, _, version = line.partition("==")
        if not version:
            raise SystemExit(f"uv wrote a line that is not a pin: {line!r}")
        pins[web_stack_lock.canonical(name.split("[", 1)[0])] = version.split(";", 1)[0].strip()
    return pins


def release_files(name: str, version: str) -> list[dict[str, object]]:
    """The files PyPI has for one version of a project."""
    url = PYPI_JSON.format(name=name, version=version)
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        document = json.load(response)
    files = document.get("urls")
    if not isinstance(files, list):
        raise SystemExit(f"PyPI gave no files for {name} {version}")
    return files


def wheel_hashes(name: str, version: str, python: str) -> list[str]:
    """
    The SHA-256 of every wheel of a version that a target can install.

    Args:
        name: The distribution.
        version: The pinned version.
        python: ``3.11``.

    Returns:
        The digests, sorted.

    Raises:
        SystemExit: When a processor has no wheel of it at all.
    """
    listed = {
        machine: supported_tags(python, machine, LIST_GLIBC) for machine in web_stack_lock.MACHINES
    }
    oldest = {
        machine: supported_tags(python, machine, RESOLVE_GLIBC)
        for machine in web_stack_lock.MACHINES
    }
    digests: set[str] = set()
    installable = dict.fromkeys(web_stack_lock.MACHINES, False)
    for entry in release_files(name, version):
        filename = str(entry.get("filename", ""))
        if entry.get("packagetype") != "bdist_wheel" or entry.get("yanked"):
            continue
        _name, wheel_version, _build, tags = parse_wheel_filename(filename)
        if (
            str(wheel_version) != version
            and web_stack_lock.canonical(str(wheel_version)) != version
        ):
            continue
        digest = (
            entry.get("digests", {}).get("sha256")
            if isinstance(entry.get("digests"), dict)
            else None
        )
        if not isinstance(digest, str):
            continue
        for machine in web_stack_lock.MACHINES:
            if tags & listed[machine]:
                digests.add(digest)
            if tags & oldest[machine]:
                installable[machine] = True
    missing = [machine for machine, ok in installable.items() if not ok]
    if missing:
        raise SystemExit(
            f"{name} {version} has no wheel for Python {python} on {', '.join(missing)}"
        )
    return sorted(digests)


def render(python: str, pins: dict[str, str], hashes: dict[str, list[str]]) -> str:
    """Write one list."""
    lines = [
        f"# The console's own packages for Python {python} on {' and '.join(web_stack_lock.MACHINES)}"
        " (Linux, glibc).",
        "# `noust web install` installs exactly this, with pip --require-hashes --only-binary :all:.",
        "# Written by scripts/generate_web_stack_lock.py from noust.core.web_stack.REQUIREMENTS, with",
        f"# releases at least {COOLING_DAYS} days old when it ran. Do not edit it by hand.",
        f"{web_stack_lock.INPUTS_PREFIX}{web_stack_lock.inputs_digest(r.pip for r in REQUIREMENTS)}",
    ]
    for name in sorted(pins):
        lines.append(f"{name}=={pins[name]} \\")
        digests = hashes[name]
        for index, digest in enumerate(digests):
            tail = " \\" if index < len(digests) - 1 else ""
            lines.append(f"    --hash=sha256:{digest}{tail}")
    return "\n".join(lines) + "\n"


def build(python: str, uv: str, cutoff: str) -> str:
    """Resolve, hash and write the text of one Python's list."""
    resolved = {
        machine: resolve(uv, python, machine, cutoff) for machine in web_stack_lock.MACHINES
    }
    first, *others = resolved.values()
    for machine, pins in zip(web_stack_lock.MACHINES[1:], others, strict=True):
        if pins != first:
            changed = sorted(set(pins.items()) ^ set(first.items()))
            raise SystemExit(f"Python {python} resolves differently on {machine}: {changed}")
    hashes = {name: wheel_hashes(name, version, python) for name, version in first.items()}
    return render(python, first, hashes)


def main(argv: Sequence[str] | None = None) -> int:
    """Write the lists, or with ``--check`` say what a new resolution would change."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument(
        "--check", action="store_true", help="resolve again and compare; write nothing"
    )
    parser.add_argument("--python", action="append", help="only this Python (3.11); repeatable")
    parser.add_argument("--uv", default=shutil.which("uv"), help="the uv program")
    args = parser.parse_args(argv)
    if not args.uv:
        print(
            "uv is needed: https://docs.astral.sh/uv/getting-started/installation/", file=sys.stderr
        )
        return 2
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=COOLING_DAYS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    pythons = args.python or list(web_stack_lock.PYTHONS)
    differ = False
    for python in pythons:
        if python not in web_stack_lock.PYTHONS:
            print(f"{python} is not one of {', '.join(web_stack_lock.PYTHONS)}", file=sys.stderr)
            return 2
        text = build(python, args.uv, cutoff)
        path = web_stack_lock.lock_path(python)
        if args.check:
            old = web_stack_lock.parse(path.read_text(encoding="utf-8"))[0] if path.exists() else {}
            new = web_stack_lock.parse(text)[0]
            for name in sorted(set(old) | set(new)):
                if old.get(name) != new.get(name):
                    differ = True
                    print(
                        f"python{python}: {name} {old.get(name) or '-'} -> {new.get(name) or '-'}"
                    )
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"wrote {path.relative_to(ROOT)} ({len(web_stack_lock.parse(text)[0])} packages)")
    if args.check and not differ:
        print("The lists are what a resolution today gives.")
    return 1 if differ else 0


if __name__ == "__main__":
    raise SystemExit(main())
