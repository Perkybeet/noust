# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Root copies a tree another account writes in without following anything in it.

A release is written by the account that builds it and then owned by the one it runs as, so what is
in it, links included, is theirs to choose, and to change while root works on it. The copy of a tree
(``FileSystem.copy_tree``) goes through no link at any level; what a build leaves is put together by
the build's own account; and nothing else in the code copies a tree or changes an owner by name
without being named, with its reason, at the end of this file.
"""

from __future__ import annotations

import ast
import os
import stat
from pathlib import Path
from typing import Any

import pytest

from noust.core import fs as fs_module
from noust.core.exceptions import DeploymentError
from noust.core.fs import RealFileSystem
from noust.core.runner import FakeRunner
from noust.core.store import NoustStore
from noust.deployers.helpers.sandbox import SandboxState
from noust.deployers.nextjs import NextJSDeployer
from tests.support.build_sandbox import as_root  # noqa: F401  (the fixture)

SRC = Path(__file__).resolve().parents[1] / "src" / "noust"


@pytest.fixture
def places(tmp_path: Path) -> tuple[Path, Path, Path]:
    """The tree to copy, where it goes, and a directory of the server outside both."""
    source, outside = tmp_path / "source", tmp_path / "outside"
    (source / "deep" / "er").mkdir(parents=True)
    (source / "file.txt").write_text("own")
    (source / "deep" / "er" / "file.txt").write_text("own")
    outside.mkdir()
    (outside / "kept.txt").write_text("the server's")
    return source, tmp_path / "target", outside


def _listing(directory: Path) -> list[str]:
    return sorted(str(path.relative_to(directory)) for path in directory.rglob("*"))


class TestCopyTree:
    def test_a_source_that_is_a_link_is_refused(self, places: tuple[Path, Path, Path]) -> None:
        source, target, outside = places
        link = source.parent / "link"
        link.symlink_to(outside)
        with pytest.raises(OSError, match="symbolic link"):
            RealFileSystem().copy_tree(link, target)
        assert not target.exists() or _listing(target) == []

    def test_a_target_that_is_a_link_is_refused(self, places: tuple[Path, Path, Path]) -> None:
        source, target, outside = places
        target.symlink_to(outside)
        with pytest.raises(OSError, match="symbolic link"):
            RealFileSystem().copy_tree(source, target)
        assert _listing(outside) == ["kept.txt"]

    def test_a_directory_of_the_target_that_is_a_link_is_refused(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        source, target, outside = places
        target.mkdir()
        (target / "deep").symlink_to(outside)
        with pytest.raises(OSError, match="symbolic link"):
            RealFileSystem().copy_tree(source, target)
        assert _listing(outside) == ["kept.txt"]

    def test_a_file_of_the_target_that_is_a_link_is_replaced(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        source, target, outside = places
        target.mkdir()
        (target / "file.txt").symlink_to(outside / "kept.txt")
        RealFileSystem().copy_tree(source, target)
        assert (outside / "kept.txt").read_text() == "the server's"
        assert not (target / "file.txt").is_symlink()
        assert (target / "file.txt").read_text() == "own"

    def test_a_link_inside_the_source_is_copied_as_the_link_it_is(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        """What pnpm fills ``node_modules`` with, and what leads to ``shared/``."""
        source, target, outside = places
        (source / "to-a-file").symlink_to("deep/er/file.txt")
        (source / "to-a-directory").symlink_to(outside)
        (source / "to-nothing").symlink_to("../shared/uploads")
        fs = RealFileSystem()
        fs.copy_tree(source, target)
        fs.copy_tree(source, target)  # onto what is already there
        assert os.readlink(target / "to-a-file") == "deep/er/file.txt"
        assert os.readlink(target / "to-a-directory") == str(outside)
        assert os.readlink(target / "to-nothing") == "../shared/uploads"

    @pytest.mark.parametrize("swapped", ["source", "target"])
    def test_a_directory_swapped_for_a_link_while_it_is_copied_changes_nothing(
        self, places: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, swapped: str
    ) -> None:
        """The account that owns the tree acts between the look at an entry and its copy."""
        source, target, outside = places
        (target / "deep").mkdir(parents=True)
        victim = (source if swapped == "source" else target) / "deep"
        real = fs_module._open_directory

        def swap_first(name: Any, parent: int | None, shown: str) -> int:
            if shown == str(victim):
                victim.rename(victim.with_name("moved"))
                victim.symlink_to(outside)
            return real(name, parent, shown)

        monkeypatch.setattr(fs_module, "_open_directory", swap_first)
        with pytest.raises(OSError, match="symbolic link"):
            RealFileSystem().copy_tree(source, target)
        assert _listing(outside) == ["kept.txt"]
        assert "the server's" not in [p.read_text() for p in target.rglob("*.txt") if p.is_file()]

    def test_the_copy_is_the_same_tree(self, places: tuple[Path, Path, Path]) -> None:
        source, target, _ = places
        (source / "deep").chmod(0o2750)
        (source / "file.txt").chmod(0o640)
        os.utime(source / "file.txt", (1_000_000, 1_000_000))
        os.utime(source / "deep", (2_000_000, 2_000_000))
        (source / "empty").mkdir()
        (source / "bytes").write_bytes(os.urandom(3 * 1024 * 1024))
        RealFileSystem().copy_tree(source, target)
        assert _listing(target) == _listing(source)
        assert (target / "bytes").read_bytes() == (source / "bytes").read_bytes()
        assert stat.S_IMODE((target / "file.txt").stat().st_mode) == 0o640
        assert stat.S_IMODE((target / "deep").stat().st_mode) == 0o2750
        assert (target / "file.txt").stat().st_mtime == 1_000_000
        assert (target / "deep").stat().st_mtime == 2_000_000

    def test_a_file_does_not_carry_the_right_to_run_as_its_owner(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        source, target, _ = places
        (source / "file.txt").chmod(0o6755)
        RealFileSystem().copy_tree(source, target)
        assert stat.S_IMODE((target / "file.txt").stat().st_mode) == 0o755

    def test_what_is_not_a_file_is_refused_and_not_waited_on(
        self, places: tuple[Path, Path, Path]
    ) -> None:
        source, target, _ = places
        os.mkfifo(source / "pipe")
        with pytest.raises(OSError, match="not a file"):
            RealFileSystem().copy_tree(source, target)


class TestStandaloneServer:
    """Next.js leaves the server without its assets; the build puts them beside it."""

    @pytest.fixture
    def deployer(self, tmp_path: Path, as_root: Any, store: NoustStore) -> NextJSDeployer:  # noqa: F811
        made = NextJSDeployer(runner=FakeRunner())
        root = tmp_path / "apps" / "shop-example-com"
        made.configure("shop.example.com", "https://example.com/x.git", app_path=root)
        made._layout = "releases"
        made._sandbox_regime = SandboxState(domain="shop.example.com", mode="on")
        made._sandbox_cache = root.parent / "cache"
        made._sandbox_tree = made.build_path
        release = made.build_path
        (release / ".next" / "standalone" / ".next").mkdir(parents=True)
        (release / ".next" / "static").mkdir()
        (release / "public").mkdir()
        (release / "next.config.js").write_text('module.exports = { output: "standalone" }')
        return made

    def test_the_build_account_copies_them(self, deployer: NextJSDeployer) -> None:
        assert deployer.post_build()
        ran = deployer.runner.sandboxed  # type: ignore[attr-defined]
        assert [list(argv) for argv, _ in ran] == [
            ["mkdir", "-p", ".next/standalone/.next/static"],
            ["cp", "-a", ".next/static/.", ".next/standalone/.next/static"],
            ["mkdir", "-p", ".next/standalone/public"],
            ["cp", "-a", "public/.", ".next/standalone/public"],
        ]
        assert {(spec.user, spec.strict) for _, spec in ran} == {("noust-build", True)}

    def test_a_copy_that_fails_fails_the_build_with_its_output(
        self, deployer: NextJSDeployer
    ) -> None:
        deployer.runner.script(["cp", "-a", "public/."], exit_code=1, stderr="cp: denied")  # type: ignore[attr-defined]
        with pytest.raises(DeploymentError) as caught:
            deployer.post_build()
        assert "public" in caught.value.message and "cp: denied" in caught.value.details


# ---------------------------------------------------------------------------
# The next copy
# ---------------------------------------------------------------------------

#: Calls that follow what a name leads to, outside ``core/fs.py``, and why each may.
NAMED = {
    # The central's and the server's own state: directories only root writes in.
    "central/backup.py: _copy_tree": "the central's data directory",
    "managers/self_backup.py: _stage_tree": "Noust's configuration and state",
    "managers/self_backup.py: _stage_pg_globals": "a dump root has just made",
    "managers/self_backup.py: _stage_units": "/etc/systemd/system",
    "managers/self_restore.py: _place": "a staging directory of root's",
    "managers/self_restore.py: _plan_reseal": "a staging directory of root's",
    "managers/store_location.py: _keep_a_copy": "the folders the store moves between",
    "managers/store_location.py: _write": "the folders the store moves between",
    "core/utils.py: copy_file": "a helper for files of root's",
    # The operator's laptop or shell, as whoever runs the command.
    "cli/commands/app_files.py: get_command": "the copy the manager has just made",
}

_FOLLOWING = {"copy", "copy2", "copyfile", "copytree", "move"}


def test_no_other_code_copies_a_tree_by_name() -> None:
    """``shutil`` follows a link in the way of what it copies; the filesystem seam does not."""
    found = set()
    for path in sorted(SRC.rglob("*.py")):
        if path == SRC / "core" / "fs.py":
            continue
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef) and any(
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and (
                    (node.value.id == "shutil" and node.attr in _FOLLOWING)
                    or (node.value.id == "os" and node.attr in {"chown", "lchown"})
                )
                for node in ast.walk(function)
            ):
                found.add(f"{path.relative_to(SRC)}: {function.name}")
    assert found == set(NAMED)


def test_root_runs_no_program_that_copies_a_tree() -> None:
    """``cp -a`` opens each directory by its path: one swapped for a link is copied from outside."""
    found = {
        f"{path.relative_to(SRC)}: {function.name}"
        for path in sorted(SRC.rglob("*.py"))
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.List)
        and [e.value for e in node.elts[:2] if isinstance(e, ast.Constant)]
        in (["cp", "-a"], ["cp", "-r"], ["cp", "-R"])
    }
    # As the build's account, in the sandbox.
    assert found == {"deployers/nextjs.py: post_build"}


def test_no_step_around_a_build_changes_the_tree_as_root() -> None:
    """
    ``pre_build``, ``post_build`` and the like run in Noust's own process, as root, on a tree the
    build's account has just written: what they change goes through ``_run``, as that account.
    """
    found = []
    for path in sorted((SRC / "deployers").rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef) or function.name not in {
                "pre_install",
                "post_install",
                "pre_build",
                "post_build",
            }:
                continue
            found += [
                f"{path.relative_to(SRC)}: {function.name} calls self.fs.{node.attr}"
                for node in ast.walk(function)
                if isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Attribute)
                and node.value.attr == "fs"
            ]
    assert found == []
