# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
A tree put back from a backup is the checkout of the commit it came from.

With git itself: what is asked is what the next update finds, and git is who answers it.
"""

from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path

import pytest

from noust.core.fs import RealFileSystem
from noust.core.logger import Logger
from noust.core.runner import SubprocessRunner
from noust.managers.restored_checkout import carry_over
from noust.managers.source_manager import SourceManager

pytestmark = pytest.mark.allow_subprocess


class Place:
    """An application at its second commit, and the files a backup took of it at the first."""

    def __init__(self, root: Path) -> None:
        """
        Args:
            root: Where everything lives.
        """
        self.origin, self.app = root / "origin", root / "app"
        self.previous, self.archive = root / "previous", root / "archive"
        self.origin.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.origin)
        self.commit("1")
        self.git("clone", "-q", f"file://{self.origin}", str(self.app), cwd=root)
        self.first = self.head()
        shutil.copytree(self.app, self.archive, ignore=shutil.ignore_patterns(".git", "build"))
        (self.archive / "upload.txt").write_text("somebody's")
        self.commit("2")
        self.git("pull", "-q", cwd=self.app)

    def git(self, *args: str, cwd: Path) -> str:
        """Run git as whoever keeps the repository; what it printed."""
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout.strip()

    def commit(self, version: str) -> None:
        """Publish a version of the application, its committed ``build/`` included."""
        (self.origin / "build").mkdir(exist_ok=True)
        for name in ("VERSION", "build/out.js"):
            (self.origin / name).write_text(version)
        self.git("add", "-A", cwd=self.origin)
        self.git("commit", "-q", "-m", version, cwd=self.origin)

    def head(self) -> str:
        """The commit the application's checkout says it is on."""
        return self.git("rev-parse", "HEAD", cwd=self.app)

    def restore(self, commit: str | None) -> str:
        """Put the archive in the application's place, as a restore does; what was said."""
        said = io.StringIO()
        self.app.rename(self.previous)
        shutil.copytree(self.archive, self.app)
        carry_over(
            self.previous,
            self.app,
            (".git",),
            commit=commit,
            fs=RealFileSystem(),
            runner=SubprocessRunner(),
            logger=Logger(no_color=True, stream=said),
        )
        return " ".join(said.getvalue().split())


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Place:
    """The application, with a git configuration of its own."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return Place(tmp_path)


def test_the_checkout_is_on_the_commit_the_backup_was_taken_at(place: Place) -> None:
    place.restore(place.first[:12])

    assert place.head() == place.first
    assert (place.app / "VERSION").read_text() == "1"
    # Committed and left out of the archive: without it the build would be of another tree.
    assert (place.app / "build" / "out.js").read_text() == "1"
    assert place.git("status", "--porcelain", cwd=place.app) == "?? upload.txt"


def test_the_next_update_brings_what_the_branch_has(
    place: Place, monkeypatch: pytest.MonkeyPatch
) -> None:
    place.restore(place.first[:12])

    # The fixture's origin is a directory, which a pull of a server is not allowed.
    monkeypatch.setattr("noust.managers.source_manager._GIT_SAFE_CONFIG", ())
    SourceManager(runner=SubprocessRunner()).pull(place.app)

    assert (place.app / "VERSION").read_text() == "2"
    assert (place.app / "build" / "out.js").read_text() == "2"
    assert (place.app / "upload.txt").read_text() == "somebody's"
    assert place.git("symbolic-ref", "--short", "HEAD", cwd=place.app) == "main"


def test_what_was_changed_by_hand_in_the_restored_files_stays(place: Place) -> None:
    (place.archive / "VERSION").write_text("1, by hand")

    place.restore(place.first)

    assert (place.app / "VERSION").read_text() == "1, by hand"
    assert place.head() == place.first


@pytest.mark.parametrize("commit", [None, "0" * 40, "--all"])
def test_a_commit_the_history_does_not_have_leaves_it_where_it_was(
    place: Place, commit: str | None
) -> None:
    second = place.head()

    said = place.restore(commit)

    assert place.head() == second
    assert ("stays on the" in said) is (commit is not None)


def test_a_history_that_names_programs_is_kept_and_none_is_run(
    place: Place, tmp_path: Path
) -> None:
    ran = tmp_path / "ran"
    second = place.head()
    place.git("config", "filter.x.smudge", f"touch {ran}", cwd=place.app)

    said = place.restore(place.first)

    assert "names programs to run" in said
    assert place.head() == second and not ran.exists()


def test_the_hooks_of_a_history_are_not_run(place: Place, tmp_path: Path) -> None:
    ran = tmp_path / "ran"
    for name in ("post-index-change", "reference-transaction", "post-checkout"):
        hook = place.app / ".git" / "hooks" / name
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(f"#!/bin/sh\ntouch {ran}\n")
        hook.chmod(0o755)

    place.restore(place.first)

    assert place.head() == place.first and not ran.exists()
