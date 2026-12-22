# Copyright (c) 2024-2026 Yago López Prado
# SPDX-License-Identifier: AGPL-3.0-or-later

"""
Tests for the ownership hand-over helpers.

:func:`~noust.core.appdir.permissions.hand_over_tree` covers a deployed
application tree and only warns on failure, because the build is already good
and an app that never writes to its own directory runs fine regardless.
:func:`~noust.core.appdir.permissions.hand_over_file` exists for the
single files a restore or a database engine hands to another account - a
Redis snapshot, a staged database dump - where the caller cannot shrug off a
failure: reporting "restored" over a file still owned by root is exactly the
silent failure CONTRIBUTING.md rule 2 exists to remove.
"""

from __future__ import annotations

import ast
import errno
import grp
import io
import os
import pwd
from pathlib import Path

import pytest

from noust.core.appdir.permissions import chown_tree, hand_over_file, hand_over_tree
from noust.core.fs import RealFileSystem, _set_owner_entry
from noust.core.logger import Logger
from noust.core.runner import FakeRunner
from tests.conftest import OwnershipChange


def quiet(stream: io.StringIO | None = None) -> Logger:
    return Logger(no_color=True, stream=stream or io.StringIO())


@pytest.mark.parametrize(
    ("euid", "prefix"), [(0, ["runuser", "-u", "shop", "--"]), (1000, [])], ids=["root", "central"]
)
def test_a_tree_is_opened_up_by_the_account_that_owns_it_and_not_by_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, euid: int, prefix: list[str]
) -> None:
    """
    ``chmod -R`` works by name, and the account's processes may be writing in the tree.

    A file of it swapped for a link changes the mode of what the link names: run by the account,
    that can only be something of its own. A central in a container is not root and has no account
    to change to.
    """
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    runner = FakeRunner()

    hand_over_tree(
        tmp_path, user="shop", group="www-data", runner=runner, fs=RealFileSystem(), logger=quiet()
    )

    assert [list(call) for call in runner.calls] == [
        ["chown", "-R", "shop:www-data", str(tmp_path)],
        [*prefix, "chmod", "-R", "u+rwX,g+rX,o+rX", str(tmp_path)],
    ]


def test_hand_over_file_gives_the_entry_its_owner_and_mode(
    tmp_path: Path, ownership_changes: list[OwnershipChange]
) -> None:
    target = tmp_path / "dump.rdb"
    target.write_text("x")
    target.chmod(0o600)

    ok = hand_over_file(target, user="redis", group="redis", mode=0o640, logger=quiet())

    assert ok is True
    assert ownership_changes == [OwnershipChange(target, "redis", "redis", 0o640)]
    assert target.stat().st_mode & 0o7777 == 0o640


def test_hand_over_file_reports_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed hand-over must not be reported as a completed one."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(RealFileSystem, "set_owner", refuse)
    out = io.StringIO()
    target = tmp_path / "dump.rdb"
    target.write_text("x")

    ok = hand_over_file(target, user="redis", group="redis", mode=0o640, logger=quiet(out))

    assert ok is False
    assert "Operation not permitted" in out.getvalue()


@pytest.mark.real_ownership
def test_hand_over_file_reports_an_account_that_does_not_exist(tmp_path: Path) -> None:
    out = io.StringIO()
    target = tmp_path / "dump.rdb"
    target.write_text("x")
    target.chmod(0o600)

    ok = hand_over_file(
        target, user="no-such-account-x9", group="no-such-group-x9", mode=0o644, logger=quiet(out)
    )

    assert ok is False
    assert "no such account" in out.getvalue()
    assert target.stat().st_mode & 0o7777 == 0o600


@pytest.mark.real_ownership
def test_hand_over_file_changes_the_inode_and_never_a_link_s_target(tmp_path: Path) -> None:
    """
    The hand-over is made on the pinned entry, never on the path by name.

    It used to check for a link and then run ``chown user:group path``: in a
    directory the engine's account owns (/etc/redis), that account swaps a
    link to /etc/shadow in between and root hands the target over.
    """
    victim = tmp_path / "shadow"
    victim.write_text("root:x:0\n")
    victim.chmod(0o640)
    link = tmp_path / "redis.conf"
    link.symlink_to(victim)
    me = pwd.getpwuid(os.getuid()).pw_name
    group = grp.getgrgid(os.getgid()).gr_name

    ok = hand_over_file(link, user=me, group=group, mode=0o666, logger=quiet())

    assert ok is False
    assert victim.stat().st_mode & 0o7777 == 0o640
    with pytest.raises(OSError) as raised:
        _set_owner_entry(link, os.getuid(), os.getgid(), 0o666)
    assert raised.value.errno == errno.ELOOP


@pytest.mark.real_ownership
def test_hand_over_file_never_carries_setuid_setgid_or_sticky(tmp_path: Path) -> None:
    target = tmp_path / "file"
    target.write_text("x")
    me = pwd.getpwuid(os.getuid()).pw_name
    group = grp.getgrgid(os.getgid()).gr_name

    ok = hand_over_file(target, user=me, group=group, mode=0o7755, logger=quiet())

    assert ok is True
    assert target.stat().st_mode & 0o7777 == 0o755


@pytest.mark.real_ownership
def test_write_text_gives_the_owner_to_the_temporary_file_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner is applied through the descriptor, so nothing follows the name after."""
    seen: list[int] = []
    real_fchown = os.fchown

    def fchown(fd: int, uid: int, gid: int) -> None:
        seen.append(fd)
        real_fchown(fd, uid, gid)

    monkeypatch.setattr(os, "fchown", fchown)
    monkeypatch.setattr(os, "chown", lambda *a, **k: pytest.fail("chown by name"))
    target = tmp_path / "redis.conf"
    target.write_text("old\n")

    RealFileSystem().write_text(target, "new\n", mode=0o4640, owner=(os.getuid(), os.getgid()))

    assert seen, "the owner went to the descriptor"
    assert target.read_text() == "new\n"
    assert target.stat().st_mode & 0o7777 == 0o640


def test_a_tree_changes_hands_with_the_chown_that_follows_no_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where ``chown`` is not GNU's (Ubuntu since 25.10), GNU's is there under its own name."""
    there: set[str] = {"chown"}
    monkeypatch.setattr(
        "noust.core.appdir.permissions.shutil.which", lambda name: name if name in there else None
    )
    assert chown_tree("shop:shop", tmp_path) == ["chown", "-R", "shop:shop", str(tmp_path)]
    there.add("gnuchown")
    assert chown_tree("shop:shop", tmp_path, held_by="www-data:www-data") == [
        "gnuchown",
        "-R",
        "--from=www-data:www-data",
        "shop:shop",
        str(tmp_path),
    ]


def test_every_recursive_change_of_owner_is_that_one() -> None:
    """A list that spells ``chown -R`` by itself runs whichever ``chown`` the release ships."""
    source = Path(__file__).resolve().parents[1] / "src" / "noust"
    spelled = [
        str(path.relative_to(source))
        for path in sorted(source.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.List | ast.Tuple)
        and [e.value for e in node.elts[:2] if isinstance(e, ast.Constant)] == ["chown", "-R"]
    ]
    assert spelled == []
