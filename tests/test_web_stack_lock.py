# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
The lists of the console's packages Noust carries, held to the table and to ``pyproject.toml``.

Noust's own copy of the console's packages is installed as root from these lists, by hash and as
wheels only (``noust.core.web_stack_lock``). They are written by
``scripts/generate_web_stack_lock.py``; this fails when one is missing, was made from other inputs
than the table has now, pins a version the table or the ``web`` extra does not admit, or holds a
line that would let pip fetch something the list does not name. And no other place of the code may
hand pip a set of packages that is not this list.
"""

from __future__ import annotations

import ast
import itertools
import re
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

from noust.core import web_stack_lock
from noust.core.web_stack import REQUIREMENTS, judge

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "noust"
PACKAGED = SRC / "core" / "web_stack_locks"

#: A line of a list: a comment, a pin that continues on the next line, or a hash.
_LINE = re.compile(
    r"#.*|[a-z0-9][a-z0-9-]*==[0-9][0-9a-z.+!-]* \\|    --hash=sha256:[0-9a-f]{64}( \\)?"
)


def _list_text(python: str) -> str:
    return (PACKAGED / f"python{python}.txt").read_text(encoding="utf-8")


def _web_extra() -> dict[str, Requirement]:
    extra = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"][
        "optional-dependencies"
    ]["web"]
    return {web_stack_lock.canonical(Requirement(t).name): Requirement(t) for t in extra}


def test_the_lists_are_the_ones_the_package_carries() -> None:
    assert web_stack_lock.LOCK_DIR == PACKAGED


def test_there_is_one_list_per_python_and_nothing_else() -> None:
    assert sorted(p.name for p in PACKAGED.iterdir()) == sorted(
        f"python{python}.txt" for python in web_stack_lock.PYTHONS
    )


@pytest.mark.parametrize("python", web_stack_lock.PYTHONS)
class TestEachList:
    def test_it_was_made_from_the_table_as_it_is_now(self, python: str) -> None:
        """A floor or a ceiling moved in the table (and so in pyproject.toml) needs a new list."""
        _pins, _hashes, inputs = web_stack_lock.parse(_list_text(python))

        assert inputs == web_stack_lock.inputs_digest(r.pip for r in REQUIREMENTS), (
            "run python scripts/generate_web_stack_lock.py"
        )

    def test_every_package_of_the_table_is_pinned_where_the_table_and_the_extra_admit(
        self, python: str
    ) -> None:
        pins, _hashes, _inputs = web_stack_lock.parse(_list_text(python))
        extra = _web_extra()

        for requirement in REQUIREMENTS:
            name = web_stack_lock.canonical(requirement.distribution)
            assert name in pins, f"{name} is not in python{python}.txt"
            version = Version(pins[name])
            assert Requirement(requirement.pip).specifier.contains(version), (name, version)
            assert extra[name].specifier.contains(version), (name, version)

    def test_what_it_pins_is_a_stack_the_console_runs_on(self, python: str) -> None:
        pins, _hashes, _inputs = web_stack_lock.parse(_list_text(python))

        assert judge(pins, "environment").valid

    def test_every_pin_carries_hashes_and_no_line_points_pip_elsewhere(self, python: str) -> None:
        """No index, link, file, marker or option: pip reads the list and only the list."""
        text = _list_text(python)
        pins, hashes, _inputs = web_stack_lock.parse(text)

        for number, line in enumerate(text.splitlines(), 1):
            assert _LINE.fullmatch(line), f"python{python}.txt:{number}: {line!r}"
        assert pins and set(hashes) == set(pins)
        for name, digests in hashes.items():
            assert digests, f"{name} has no hash"
            assert len(set(digests)) == len(digests), f"{name} repeats a hash"

    def test_it_reads_the_same_way_pip_does(self, python: str) -> None:
        """Every pin line is one requirement pip would read as name==version, nothing more."""
        pins, _hashes, _inputs = web_stack_lock.parse(_list_text(python))

        for name, version in pins.items():
            parsed = Requirement(f"{name}=={version}")
            assert not parsed.extras and parsed.marker is None and parsed.url is None


def test_the_lists_travel_in_every_package() -> None:
    """The wheel, the sdist, and through them the deb, the rpm and the central's image."""
    package_data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"][
        "setuptools"
    ]["package-data"]["noust"]
    manifest = (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()

    assert "core/web_stack_locks/*.txt" in package_data
    assert "recursive-include src/noust/core/web_stack_locks *.txt" in manifest


#: The places of the code that run ``pip install`` (or pipx's) with what they install, and why. The
#: console's packages are installed only from this Noust's list: a new place that hands pip a set
#: of its own fails here.
PIP_INSTALLS: dict[str, str] = {
    "core/web_stack.py:pip_install_argv": "the console's packages: this Noust's list, by hash",
    "managers/self_update.py:<module>": (
        "Noust itself, installed by pip or pipx: trusts PyPI's attestations and TLS, without "
        "hashes, as docs/SECURITY-MODEL.md says; the console's packages come after, from the list"
    ),
}


def _pip_installs() -> dict[str, list[ast.AST]]:
    """Every list or tuple of words in ``src`` that runs pip's or pipx's install, by its function."""
    found: dict[str, list[ast.AST]] = {}
    starts = {("pip", "install"), ("pipx", "upgrade"), ("pipx", "runpip")}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            if not isinstance(node, ast.List | ast.Tuple):
                continue
            words = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
            if not starts & set(itertools.pairwise(words)):
                continue
            owner: ast.AST | None = node
            while owner is not None and not isinstance(
                owner, ast.FunctionDef | ast.AsyncFunctionDef
            ):
                owner = parents.get(owner)
            name = owner.name if owner is not None else "<module>"
            found.setdefault(f"{path.relative_to(SRC).as_posix()}:{name}", []).append(node)
    return found


def test_only_the_listed_places_run_pip_install() -> None:
    assert sorted(_pip_installs()) == sorted(PIP_INSTALLS)


def test_the_console_packages_are_installed_by_hash_and_as_wheels() -> None:
    for node in _pip_installs()["core/web_stack.py:pip_install_argv"]:
        words = [e.value for e in ast.walk(node) if isinstance(e, ast.Constant)]
        assert "--require-hashes" in words and "--only-binary" in words and ":all:" in words


def test_this_interpreter_has_a_list() -> None:
    """The suite runs on a Python a server can run Noust on: it has a list."""
    assert f"{sys.version_info.major}.{sys.version_info.minor}" in web_stack_lock.PYTHONS
