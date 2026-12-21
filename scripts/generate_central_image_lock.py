#!/usr/bin/env python3
# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Write the list of Python packages the central's image installs (``packaging/container/requirements.txt``).

The image installs Noust's wheel with ``--no-deps``, after everything it needs from this list, with
``pip --require-hashes --only-binary :all:``: what goes in is what the list says, never what PyPI has on
the day the image is built. The list pins every package of the closure of Noust's own requirements and
its ``web`` extra (``pyproject.toml``), and pip, to one version, with the SHA-256 of every wheel of it
that the image's Python (the ``FROM`` of the Dockerfile) installs on either processor the image is built
for.

How it is made:

1. ``uv pip compile`` resolves the requirements for that Python on each processor (glibc of the image's
   Debian, wheels only), considering only releases at least :data:`COOLING_DAYS` days old: a release
   found broken or malicious in its first days is not taken. The two processors must resolve to the
   same versions, or the list is not written.
2. PyPI's JSON says, for each pinned version, its files and their SHA-256. Every wheel that the image's
   Python can install on one of the processors is listed, no source archive is, and every pinned
   version must have a wheel for each processor.

The list is made before a release and committed; ``tests/test_central_image.py`` fails when it falls
behind ``pyproject.toml`` or the Dockerfile. ``--check`` resolves again and says what would change,
without writing (it needs the network and is not part of the test run).

