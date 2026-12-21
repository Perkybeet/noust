# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
What the central's container image promises that its scan (Trivy, in security.yml) would otherwise find out.

The base image is a floating tag, rebuilt when its maintainers choose, so the pip and the system
packages it carries can be behind a published fix on the day Noust builds on it. The Dockerfile
brings both up to date itself, before anything of Noust's goes in, and runs as nobody in particular.
What it takes from PyPI (pip included) is the list it carries, each version with its hashes, never what
PyPI has on the day it is built.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import tomllib
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

try:
    import tomllib
except ImportError:  # Python 3.10, where pytest itself brings tomli
    import tomli as tomllib

ROOT = Path(__file__).resolve().parent.parent
DOCKERFILE = ROOT / "packaging" / "container" / "Dockerfile"
LOCK = ROOT / "packaging" / "container" / "requirements.txt"


@pytest.fixture(scope="module")
def instructions() -> list[str]:
    """The Dockerfile's instructions, each joined onto one line and without comments."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    joined = re.sub(r"\\\n\s*", " ", text)
    return [
        line.strip() for line in joined.splitlines() if line.strip() and not line.startswith("#")
    ]


def index_of(instructions: list[str], needle: str) -> int:
    for position, line in enumerate(instructions):
        if needle in line:
            return position
    raise AssertionError(f"no instruction holds {needle!r}")


def test_the_system_packages_are_brought_up_to_date_when_the_image_is_built(
    instructions: list[str],
) -> None:
    assert "apt-get upgrade -y" in instructions[index_of(instructions, "apt-get update")]


def lock_entries() -> dict[str, tuple[str, list[str]]]:
    """Each pinned distribution of the list: its version and its hashes."""
    entries: dict[str, tuple[str, list[str]]] = {}
    text = re.sub(r"\\\n\s*", " ", LOCK.read_text(encoding="utf-8"))
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        spec, *options = line.split()
        name, _, version = spec.partition("==")
        assert version and re.fullmatch(r"[A-Za-z0-9._-]+", name), line
        assert options and all(o.startswith("--hash=sha256:") for o in options), line
        hashes = [o.removeprefix("--hash=sha256:") for o in options]
        assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes), line
        entries[canonicalize_name(name)] = (version, hashes)
    return entries


def test_what_comes_from_pypi_is_the_list_with_its_hashes(instructions: list[str]) -> None:
    installs = [line for line in instructions if "pip install" in line]
    assert len(installs) == 1, "every package the image takes goes in one place, from the list"
    commands = [part.strip() for part in installs[0].removeprefix("RUN ").split("&&")]
    pips = [command for command in commands if command.startswith("pip install")]

    from_list, wheel = pips
    assert "--require-hashes" in from_list and "--only-binary :all:" in from_list
    assert "--requirement /tmp/requirements.txt" in from_list
    assert "--no-deps" in wheel and wheel.endswith('-py3-none-any.whl"')
    assert "pip check" in commands
    assert commands.index("pip check") > commands.index(wheel)
    assert any(line == "COPY requirements.txt /tmp/requirements.txt" for line in instructions)


def test_the_list_pins_every_package_to_one_version_and_nothing_else() -> None:
    text = LOCK.read_text(encoding="utf-8")

    assert not re.search(r"^\s*-(?!-hash)", text, re.M), "no option but --hash (no index, no link)"
    assert not re.search(r"(git\+|file:|https?://)", re.sub(r"(?m)^#.*$", "", text))
    assert lock_entries()


def test_the_list_holds_what_noust_and_its_web_extra_ask_for_and_pip() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    wanted = [*project["dependencies"], *project["optional-dependencies"]["web"], "pip"]
    entries = lock_entries()

    for line in wanted:
        requirement = Requirement(line)
        name = canonicalize_name(requirement.name)
        assert name in entries, (
            f"{name} is not in {LOCK.name}: run scripts/generate_central_image_lock.py"
        )
        assert Version(entries[name][0]) in requirement.specifier, (
            f"{name}=={entries[name][0]} does not meet {line!r}: run "
            "scripts/generate_central_image_lock.py"
        )


def test_the_list_is_for_the_image_s_python(instructions: list[str]) -> None:
    base = [line.split()[1] for line in instructions if line.startswith("FROM ")][-1]
    python = re.fullmatch(r"python:(\d+\.\d+)-slim-\w+", base)
    assert python is not None

    assert f"# Python {python.group(1)}," in LOCK.read_text(encoding="utf-8")


def test_the_image_does_not_run_as_root_and_says_whether_it_is_well(
    instructions: list[str],
) -> None:
    users = [line for line in instructions if line.startswith("USER ")]

    assert users and users[-1] != "USER root"
    assert any(line.startswith("HEALTHCHECK ") for line in instructions)


def test_the_stage_that_downloads_and_the_image_that_runs_build_on_the_same_python(
    instructions: list[str],
) -> None:
    """
    The stage that fetches Docker's programs only needs a Python of any age, but a base that moves in one
    stage and not in the other is how the image ends up carrying advisories of a Python nobody chose.
    """
    bases = [line.split()[1] for line in instructions if line.startswith("FROM ")]

    assert len(bases) == 2
    assert bases[0] == bases[1]
    assert re.fullmatch(r"python:3\.\d+-slim-bookworm", bases[0])