Needs ``uv`` (https://docs.astral.sh/uv/), the ``packaging`` module and the network (PyPI).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

from packaging.requirements import Requirement
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - only on 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / "packaging" / "container" / "Dockerfile"
LOCK = ROOT / "packaging" / "container" / "requirements.txt"

#: Days a release must have been out before the list takes it.
COOLING_DAYS = 7

#: The processors the release builds the image for.
MACHINES = ("x86_64", "aarch64")

#: Debian 12's glibc, which the image's base runs on.
GLIBC = (2, 36)

#: Installed with the rest, so the pip that installs Noust is the list's and not the base image's.
EXTRA = ("pip",)

INDEX = "https://pypi.org/simple"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"

HEADER = """\
# The Python packages of the central's image, each with the SHA-256 of every wheel of it the image can
# install. Written by scripts/generate_central_image_lock.py; do not edit by hand.
# Python {python}, {machines}, glibc {glibc}; releases out before {cutoff}.
"""


def image_python(dockerfile: Path = DOCKERFILE) -> str:
    """
    The Python the image runs.

    Args:
        dockerfile: The image's Dockerfile.

    Returns:
        ``3.15``, read from its last ``FROM python:<version>-slim-...``.

    Raises:
        SystemExit: The Dockerfile names no such base.
    """
    found = re.findall(
        r"^FROM python:(\d+\.\d+)-slim", dockerfile.read_text(encoding="utf-8"), re.M
    )
    if not found:
        raise SystemExit(f"{dockerfile}: no FROM python:<version>-slim line")
    return str(found[-1])


def requirements(pyproject: Path = ROOT / "pyproject.toml") -> list[str]:
    """
    What the image needs installed beside Noust's wheel.

    Args:
        pyproject: The project file.

    Returns:
        Noust's requirements and its ``web`` extra's, as written there, and pip.
    """
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    return [*project["dependencies"], *project["optional-dependencies"]["web"], *EXTRA]


def required_names(pyproject: Path = ROOT / "pyproject.toml") -> set[str]:
    """
    The distributions the image needs, by canonical name.

    Args:
        pyproject: The project file.

    Returns:
        The names of :func:`requirements`.
    """
    return {canonicalize_name(Requirement(line).name) for line in requirements(pyproject)}


def supported_tags(python: str, machine: str) -> set[Tag]:
    """
    Every wheel tag the image's CPython installs on a processor.

    Args:
        python: ``3.15``.
        machine: ``x86_64`` or ``aarch64``.

    Returns:
        The tags, the free-threaded build's left out.
    """
    major, minor = (int(part) for part in python.split("."))
    interpreter = f"cp{major}{minor}"
    platforms = [f"manylinux_2_{glibc}_{machine}" for glibc in range(GLIBC[1], 4, -1)]
    platforms += [f"manylinux2014_{machine}"]
    if machine == "x86_64":
        platforms += ["manylinux2010_x86_64", "manylinux1_x86_64"]
    tags = set(cpython_tags(python_version=(major, minor), abis=[interpreter], platforms=platforms))
    tags |= set(
        compatible_tags(python_version=(major, minor), interpreter=interpreter, platforms=platforms)
    )
    return tags


def resolve(uv: str, python: str, machine: str, cutoff: str) -> dict[str, str]:
    """
    Resolve the image's requirements for its Python on one processor.

    Args:
        uv: The ``uv`` program.
        python: ``3.15``.
        machine: ``x86_64`` or ``aarch64``.
        cutoff: Releases uploaded after this moment are not considered.

    Returns:
        Each distribution's version, by canonical name.
    """
    with tempfile.TemporaryDirectory() as work:
        wanted = Path(work) / "in.txt"
        wanted.write_text("\n".join(requirements()) + "\n", encoding="utf-8")
        argv = [
            uv,
            "pip",
            "compile",
            "--quiet",
            "--no-header",
            "--no-annotate",
            "--index-url",
            INDEX,
            "--python-version",
            python,
            "--python-platform",
            f"{machine}-manylinux_2_{GLIBC[1]}",
            "--only-binary",
            ":all:",
            "--exclude-newer",
            cutoff,
            str(wanted),
        ]
        out = subprocess.run(argv, check=True, capture_output=True, text=True, timeout=300).stdout
    pins: dict[str, str] = {}
    for line in out.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        name, _, version = line.partition("==")
        pins[canonicalize_name(name.split("[", 1)[0])] = version.strip()
    return pins


def wheel_hashes(name: str, version: str, python: str) -> list[str]:
    """
    The SHA-256 of every wheel of a version the image installs on either processor.

    Args:
        name: The distribution.
        version: Its pinned version.
        python: ``3.15``.

    Returns:
        The hashes, sorted.

    Raises:
        SystemExit: A processor has no wheel of that version.
    """
    with urllib.request.urlopen(PYPI_JSON.format(name=name, version=version), timeout=60) as answer:
        files = json.load(answer)["urls"]
    hashes: set[str] = set()
    for machine in MACHINES:
        tags = supported_tags(python, machine)
        fitting = [
            item["digests"]["sha256"]
            for item in files
            if item["filename"].endswith(".whl")
            and set(parse_wheel_filename(item["filename"])[3]) & tags
        ]
        if not fitting:
            raise SystemExit(f"{name}=={version} has no wheel for Python {python} on {machine}")
        hashes.update(fitting)
    return sorted(hashes)


def render(pins: dict[str, str], python: str, cutoff: str) -> str:
    """
    The list, as pip reads it.

    Args:
        pins: Each distribution's version.
        python: ``3.15``.
        cutoff: The moment releases had to be out by.

    Returns:
        The file's text.
    """
    lines = [
        HEADER.format(
            python=python,
            machines=" and ".join(MACHINES),
            glibc=".".join(map(str, GLIBC)),
            cutoff=cutoff,
        )
    ]
    for name in sorted(pins):
        hashes = wheel_hashes(name, pins[name], python)
        lines.append(f"{name}=={pins[name]} \\\n")
        lines.extend(f"    --hash=sha256:{digest} \\\n" for digest in hashes[:-1])
        lines.append(f"    --hash=sha256:{hashes[-1]}\n")
    return "".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="say what would change, write nothing")
    args = parser.parse_args(argv)
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is needed: https://docs.astral.sh/uv/")
    python = image_python()
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    cutoff = (now - dt.timedelta(days=COOLING_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    resolved = {machine: resolve(uv, python, machine, cutoff) for machine in MACHINES}
    first, *others = resolved.values()
    for machine, pins in zip(MACHINES[1:], others, strict=True):
        if pins != first:
            raise SystemExit(f"{MACHINES[0]} and {machine} resolve to different versions")
    text = render(first, python, cutoff)
    if args.check:
        old = (
            set(re.findall(r"^(\S+==\S+)", LOCK.read_text(encoding="utf-8"), re.M))
            if LOCK.exists()
            else set()
        )
        new = set(re.findall(r"^(\S+==\S+)", text, re.M))
        for line in sorted(old - new):
            print(f"- {line}")
        for line in sorted(new - old):
            print(f"+ {line}")
        return 1 if old != new else 0
    LOCK.write_text(text, encoding="utf-8")
    print(f"{LOCK.relative_to(ROOT)}: {len(first)} packages for Python {python}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
